"""Checks what the parser process sent and completes it from the original source.

These checks prove that a report fits the file: positions exist, belong inside each other and
contain names. They do not prove that the report is right. A wrong position with valid text is not
noticed.
"""

import json
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import pairwise

from app.parsers.protocol import InvalidMessageError
from app.parsers.report import (
    LIMIT_CODES,
    MAX_NAME_CHARACTERS,
    MAX_SYMBOLS,
    Definition,
    DefinitionKind,
    Diagnostic,
    ImportedName,
    ModuleName,
    ParseOutcome,
    ParseReport,
    SourceRange,
)
from app.parsers.source_lines import SourceLines
from app.parsers.worker_report import (
    MAX_BYTES_PER_CHARACTER,
    FoundDefinition,
    FoundImport,
    FoundModuleName,
    NameTooLongError,
    Span,
    WorkerReport,
    qualified_name_prefix,
    read_name,
)

NEWLINE = ord("\n")

# The parser process always sends every key of an object, so there are no other combinations.
KEYS = {
    frozenset(model.model_fields)
    for model in (
        WorkerReport,
        Diagnostic,
        SourceRange,
        FoundDefinition,
        FoundImport,
        FoundModuleName,
    )
}


def read_report(content: bytes, source: bytes) -> ParseReport:
    """Read the answer of the parser process about this file.

    Raises:
        ValidationError: The content is not a report, or the report contradicts itself.
        InvalidMessageError: The report cannot be about this file.
    """
    _check_keys(content)
    report = WorkerReport.model_validate_json(content)
    if report.outcome is ParseOutcome.FAILED:
        if report.diagnostics[0].code not in LIMIT_CODES:
            raise InvalidMessageError("Only the application decides that parsing failed.")
        if report.definitions or report.imports or report.module_names:
            raise InvalidMessageError("A failed file has no symbols.")
        if report.statement_starts is not None:
            raise InvalidMessageError("A failed file has no statements.")
    _check(_symbol_count(report) <= MAX_SYMBOLS, "There are too many symbols.")
    _check_structure(report)
    _check_statement_starts(report.statement_starts, source)

    spans = list(_spans(report))
    _check(
        all(start <= end <= len(source) for start, end in spans), "A range is not inside the file."
    )
    lines = SourceLines(source, spans)
    for diagnostic in report.diagnostics:
        position = diagnostic.range
        if position is not None:
            expected = lines.range((position.start_byte, position.end_byte))
            _check(position == expected, "The lines of a diagnostic do not match its bytes.")
    return ParseReport(
        outcome=report.outcome,
        diagnostics=report.diagnostics,
        diagnostic_count=report.diagnostic_count,
        definitions=_definitions(report.definitions, source, lines),
        imports=_imports(report.imports, source, lines),
        module_names=tuple(_module_name(item, source, lines) for item in report.module_names),
        statement_starts=report.statement_starts,
    )


def _check_keys(content: bytes) -> None:
    """Check the keys of every object, and stop at the first wrong one.

    Pydantic ignores a repeated key and gives an error for each unknown one, which can need much
    memory. It still decides whether the values are right, and whether an object is at its place.
    """

    def check(pairs: list[tuple[str, object]]) -> None:
        keys = frozenset(key for key, _ in pairs)
        _check(len(keys) == len(pairs) and keys in KEYS, "An object has wrong keys.")

    try:
        # The result is not used. Checked objects become None, so they need no memory.
        json.loads(content, object_pairs_hook=check)
    except (ValueError, RecursionError):
        # The cause is left out, because it contains the answer.
        raise InvalidMessageError("The answer is not valid JSON.") from None


def _check(condition: bool, message: str) -> None:
    if not condition:
        raise InvalidMessageError(message)


def _check_statement_starts(starts: Sequence[int] | None, source: bytes) -> None:
    if starts is None:
        return
    _check(
        all(before < after for before, after in pairwise(starts)),
        "Statements are not in source order.",
    )
    _check(
        all(0 < start < len(source) and source[start - 1] == NEWLINE for start in starts),
        "A statement does not start on a new line.",
    )


def _symbol_count(report: WorkerReport) -> int:
    decorators = sum(len(item.decorators) for item in report.definitions)
    return len(report.definitions) + decorators + len(report.imports) + len(report.module_names)


