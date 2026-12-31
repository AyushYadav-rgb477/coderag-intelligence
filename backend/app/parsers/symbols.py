"""Extraction of symbols from a Python syntax tree. Import this only in the parser process.

Everything here walks with cursors. A list of all children of a node, or recursion, would let a
hostile file use much memory or stop Python. The limit for symbols is checked before each one is
kept.
"""

from collections.abc import Iterator
from typing import NamedTuple

from tree_sitter import Node, Tree

from app.parsers.report import (
    MAX_NAME_CHARACTERS,
    MAX_SYMBOLS,
    DefinitionKind,
    ModuleNameKind,
)
from app.parsers.worker_report import (
    FoundDefinition,
    FoundImport,
    FoundModuleName,
    NameTooLongError,
    Span,
    qualified_name_prefix,
    read_name,
)

BYTE_ORDER_MARK = b"\xef\xbb\xbf"

IMPORTS = frozenset({"import_statement", "import_from_statement", "future_import_statement"})
# Statements can be inside these. Everything else is an expression, unless it contains an error.
COMPOUND_STATEMENTS = frozenset(
    {
        "if_statement",
        "for_statement",
        "while_statement",
        "try_statement",
        "with_statement",
        "match_statement",
    }
)
PARTS = frozenset(
    {
        "module",
        "block",
        "elif_clause",
        "else_clause",
        "except_clause",
        "except_group_clause",
        "finally_clause",
        "case_clause",
    }
)
PATTERNS = frozenset({"pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern"})

PROPERTY_DECORATORS = frozenset({"property", "cached_property"})
ACCESSORS = {
    "getter": DefinitionKind.PROPERTY_GETTER,
    "setter": DefinitionKind.PROPERTY_SETTER,
    "deleter": DefinitionKind.PROPERTY_DELETER,
}


class TooManySymbolsError(Exception):
    """The file has more than ``MAX_SYMBOLS``."""


class _Place(NamedTuple):
    """Where the walk is."""

    parent: int | None = None  # The surrounding definition.
    conditional: bool = False  # Inside another statement.
    decorated: Node | None = None  # The decorators and the definition directly below.


