"""Tree-sitter parsing. Import this only in the parser process.

Tree-sitter is native code. If it crashes, Python cannot catch that and the whole process ends.
"""

import tree_sitter_python
from tree_sitter import Language, Node, Parser, Tree, TreeCursor

from app.parsers.report import (
    MAX_DIAGNOSTICS,
    Diagnostic,
    DiagnosticCode,
    ParseOutcome,
    ParserLanguage,
    ProblemReport,
    SourceRange,
)

GRAMMARS = {ParserLanguage.PYTHON: tree_sitter_python.language}


def create_parser(language: ParserLanguage) -> Parser:
    """Load a grammar. This fails if the installed Tree-sitter does not support its version."""
    return Parser(Language(GRAMMARS[language]()))


def find_problems(tree: Tree) -> ProblemReport:
    """Describe the problems of a syntax tree in source order.

    This walks with a cursor instead of recursion, because hostile code can be nested deeper than
    Python's recursion limit. Parts without problems are not visited.
    """
    diagnostics: list[Diagnostic] = []
    count = 0
    cursor = tree.walk()
    finished = False
    while not finished:
        node = _current_node(cursor)
        code = _diagnostic_code(node, cursor)
        if code is not None:
            count += 1
            if count <= MAX_DIAGNOSTICS:
                diagnostics.append(Diagnostic(code=code, range=source_range(node)))
        if not (node.has_error and cursor.goto_first_child()):
            while not finished and not cursor.goto_next_sibling():
                finished = not cursor.goto_parent()
    return ProblemReport(
        outcome=ParseOutcome.PARTIAL if count else ParseOutcome.COMPLETE,
        diagnostics=tuple(diagnostics),
        diagnostic_count=count,
    )


def _diagnostic_code(node: Node, cursor: TreeCursor) -> DiagnosticCode | None:
    """Return the problem of this node itself, not of the nodes in it. The cursor is at the node.

    Tree-sitter hides some tokens, such as the line break after a statement. If one is missing, the
    tree has an error but shows no node for it. The smallest visible node around it is reported
    then, because its exact position is not known.
    """
    if node.is_missing:
        return DiagnosticCode.MISSING_TOKEN
    if node.is_error or (node.has_error and not _child_has_error(cursor)):
        return DiagnosticCode.SYNTAX_ERROR
    return None


def _child_has_error(cursor: TreeCursor) -> bool:
    """Look at the children without creating a list, which could be very long."""
    if not cursor.goto_first_child():
        return False
    found = _current_node(cursor).has_error
    while not found and cursor.goto_next_sibling():
        found = _current_node(cursor).has_error
    cursor.goto_parent()
    return found


def _current_node(cursor: TreeCursor) -> Node:
    node = cursor.node
    assert node is not None  # noqa: S101 - a cursor always has a node
    return node


def source_range(node: Node) -> SourceRange:
    """Return the bytes and lines of a node."""
    start, end = node.start_point, node.end_point
    # At column 0, the last byte of the node is the line break of the line before.
    ends_with_line_break = end.column == 0 and node.end_byte > node.start_byte
    return SourceRange(
        start_byte=node.start_byte,
        end_byte=node.end_byte,
        start_line=start.row + 1,
        end_line=end.row if ends_with_line_break else end.row + 1,
    )