def _spans(report: WorkerReport) -> Iterable[Span]:
    """Yield every range of the report whose lines are needed."""
    for diagnostic in report.diagnostics:
        if diagnostic.range is not None:
            yield diagnostic.range.start_byte, diagnostic.range.end_byte
    for definition in report.definitions:
        yield definition.range
        yield definition.signature
        yield from definition.decorators
        if definition.docstring is not None:
            yield definition.docstring
    yield from (item.range for item in report.imports)
    yield from (item.range for item in report.module_names)


def _is_inside(inner: Span, outer: Span) -> bool:
    """Tell whether a range has text and is inside another one."""
    return outer[0] <= inner[0] < inner[1] <= outer[1]


def _are_in_order(spans: Sequence[Span]) -> bool:
    """Tell whether no range starts before the previous one ends."""
    return all(before[1] <= after[0] for before, after in pairwise(spans))


def _check_structure(report: WorkerReport) -> None:
    """Check how the ranges of the report belong together."""
    definitions = report.definitions
    _check(
        all(before.range[0] < after.range[0] for before, after in pairwise(definitions)),
        "Definitions are not in source order.",
    )
    # The end of the last definition seen directly inside each definition, or inside none.
    ends: dict[int | None, int] = {}
    for index, item in enumerate(definitions):
        # A parent comes first, so there can be no cycle.
        _check_parent(item.parent, index, item.range, definitions)
        _check_definition(item, definitions)
        _check(ends.get(item.parent, 0) <= item.range[0], "Definitions overlap.")
        ends[item.parent] = item.range[1]

    _check_statements([item.range for item in report.imports], "Imports")
    for imported in report.imports:
        _check_parent(imported.parent, len(definitions), imported.range, definitions)
        _check_import(imported)
    _check_import_statements(report.imports)

    _check_statements([item.range for item in report.module_names], "Module-level names")
    outer = [item.range for item in definitions if item.parent is None]
    starts = [start for start, _ in outer]
    for found in report.module_names:
        _check(_is_inside(found.name, found.range), "A name is outside its statement.")
        before = bisect_right(starts, found.range[0])
        _check(
            before == 0 or outer[before - 1][1] <= found.range[0],
            "A module-level name is inside a definition.",
        )


def _check_parent(
    parent: int | None, limit: int, span: Span, definitions: Sequence[FoundDefinition]
) -> None:
    if parent is None:
        return
    _check(parent < limit, "A parent does not exist or comes later.")
    outer = definitions[parent]
    _check(
        _is_inside(span, outer.range) and outer.name[1] <= span[0],
        "Something is outside of its parent.",
    )


def _check_definition(item: FoundDefinition, definitions: Sequence[FoundDefinition]) -> None:
    _, end = item.signature
    _check(_is_inside(item.signature, item.range), "A signature is outside its definition.")
    _check(_is_inside(item.name, item.signature), "A name is outside its signature.")
    # The range starts with the first decorator, or with the signature if there is none.
    parts = [*item.decorators, item.signature]
    _check(parts[0][0] == item.range[0], "A definition does not start with its first part.")
    _check(
        all(first < last for first, last in parts) and _are_in_order(parts),
        "Decorators are empty or not in order.",
    )
    if item.docstring is not None:
        _check(_is_inside(item.docstring, (end, item.range[1])), "A docstring is outside the body.")
    is_class = item.kind is DefinitionKind.CLASS
    _check(not (is_class and item.is_async), "A class cannot be async.")
    in_class = item.parent is not None and definitions[item.parent].kind is DefinitionKind.CLASS
    _check(
        is_class or in_class != (item.kind is DefinitionKind.FUNCTION),
        "Exactly the functions directly inside a class are methods.",
    )


def _check_statements(spans: Sequence[Span], what: str) -> None:
    """Items of one statement have the same range. Different statements must not overlap."""
    for before, after in pairwise(spans):
        _check(before == after or before[1] <= after[0], f"{what} are not in source order.")