class SymbolFinder:
    """Collects the symbols of one file. Create it, call ``run`` once and read the lists."""

    def __init__(self, tree: Tree, source: bytes) -> None:
        self.definitions: list[FoundDefinition] = []
        self.imports: list[FoundImport] = []
        self.module_names: list[FoundModuleName] = []
        self._tree = tree
        self._source = source
        self._has_error = tree.root_node.has_error
        self._count = 0
        self._name_lengths: list[int] = []  # Of the qualified name of each definition.
        self._valid_module: Span | None = None  # The last module name that was read.

    def run(self) -> None:
        """Find all symbols in source order.

        Raises:
            TooManySymbolsError: There are more than ``MAX_SYMBOLS``.
            NameTooLongError: A name has more than ``MAX_NAME_CHARACTERS``.
        """
        cursor = self._tree.walk()
        places = [_Place()]
        while places:
            node = cursor.node
            assert node is not None  # noqa: S101 - a cursor always has a node
            inside = self._visit(node, places[-1])
            if inside is not None and cursor.goto_first_child():
                places.append(inside)
                continue
            while not cursor.goto_next_sibling():
                places.pop()
                if not cursor.goto_parent():
                    return

    def _visit(self, node: Node, place: _Place) -> _Place | None:
        """Keep the symbols of a node. Return the place of its children, or None to skip them."""
        inner = place._replace(decorated=None)
        kind = node.type
        if kind in {"function_definition", "class_definition"}:
            index = self._add_definition(node, place)
            # Without a name, for example in "def (x):", only the definitions inside it are kept.
            return inner if index is None else _Place(parent=index)
        if kind == "decorated_definition":
            return inner._replace(decorated=node)
        if kind in COMPOUND_STATEMENTS:
            return inner._replace(conditional=True)
        if kind in PARTS:
            return inner
        if kind in IMPORTS:
            self._add_imports(node, place)
        elif place.parent is None and self._is_module_statement(node, place):
            if kind == "expression_statement":
                self._add_assignment(node, place)
            elif kind == "type_alias_statement":
                self._add_type_alias(node, place)
        # An error can contain any code, so look at everything in it.
        return inner if node.has_error else None

    def _use_symbols(self, number: int = 1) -> None:
        self._count += number
        if self._count > MAX_SYMBOLS:
            raise TooManySymbolsError

    def _is_module_statement(self, node: Node, place: _Place) -> bool:
        """Tell whether a statement that seems to be at the module level really is.

        If the first line of a function is broken, the tree shows its body at the module level. The
        body is indented, but a statement of the module starts its line. In a file with errors, this
        also skips the second statement of a line such as ``a = 1; b = 2``.
        """
        if not self._has_error or place.conditional:
            return True
        before = self._source[max(0, node.start_byte - 3) : node.start_byte]
        return before.endswith(b"\n") or before == b"" or self._is_after_mark(node)

    def _is_after_mark(self, node: Node) -> bool:
        return node.start_byte == 3 and self._source.startswith(BYTE_ORDER_MARK)

    def _add_definition(self, node: Node, place: _Place) -> int | None:
        name_node = node.child_by_field_name("name")
        name = None if name_node is None else read_name(self._source, _span(name_node))
        if name_node is None or name is None:
            return None
        self._use_symbols()

        length = len(name)
        parent_kind = None
        if place.parent is not None:
            parent_kind = self.definitions[place.parent].kind
            length += self._name_lengths[place.parent] + len(qualified_name_prefix(parent_kind))
        if length > MAX_NAME_CHARACTERS:
            raise NameTooLongError

        decorators: list[Span] = []
        kind = DefinitionKind.FUNCTION
        if node.type == "class_definition":
            kind = DefinitionKind.CLASS
        elif parent_kind is DefinitionKind.CLASS:
            kind = DefinitionKind.METHOD
        if place.decorated is not None:
            for _, child in _children(place.decorated):
                if child.type == "decorator":
                    self._use_symbols()
                    decorators.append(_span(child))
                    if kind is DefinitionKind.METHOD:
                        kind = self._method_kind(child, name) or kind

        body = node.child_by_field_name("body")
        first = node.child(0)
        self.definitions.append(
            FoundDefinition(
                kind=kind,
                is_async=first.type == "async",
                parent=place.parent,
                range=_span(place.decorated or node),
                signature=(node.start_byte, _signature_end(node)),
                name=_span(name_node),
                docstring=None if body is None else _docstring(body),
                decorators=tuple(decorators),
            )
        )
        self._name_lengths.append(length)
        return len(self.definitions) - 1

    def _method_kind(self, decorator: Node, name: str) -> DefinitionKind | None:
        """Return what a decorator makes of a method, or None if its name is not known."""
        expression = _without_parentheses(_only_expression(decorator))
        if expression is None:
            return None
        last = self._last_name(expression)
        if last == "classmethod":
            return DefinitionKind.CLASS_METHOD
        if last == "staticmethod":
            return DefinitionKind.STATIC_METHOD
        if last in PROPERTY_DECORATORS:
            return DefinitionKind.PROPERTY_GETTER
        if last in ACCESSORS and expression.type == "attribute":
            # Only "@size.setter" above "def size" belongs to a property.
            owner = _without_parentheses(expression.child_by_field_name("object"))
            if owner is not None and self._last_name(owner) == name:
                return ACCESSORS[last]
        return None

    def _last_name(self, expression: Node) -> str | None:
        """Return ``c`` for ``a.b.c`` and for ``c``."""
        node: Node | None = expression
        if expression.type == "attribute":
            node = expression.child_by_field_name("attribute")
        if node is None or node.type != "identifier":
            return None
        try:
            return read_name(self._source, _span(node))
        except NameTooLongError:
            return None  # It is not recorded, so its length does not matter.

    def _add_imports(self, node: Node, place: _Place) -> None:
        module: Span | None = None
        level = 0
        for field, child in _children(node):
            if child.type == "relative_import":
                for _, part in _children(child):
                    if part.type == "import_prefix":
                        level = self._source.count(b".", part.start_byte, part.end_byte)
                    elif part.type == "dotted_name":
                        module = _span(part)
            elif field == "module_name" or child.type == "__future__":
                module = _span(child)
            elif field == "name" or child.type == "wildcard_import":
                name: Node | None = child
                alias: Node | None = None
                if child.type == "aliased_import":
                    name = child.child_by_field_name("name")
                    alias = child.child_by_field_name("alias")
                if name is None:
                    continue
                if node.type == "import_statement":
                    self._add_import(node, place, 0, _span(name), None, alias)
                else:
                    self._add_import(node, place, level, module, _span(name), alias)

    def _add_import(
        self,
        statement: Node,
        place: _Place,
        level: int,
        module: Span | None,
        name: Span | None,
        alias: Node | None,
    ) -> None:
        """Keep one imported name, unless a syntax error left a part of it without text."""
        alias_span = None if alias is None else _span(alias)
        if module is None and level == 0:
            return
        # All names of one statement have the same module, and its text can be very long.
        if module is not None and module != self._valid_module:
            if read_name(self._source, module) is None:
                return
            self._valid_module = module
        parts = [part for part in (name, alias_span) if part is not None]
        if any(read_name(self._source, part) is None for part in parts):
            return
        self._use_symbols()
        self.imports.append(
            FoundImport(
                parent=place.parent,
                range=_span(statement),
                level=level,
                module=module,
                name=name,
                alias=alias_span,
            )
        )

    def _add_assignment(self, statement: Node, place: _Place) -> None:
        """Keep the names on the left, also in ``a = b = 1`` and ``a, (b, *c) = values``."""
        assignment: Node | None = statement.child(0)
        while assignment is not None and assignment.type == "assignment":
            left = assignment.child_by_field_name("left")
            right = assignment.child_by_field_name("right")
            kind = ModuleNameKind.ANNOTATION if right is None else ModuleNameKind.ASSIGNMENT
            if left is not None:
                for target in _targets(left):
                    self._add_module_name(statement, target, kind, place)
            assignment = right

    def _add_type_alias(self, statement: Node, place: _Place) -> None:
        node = statement.child_by_field_name("left")
        while node is not None and node.type in {"type", "generic_type"}:
            node = node.child(0)
        if node is not None and node.type == "identifier":
            self._add_module_name(statement, node, ModuleNameKind.TYPE_ALIAS, place)

    def _add_module_name(
        self, statement: Node, target: Node, kind: ModuleNameKind, place: _Place
    ) -> None:
        if read_name(self._source, _span(target)) is None:
            return
        self._use_symbols()
        self.module_names.append(
            FoundModuleName(
                kind=kind,
                conditional=place.conditional,
                range=_span(statement),
                name=_span(target),
            )
        )


