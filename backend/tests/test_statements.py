"""Tests for the places where large Python code can be split."""

import ast
import dataclasses
import inspect
from pathlib import Path

import pytest
from chunk_helpers import PARSERS, parse

from app.parsers.protocol import MAX_RESPONSE_BYTES
from app.parsers.report import MAX_STATEMENT_STARTS, ParseOutcome, ParserLanguage
from app.parsers.statements import find_statement_starts
from app.parsers.worker import answer


def places(source: bytes) -> list[bytes]:
    """Return the lines that are good places, and check that the application accepts them."""
    starts = parse(source).statement_starts
    assert starts is not None
    return [source[start:].split(b"\n")[0].strip() for start in starts]


def test_statements_and_clauses() -> None:
    source = b"""\
import a
# first
# second
x = 1  # same line
y = (
    2,
)
if x:
    first = 1
    second = 2
elif y:
    first = 1
else:
    pass
try:
    first = 1
except A:
    pass
finally:
    pass
match x:
    case 1:
        pass
    case 2:
        first = 1
        # comment
        second = 2
@decorator
def f():
    '''doc'''
    return 1
class A:
    # comment
    first = 1

    second = 2
    def g(self): a; b
a; b
"""
    assert places(source) == [
        b"# first", b"y = (", b"if x:", b"second = 2", b"elif y:", b"else:", b"try:",
        b"except A:", b"finally:", b"match x:", b"case 2:", b"# comment", b"@decorator",
        b"return 1", b"class A:", b"second = 2", b"def g(self): a; b", b"a; b",
    ]  # fmt: skip


@pytest.mark.parametrize("ending", [b"\n", b"\r\n"])
def test_places_start_with_the_indentation(ending: bytes) -> None:
    source = b"\xef\xbb\xbfif x:\n    a\n\n \t  b\n\x0cc\n".replace(b"\n", ending)

    starts = parse(source).statement_starts

    assert starts == (source.index(b" \t  b"), source.index(b"\x0cc"))


def test_files_without_places() -> None:
    for source in (b"", b"\n", b"x = 1", b"# a\n# b\n", b"def f():\n    return 1\n"):
        assert parse(source).statement_starts == ()


def test_broken_code_keeps_the_other_places() -> None:
    source = b"a = 1\nb = = 2\nc = 3\nd = 4\n"

    assert parse(source).outcome is ParseOutcome.PARTIAL
    assert b"d = 4" in places(source)


@pytest.mark.parametrize("module", [ast, dataclasses, inspect])
def test_places_are_statements_of_real_modules(module: object) -> None:
    """Python's own parser must agree, except for clauses and comments."""
    source = Path(str(module.__file__)).read_bytes()  # type: ignore[attr-defined]
    lines = source.split(b"\n")
    nodes = [node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.stmt)]
    statements = {node.lineno for node in nodes}
    for node in nodes:
        decorators = getattr(node, "decorator_list", [])
        statements.update(item.lineno for item in decorators[:1])

    found = {source.count(b"\n", 0, s) + 1 for s in parse(source).statement_starts or ()}

    others = {lines[number - 1].split()[0].rstrip(b":") for number in found - statements}
    assert all(
        word.startswith(b"#") or word in {b"else", b"elif", b"except", b"finally", b"case"}
        for word in others
    )
    assert len(found & statements) > 100


def test_limit_of_statements() -> None:
    parser = PARSERS[ParserLanguage.PYTHON]
    source = b"f()\n" * (MAX_STATEMENT_STARTS + 1)
    starts = find_statement_starts(parser.parse(source), source)
    assert starts is not None
    assert len(starts) == MAX_STATEMENT_STARTS

    source += b"f()\n"
    assert find_statement_starts(parser.parse(source), source) is None
    report = parse(source + b"x = 1\n")
    assert report.statement_starts is None
    assert report.outcome is ParseOutcome.COMPLETE
    assert [item.name for item in report.module_names] == ["x"]


def test_many_symbols_and_statements_fit_together() -> None:
    """Both nearly reach their own limits. ``test_response_limit_in_the_parser_process`` tests what
    happens when they do not fit.
    """
    definitions = b"#" * 600_000 + b"\nclass A:\n" + b" def f():\n  'a'\n" * 9900
    source = definitions + b"f()\n" * 40_000

    report = parse(source)

    assert len(report.definitions) == 9901
    assert len(report.statement_starts or ()) == 9899 + 40_000
    assert len(answer(PARSERS, b"python\n" + source)) < MAX_RESPONSE_BYTES


def test_deep_nesting() -> None:
    depth = 90
    lines = [b" " * level + b"if x:" for level in range(depth)]
    source = b"\n".join(lines) + b"\n" + b" " * depth + b"a\n" + b" " * depth + b"b\n"

    assert places(source) == [b"b"]