def _check_import_statements(imports: Sequence[FoundImport]) -> None:
    """Check how the names of one statement belong together.

    No text is then part of two names, except the module that a statement has in common. So reading
    all names takes no longer than reading the file once.
    """
    for before, after in pairwise(imports):
        if before.range != after.range:
            continue
        if before.name is None:  # import a, b
            is_valid = after.name is None and _are_in_order(_parts(before)[-1:] + _parts(after))
        else:  # from a import b, c
            is_valid = (
                after.name is not None
                and (before.level, before.module) == (after.level, after.module)
                and _are_in_order([*_parts(before)[-1:], after.name])
            )
        _check(is_valid, "The names of an import statement do not belong together.")


def _parts(item: FoundImport) -> list[Span]:
    return [part for part in (item.module, item.name, item.alias) if part is not None]


def _check_import(item: FoundImport) -> None:
    parts = _parts(item)
    _check(
        all(_is_inside(part, item.range) for part in parts) and _are_in_order(parts),
        "The parts of an import are not in order.",
    )
    _check(item.level <= item.range[1] - item.range[0], "An import has too many dots.")
    _check(item.module is not None or item.level > 0, "An import has no module.")
    _check(item.name is not None or item.level == 0, "A relative import has no name.")


def _name(source: bytes, span: Span) -> str:
    try:
        name = read_name(source, span)
    except NameTooLongError:
        raise InvalidMessageError("A name is too long.") from None
    if name is None:
        raise InvalidMessageError("There is no name at this position.")
    return name


def _definitions(
    found: Sequence[FoundDefinition], source: bytes, lines: SourceLines
) -> tuple[Definition, ...]:
    """Add names and occurrence numbers.

    The number counts definitions with the same qualified name from 1 in source order, whatever
    their kind. So a property and its setter, or the same method in two classes with one name, get
    different numbers.
    """
    result: list[Definition] = []
    occurrences: Counter[str] = Counter()
    for item in found:
        name = _simple_name(source, item.name)
        qualified_name = name
        if item.parent is not None:
            parent = result[item.parent]
            qualified_name = parent.qualified_name + qualified_name_prefix(parent.kind) + name
        _check(len(qualified_name) <= MAX_NAME_CHARACTERS, "A qualified name is too long.")
        occurrences[qualified_name] += 1
        result.append(
            Definition(
                kind=item.kind,
                is_async=item.is_async,
                name=name,
                qualified_name=qualified_name,
                occurrence=occurrences[qualified_name],
                parent=item.parent,
                range=lines.range(item.range),
                signature=lines.range(item.signature),
                docstring=None if item.docstring is None else lines.range(item.docstring),
                decorators=tuple(lines.range(span) for span in item.decorators),
            )
        )
    return tuple(result)


def _simple_name(source: bytes, span: Span) -> str:
    """Read a name without dots. It has no spaces either, so its bytes limit its characters."""
    most_bytes = MAX_NAME_CHARACTERS * MAX_BYTES_PER_CHARACTER
    _check(span[1] - span[0] <= most_bytes, "A name is too long.")
    name = _name(source, span)
    _check("." not in name and name != "*", "This is not a simple name.")
    return name


def _imports(
    found: Sequence[FoundImport], source: bytes, lines: SourceLines
) -> tuple[ImportedName, ...]:
    # Thousands of names can have the same module, and its text in the source can be very long.
    modules = {item.module for item in found if item.module is not None}
    names = {span: _name(source, span) for span in modules}
    return tuple(
        _import(item, None if item.module is None else names[item.module], source, lines)
        for item in found
    )


def _import(
    item: FoundImport, module: str | None, source: bytes, lines: SourceLines
) -> ImportedName:
    alias = None if item.alias is None else _simple_name(source, item.alias)
    name = None if item.name is None else _name(source, item.name)
    _check(module != "*", "A module has no name.")
    _check(name != "*" or alias is None, "A wildcard import has another name.")
    return ImportedName(
        module=module,
        level=item.level,
        name=name,
        alias=alias,
        parent=item.parent,
        range=lines.range(item.range),
    )


def _module_name(item: FoundModuleName, source: bytes, lines: SourceLines) -> ModuleName:
    return ModuleName(
        name=_simple_name(source, item.name),
        kind=item.kind,
        conditional=item.conditional,
        range=lines.range(item.range),
    )