def _span(node: Node) -> Span:
    return node.start_byte, node.end_byte


def _children(node: Node) -> Iterator[tuple[str | None, Node]]:
    """Yield the children one at a time, with the name of their field."""
    cursor = node.walk()
    found = cursor.goto_first_child()
    while found:
        child = cursor.node
        assert child is not None  # noqa: S101 - a cursor always has a node
        yield cursor.field_name, child
        found = cursor.goto_next_sibling()


def _only_expression(node: Node) -> Node | None:
    """Return the only named child that is not a comment, or None if there is not exactly one."""
    found: Node | None = None
    for _, child in _children(node):
        if child.is_named and child.type != "comment":
            if found is not None:
                return None
            found = child
    return found


def _without_parentheses(node: Node | None) -> Node | None:
    """Return ``a`` for ``((a))``. Other nodes are returned unchanged."""
    while node is not None and node.type == "parenthesized_expression":
        node = _only_expression(node)
    return node


def _targets(left: Node) -> Iterator[Node]:
    """Yield the names that an assignment binds. ``a.b`` and ``a[0]`` bind no name."""
    cursor = left.walk()
    while True:
        node = cursor.node
        assert node is not None  # noqa: S101 - a cursor always has a node
        if node.type == "identifier":
            yield node
        if node.type in PATTERNS and cursor.goto_first_child():
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return


def _signature_end(definition: Node) -> int:
    """Return the end of the colon. A syntax error can remove it, then use the last part before."""
    end = definition.end_byte
    for field, child in _children(definition):
        if child.type == ":":
            return child.end_byte
        if field == "body":
            break
        end = child.end_byte
    return end


def _docstring(body: Node) -> Span | None:
    """Return the string that is the first statement, if Python would use it as a docstring.

    Parentheses around it are allowed and are not part of the range.
    """
    first = next((child for _, child in _children(body) if child.type != "comment"), None)
    if first is None or first.type != "expression_statement" or first.child_count != 1:
        return None
    text = _without_parentheses(first.child(0))
    if text is None:
        return None
    strings: Iterator[Node]
    if text.type == "string":
        strings = iter((text,))
    elif text.type == "concatenated_string":
        strings = (child for _, child in _children(text) if child.type == "string")
    else:
        return None
    return _span(text) if all(_is_plain(string) for string in strings) else None


def _is_plain(string: Node) -> bool:
    """Bytes, f-strings and t-strings are no docstrings."""
    start = string.child(0)
    prefix = b"" if start is None or start.text is None else start.text.lower()
    return not any(letter in prefix for letter in (b"b", b"f", b"t"))
