"""Tests for the syntax tree itself. They run Tree-sitter in the test process."""

import random
from collections.abc import Iterator

import pytest
import tree_sitter
import tree_sitter_python
from tree_sitter import Language, Node, Tree

from app.parsers.parser_process import read_report
from app.parsers.protocol import MAX_RESPONSE_BYTES
from app.parsers.report import (
    MAX_DIAGNOSTICS,
    Diagnostic,
    DiagnosticCode,
    ParseOutcome,
    ParseReport,
    ParserLanguage,
    SourceRange,
)
from app.parsers.syntax_tree import GRAMMARS, build_report, create_parser

SYNTAX_ERROR = DiagnosticCode.SYNTAX_ERROR
MISSING_TOKEN = DiagnosticCode.MISSING_TOKEN


def parse(source: bytes) -> Tree:
    return create_parser(ParserLanguage.PYTHON).parse(source)


def nodes(tree: Tree) -> Iterator[Node]:
    """Yield every node, without recursion."""
    waiting = [tree.root_node]
    while waiting:
        node = waiting.pop()
        yield node
        waiting.extend(reversed(node.children))


def definitions(source: bytes) -> list[bytes]:
    """The exact source of every function, as a later symbol extraction would read it."""
    return [
        source[node.start_byte : node.end_byte]
        for node in nodes(parse(source))
        if node.type == "function_definition"
    ]


def problems(source: bytes) -> list[tuple[DiagnosticCode, bytes, int, int]]:
    """The code, the exact source, the first line and the last line of every diagnostic."""
    result = []
    for diagnostic in build_report(parse(source)).diagnostics:
        position = diagnostic.range
        assert position is not None
        text = source[position.start_byte : position.end_byte]
        result.append((diagnostic.code, text, position.start_line, position.end_line))
    return result


def test_grammar_version_is_supported() -> None:
    assert set(GRAMMARS) == set(ParserLanguage)
    version = Language(tree_sitter_python.language()).abi_version
    assert tree_sitter.MIN_COMPATIBLE_LANGUAGE_VERSION <= version <= tree_sitter.LANGUAGE_VERSION


@pytest.mark.parametrize(
    "source",
    [
        b"",
        b"\n",
        b"# only a comment",
        b"def f(x: int = 1) -> int:\n    return x\n",
        b"\xef\xbb\xbfx = 1\n",
        b"if x:\r\n    y = 1\r\n",
        "def größe(名前):\n    return '🙂' + 名前\n".encode(),
        b"async def f():\n    async with a as b, c:\n        yield [x async for x in b]\n",
        b"match x:\n    case {'a': [1, *rest]} if rest:\n        pass\n",
        b"type A[T] = list[T]\ndef f[T](x: T) -> T: ...\n",
        b"print 'Python 2'\n",
    ],
    ids=lambda source: source[:15].decode(errors="replace"),
)
def test_valid_files_are_complete(source: bytes) -> None:
    tree = parse(source)

    assert build_report(tree) == ParseReport(
        outcome=ParseOutcome.COMPLETE, diagnostics=(), diagnostic_count=0
    )
    assert not tree.root_node.has_error


def test_missing_token_has_an_empty_range_where_it_is_expected() -> None:
    source = b"x = 1\ndef f(:\n    pass\n"

    assert problems(source) == [(MISSING_TOKEN, b"", 2, 2)]
    position = build_report(parse(source)).diagnostics[0].range
    assert position is not None
    assert position.start_byte == position.end_byte == source.index(b":")


def test_hidden_missing_token_is_reported_with_the_code_around_it() -> None:
    """Tree-sitter shows no node for the missing line break between ``1`` and ``a``."""
    source = b"x\n1a\n"

    assert parse(source).root_node.has_error
    assert problems(source) == [(SYNTAX_ERROR, source, 1, 2)]


def test_syntax_error_has_the_exact_bytes_and_lines() -> None:
    assert problems(b"x = 1\ny = ) 2\nz = 3\n") == [(SYNTAX_ERROR, b")", 2, 2)]


def test_lines_with_crlf_bom_and_unicode() -> None:
    source = b"\xef\xbb\xbf# \xc3\xa4\r\nx = 1\r\ny = ) 2\r\n"

    assert problems(source) == [(SYNTAX_ERROR, b")", 3, 3)]


def test_range_that_ends_with_a_line_break_ends_on_that_line() -> None:
    source = b"x(\\\n=\\\n"

    assert problems(source)[0] == (SYNTAX_ERROR, source, 1, 2)


