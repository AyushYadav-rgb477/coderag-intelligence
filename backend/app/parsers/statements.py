"""Finds good places to split large Python code. Import this only in the parser process."""

from dataclasses import dataclass

from tree_sitter import Tree

from app.parsers.report import MAX_STATEMENT_STARTS

STATEMENT_LISTS = frozenset({"module", "block"})
CLAUSES = frozenset(
    {"elif_clause", "else_clause", "except_clause", "except_group_clause", "finally_clause"}
)
# Only these can contain statements.
CONTAINERS = (
    STATEMENT_LISTS
    | CLAUSES
    | {
        "case_clause",
        "class_definition",
        "decorated_definition",
        "for_statement",
        "function_definition",
        "if_statement",
        "match_statement",
        "try_statement",
        "while_statement",
        "with_statement",
    }
)
INDENTATION = b" \t\f"


@dataclass(slots=True)
class _Level:
    """The children of one node that were already visited."""

    is_list: bool
    is_first: bool = True
    after_comment: bool = False


def find_statement_starts(tree: Tree, source: bytes) -> tuple[int, ...] | None:
    """Return the first byte of each line where code can be split, or None if there are too many.

    These are lines where a statement or a clause such as ``else`` starts. The first statement of a
    block is left out, because it belongs to the line above it. Comments directly above a statement
    belong to it, so only the first of them is a good place. A statement after another one on the
    same line has no line of its own.

    Like ``SymbolFinder``, this uses neither recursion nor lists of children.
    """
    starts: list[int] = []
    cursor = tree.walk()
    levels = [_Level(is_list=False)]
    while True:
        node = cursor.node
        assert node is not None  # noqa: S101 - a cursor always has a node
        if node.is_named:
            start = _line_start(source, node.start_byte)
            is_place = _is_place(levels[-1], node.type, starts_line=start is not None)
            if is_place and start is not None and start > (starts[-1] if starts else 0):
                if len(starts) == MAX_STATEMENT_STARTS:
                    return None
                starts.append(start)
        if node.type in CONTAINERS and cursor.goto_first_child():
            levels.append(_Level(is_list=node.type in STATEMENT_LISTS))
            continue
        while not cursor.goto_next_sibling():
            levels.pop()
            if not cursor.goto_parent():
                return tuple(starts)


def _is_place(level: _Level, kind: str, starts_line: bool) -> bool:
    """Tell whether code can be split before this child, and remember the child."""
    if not level.is_list:
        return kind in CLAUSES
    is_place = not level.is_first and not level.after_comment
    level.is_first = False
    level.after_comment = kind == "comment" and (starts_line or level.after_comment)
    return is_place


def _line_start(source: bytes, position: int) -> int | None:
    """Return the start of the line, or None if there is more than indentation before."""
    while position > 0 and source[position - 1] in INDENTATION:
        position -= 1
    return position if position == 0 or source[position - 1] == ord("\n") else None