def test_lines_of_random_code_match_its_line_breaks() -> None:
    """Compare every reported line with a count of the line breaks before that byte."""
    parts = [b"(", b")", b"[", b"def f", b":", b"\n", b"\r\n", b"    ", b"x", b"'", b'"""',
             b"=", b"1", b"0x", b"\\\n", b"\xff", b"\0", b"\xc3\xa4", b"#", b"if ",
             b"\xef\xbb\xbf", b","]  # fmt: skip
    choice = random.Random(28)  # noqa: S311 - reproducible test data
    partial = 0
    for _ in range(3000):
        source = b"".join(choice.choices(parts, k=choice.randrange(1, 25)))
        tree = parse(source)
        report = build_report(tree)
        assert (report.outcome is ParseOutcome.PARTIAL) == tree.root_node.has_error, source
        partial += tree.root_node.has_error
        assert read_report(report.model_dump_json().encode(), source) == report, source
        for diagnostic in report.diagnostics:
            position = diagnostic.range
            assert position is not None
            assert position.start_line == source.count(b"\n", 0, position.start_byte) + 1, source
            last_byte = max(position.end_byte - 1, position.start_byte)
            assert position.end_line == source.count(b"\n", 0, last_byte) + 1, source
    assert partial > 500


def test_code_around_an_error_stays_available() -> None:
    before = b"def before(a):\n    return a"
    after = b"def after(b):\n    return b"

    for broken in (
        b"x = = 1",
        b"def broken(:\n    pass",
        b"foo(",
        b"def \xff(): pass",
    ):
        source = b"\n\n".join((before, broken, after)) + b"\n"
        assert build_report(parse(source)).outcome is ParseOutcome.PARTIAL
        found = definitions(source)
        assert before in found, broken
        assert after in found, broken


def test_error_can_hide_the_code_after_it() -> None:
    """A known limitation of Tree-sitter's recovery. The code before the error stays available."""
    source = b"def before(): pass\n\nx = (1,\n\ndef after(): pass\n"

    assert build_report(parse(source)).outcome is ParseOutcome.PARTIAL
    assert definitions(source) == [b"def before(): pass"]


def test_code_between_merge_conflict_markers_stays_available() -> None:
    ours = b"def f():\n    return 1"
    theirs = b"def g():\n    return 2"
    source = b"<<<<<<< ours\n%b\n=======\n%b\n>>>>>>> theirs\n" % (ours, theirs)

    assert build_report(parse(source)).outcome is ParseOutcome.PARTIAL
    assert definitions(source) == [ours, theirs]


def test_report_does_not_change_the_tree() -> None:
    tree = parse(b"def a(): pass\nx = )\ndef b(): pass\n")
    before = str(tree.root_node)

    build_report(tree)

    assert str(tree.root_node) == before


def test_invalid_utf8_is_an_error_only_outside_strings_and_comments() -> None:
    assert build_report(parse(b"# \xff\nx = '\xe9'\n")).outcome is ParseOutcome.COMPLETE

    source = b"def \xe9(): pass\ndef g(): pass\n"
    assert build_report(parse(source)).outcome is ParseOutcome.PARTIAL
    assert definitions(source) == [b"def g(): pass"]


@pytest.mark.parametrize("closed", [True, False])
def test_nesting_deeper_than_the_recursion_limit(closed: bool) -> None:
    depth = 20_000
    source = b"x = " + b"[" * depth + b"]" * depth * closed

    report = build_report(parse(source))

    assert report.outcome is (ParseOutcome.COMPLETE if closed else ParseOutcome.PARTIAL)


def test_error_below_deep_nesting_is_found() -> None:
    depth = 5_000
    source = b"x = " + b"[" * depth + b"1 $ 2" + b"]" * depth

    assert (SYNTAX_ERROR, b"$", 1, 1) in problems(source)


@pytest.mark.parametrize("extra", [-1, 0, 1, 50])
def test_only_the_first_diagnostics_are_kept(extra: int) -> None:
    line = b"y = ) 2\n"
    count = MAX_DIAGNOSTICS + extra

    report = build_report(parse(line * count))

    assert report.diagnostic_count == count
    assert len(report.diagnostics) == min(count, MAX_DIAGNOSTICS)
    lines = [item.range.start_line for item in report.diagnostics if item.range]
    assert lines == list(range(1, len(lines) + 1))


def test_largest_report_fits_into_a_response() -> None:
    largest = 2**32 - 1  # Tree-sitter counts bytes and lines with 32 bits.
    position = SourceRange(
        start_byte=largest, end_byte=largest, start_line=largest, end_line=largest
    )
    report = ParseReport(
        outcome=ParseOutcome.PARTIAL,
        diagnostics=(Diagnostic(code=MISSING_TOKEN, range=position),) * MAX_DIAGNOSTICS,
        diagnostic_count=largest,
    )

    assert len(report.model_dump_json()) < MAX_RESPONSE_BYTES
