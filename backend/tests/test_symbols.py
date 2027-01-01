"""Tests for the extraction of symbols. They run Tree-sitter in the test process."""

import ast
import dataclasses
import enum
import functools
import inspect
import random
import typing
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest

from app.parsers.protocol import MAX_RESPONSE_BYTES
from app.parsers.report import (
    MAX_NAME_CHARACTERS,
    MAX_SYMBOLS,
    DefinitionKind,
    DiagnosticCode,
    ModuleNameKind,
    ParseOutcome,
    ParseReport,
    ParserLanguage,
    SourceRange,
)
from app.parsers.report_reader import read_report
from app.parsers.syntax_tree import create_parser
from app.parsers.worker import answer
from app.parsers.worker_report import read_name

PYTHON = ParserLanguage.PYTHON
PARSERS = {PYTHON: create_parser(PYTHON)}
ASSIGNMENT = ModuleNameKind.ASSIGNMENT


def analyze(source: bytes) -> ParseReport:
    """Extract, send as JSON and check, as the two processes do."""
    return read_report(answer(PARSERS, b"python\n" + source), source)


def text(source: bytes, position: SourceRange | None) -> bytes | None:
    return None if position is None else source[position.start_byte : position.end_byte]


def names(source: bytes) -> list[tuple[str, int]]:
    return [(item.qualified_name, item.occurrence) for item in analyze(source).definitions]


def imports(source: bytes) -> list[tuple[str | None, int, str | None, str | None]]:
    return [(item.module, item.level, item.name, item.alias) for item in analyze(source).imports]


def module_names(source: bytes) -> list[tuple[str, ModuleNameKind, bool]]:
    return [(item.name, item.kind, item.conditional) for item in analyze(source).module_names]


def test_file_without_symbols() -> None:
    for source in (b"", b"\n", b"# comment", b"\xef\xbb\xbf", b"print('x')\n"):
        report = analyze(source)
        assert report.outcome is ParseOutcome.COMPLETE
        assert not (report.definitions or report.imports or report.module_names)


def test_nested_definitions_have_python_names() -> None:
    source = b"""\
class Outer:
    class Inner:
        async def method(self):
            def helper():
                class Local:
                    def deep(self): pass
def function():
    def helper(): pass
"""
    definitions = analyze(source).definitions

    assert [(item.qualified_name, item.parent) for item in definitions] == [
        ("Outer", None),
        ("Outer.Inner", 0),
        ("Outer.Inner.method", 1),
        ("Outer.Inner.method.<locals>.helper", 2),
        ("Outer.Inner.method.<locals>.helper.<locals>.Local", 3),
        ("Outer.Inner.method.<locals>.helper.<locals>.Local.deep", 4),
        ("function", None),
        ("function.<locals>.helper", 6),
    ]
    assert [item.is_async for item in definitions] == [False, False, True, *[False] * 5]


def test_occurrences_count_equal_qualified_names() -> None:
    source = b"""\
class A:
    def f(self): pass
    def f(self): pass
class A:
    def f(self): pass
class B:
    def f(self): pass
def f():
    def g(): pass
    def g(): pass
def f():
    def g(): pass
if x:
    def h(): pass
else:
    class h: pass
"""
    assert names(source) == [
        ("A", 1),
        ("A.f", 1),
        ("A.f", 2),
        ("A", 2),
        ("A.f", 3),
        ("B", 1),
        ("B.f", 1),
        ("f", 1),
        ("f.<locals>.g", 1),
        ("f.<locals>.g", 2),
        ("f", 2),
        ("f.<locals>.g", 3),
        ("h", 1),
        ("h", 2),
    ]


def test_method_kinds() -> None:
    source = b"""\
class A:
    def method(self): pass
    @classmethod
    def by_class(cls): pass
    @staticmethod
    async def static(): pass
    @property
    @abstractmethod
    def size(self): pass
    @size.setter
    def size(self, value): pass
    @size.deleter
    def size(self): pass
    @Base.size.getter
    def size(self): pass
    @functools.cached_property
    def cached(self): pass
    @builtins.staticmethod
    def dotted(): pass
    @other.setter
    def unrelated(self): pass
    @setter
    def bare(self): pass
    @property()
    def called(self): pass
    @other
    @classmethod
    @property
    def stacked(cls): pass
    if x:
        def conditional(self): pass
    @property
    class Inner: pass
@property
def function(): pass
"""
    kinds = [(item.name, item.kind, item.occurrence) for item in analyze(source).definitions]

    assert kinds == [
        ("A", DefinitionKind.CLASS, 1),
        ("method", DefinitionKind.METHOD, 1),
        ("by_class", DefinitionKind.CLASS_METHOD, 1),
        ("static", DefinitionKind.STATIC_METHOD, 1),
        ("size", DefinitionKind.PROPERTY_GETTER, 1),
        ("size", DefinitionKind.PROPERTY_SETTER, 2),
        ("size", DefinitionKind.PROPERTY_DELETER, 3),
        ("size", DefinitionKind.PROPERTY_GETTER, 4),
        ("cached", DefinitionKind.PROPERTY_GETTER, 1),
        ("dotted", DefinitionKind.STATIC_METHOD, 1),
        ("unrelated", DefinitionKind.METHOD, 1),
        ("bare", DefinitionKind.METHOD, 1),
        ("called", DefinitionKind.METHOD, 1),
        ("stacked", DefinitionKind.CLASS_METHOD, 1),
        ("conditional", DefinitionKind.METHOD, 1),
        ("Inner", DefinitionKind.CLASS, 1),
        ("function", DefinitionKind.FUNCTION, 1),
    ]


@pytest.mark.parametrize(
    ("decorator", "expected"),
    [
        (b"(staticmethod)", DefinitionKind.STATIC_METHOD),
        (b"(classmethod)", DefinitionKind.CLASS_METHOD),
        (b"(property)", DefinitionKind.PROPERTY_GETTER),
        (b"(((staticmethod)))", DefinitionKind.STATIC_METHOD),
        (b"(" * 5000 + b"staticmethod" + b")" * 5000, DefinitionKind.STATIC_METHOD),
        (b"(  # comment\n    staticmethod  # comment\n    )", DefinitionKind.STATIC_METHOD),
        (b"(builtins.staticmethod)", DefinitionKind.STATIC_METHOD),
        (b"(builtins).staticmethod", DefinitionKind.STATIC_METHOD),
        (b"((functools).cached_property)", DefinitionKind.PROPERTY_GETTER),
        (b"(size.getter)", DefinitionKind.PROPERTY_GETTER),
        (b"(size.setter)", DefinitionKind.PROPERTY_SETTER),
        (b"((size.deleter))", DefinitionKind.PROPERTY_DELETER),
        (b"(size).setter", DefinitionKind.PROPERTY_SETTER),
        (b"((Base.size).setter)", DefinitionKind.PROPERTY_SETTER),
        (b"((((Base).size)).setter)", DefinitionKind.PROPERTY_SETTER),
        # The same expressions without parentheses do not make another kind either.
        (b"(other.setter)", DefinitionKind.METHOD),
        (b"(other).setter", DefinitionKind.METHOD),
        (b"(setter)", DefinitionKind.METHOD),
        (b"(property())", DefinitionKind.METHOD),
        (b"(property)()", DefinitionKind.METHOD),
        (b"(property,)", DefinitionKind.METHOD),
        (b"(size.setter.other)", DefinitionKind.METHOD),
        (b"()", DefinitionKind.METHOD),
    ],
    ids=lambda value: value[:40].decode() if isinstance(value, bytes) else None,
)
def test_parentheses_do_not_change_the_method_kind(
    decorator: bytes, expected: DefinitionKind
) -> None:
    source = b"class A:\n    @" + decorator + b"\n    def size(self): pass\n"

    report = analyze(source)

    assert report.outcome is ParseOutcome.COMPLETE
    assert report.definitions[1].kind is expected
    assert [text(source, item) for item in report.definitions[1].decorators] == [b"@" + decorator]


@pytest.mark.parametrize("line_break", [b"\n", b"\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("start", [b"", b"\xef\xbb\xbf"], ids=["no bom", "bom"])
def test_ranges_reproduce_the_source(line_break: bytes, start: bytes) -> None:
    signature = """async def größe(
    a: int = (1),  # comment: with colon
    *args: dict[str, "名"],
) -> int:""".encode().replace(b"\n", line_break)
    first, second = "@décor".encode(), b"@b(\n    1,\n)".replace(b"\n", line_break)
    docstring = '"""🙂\n    second line"""'.encode().replace(b"\n", line_break)
    lines = [first, b"# between", second, signature, b"    # before", b"    " + docstring]
    definition = line_break.join([*lines, b"    return a"])
    source = start + line_break.join([b"x = 1", definition, b"y = 2", b""])

    report = analyze(source)
    (item,) = report.definitions

    assert report.outcome is ParseOutcome.COMPLETE
    assert item.name == "größe"
    assert item.is_async
    assert text(source, item.range) == definition
    assert text(source, item.signature) == signature
    assert text(source, item.docstring) == docstring
    assert [text(source, position) for position in item.decorators] == [first, second]
    assert (item.range.start_line, item.range.end_line) == (2, 14)
    assert (item.signature.start_line, item.signature.end_line) == (7, 10)
    assert [name.range.start_line for name in report.module_names] == [1, 15]


@pytest.mark.parametrize(
    ("after", "included"),
    [
        (b"\n    # inside", b"\n    # inside"),
        (b"\n\n\n    # inside, later", b"\n\n\n    # inside, later"),
        (b"  # same line", b"  # same line"),
        (b"\n        # deeper", b"\n        # deeper"),
        (b"\n# outside", b""),
        (b"\n  # less than the body", b""),
        (b"\n\n", b""),
        # Tree-sitter ends a comment before the line feed only.
        (b"\r\n    # inside\r\n", b"\r\n    # inside\r"),
    ],
)
def test_comments_after_the_last_statement(after: bytes, included: bytes) -> None:
    function = b"def f():\n    pass"
    source = function + after + b"\nx = 1\n"

    (item,) = analyze(source).definitions

    assert text(source, item.range) == function + included


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"'a'", b"'a'"),
        (b"# comment\n    r'''a'''", b"r'''a'''"),
        (b"'a' u'b'", b"'a' u'b'"),
        (b"'a'; x = 1", b"'a'"),
        (b"b'a'", None),
        (b"f'a'", None),
        (b"'a' f'b'", None),
        (b"'a' + 'b'", None),
        (b"x = 'a'", None),
        (b"pass\n    'a'", None),
        (b"return 'a'", None),
    ],
)
def test_docstrings(body: bytes, expected: bytes | None) -> None:
    for header in (b"def f():\n    ", b"class A:\n    "):
        source = header + body + b"\n"
        assert text(source, analyze(source).definitions[0].docstring) == expected


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("('a')", "'a'"),
        ("((('a')))", "'a'"),
        ("(\n    # comment\n    'a'  # comment\n    )", "'a'"),
        ("('ä' u'🙂')", "'ä' u'🙂'"),
        ("(('a'\n     r'b'  # comment\n     'c'))", "'a'\n     r'b'  # comment\n     'c'"),
        ('(\r\n    """a\r\n    b"""\r\n    )', '"""a\r\n    b"""'),
        ("('a'); x = 1", "'a'"),
        ("(b'a')", None),
        ("(f'a')", None),
        ("((f'{x}'))", None),
        ("('a' f'b')", None),
        ("(b'a' b'b')", None),
        ("('a',)", None),
        ("('a'),", None),
        ("('a' + 'b')", None),
        ("('a').strip()", None),
        ("(x := 'a')", None),
        ("()", None),
        ("pass\n    ('a')", None),
    ],
)
def test_docstrings_in_parentheses(body: str, expected: str | None) -> None:
    for header in ("def f():\n    ", "class A:\n    "):
        source = f"{header}{body}\n".encode()
        (node,) = ast.parse(source).body
        assert isinstance(node, ast.FunctionDef | ast.ClassDef)

        report = analyze(source)
        position = report.definitions[0].docstring

        assert report.outcome is ParseOutcome.COMPLETE
        assert text(source, position) == (None if expected is None else expected.encode())
        assert (position is None) == (ast.get_docstring(node) is None)
        if position is not None:
            statement = node.body[0]
            assert isinstance(statement, ast.Expr)
            lines = (statement.value.lineno, statement.value.end_lineno)
            assert (position.start_line, position.end_line) == lines


def test_docstring_in_many_parentheses() -> None:
    """Python itself allows fewer of them."""
    source = b"def f():\n    " + b"(" * 5000 + b"'a'" + b")" * 5000 + b"\n"

    assert text(source, analyze(source).definitions[0].docstring) == b"'a'"


def test_imports() -> None:
    source = b"""\
import os, os.path
import a . b as c, d as e
from f import g, h as i
from .. import j
from ... k.l import (m,  # comment
    n as o,
)
from .p import *
from __future__ import annotations
import q.\\
    r
"""
    assert imports(source) == [
        ("os", 0, None, None),
        ("os.path", 0, None, None),
        ("a.b", 0, None, "c"),
        ("d", 0, None, "e"),
        ("f", 0, "g", None),
        ("f", 0, "h", "i"),
        (None, 2, "j", None),
        ("k.l", 3, "m", None),
        ("k.l", 3, "n", "o"),
        ("p", 1, "*", None),
        ("__future__", 0, "annotations", None),
        ("q.r", 0, None, None),
    ]
    ranges = [item.range for item in analyze(source).imports]
    assert text(source, ranges[7]) == b"from ... k.l import (m,  # comment\n    n as o,\n)"
    assert (ranges[7].start_line, ranges[7].end_line) == (5, 7)


def test_imports_inside_other_code() -> None:
    source = b"""\
try:
    import a
except ImportError:
    import b
class C:
    import c
    def f(self):
        with x:
            from d import e
"""
    assert [(item.module, item.parent) for item in analyze(source).imports] == [
        ("a", None),
        ("b", None),
        ("c", 0),
        ("d", 1),
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (b"X = 1", [("X", ASSIGNMENT, False)]),
        (b"X: int = 1", [("X", ASSIGNMENT, False)]),
        (b"X: int", [("X", ModuleNameKind.ANNOTATION, False)]),
        (b"X = Y = 1", [("X", ASSIGNMENT, False), ("Y", ASSIGNMENT, False)]),
        (b"a, (b, *c) = [d, e] = x", [(name, ASSIGNMENT, False) for name in "abcde"]),
        (b"(a) = 1; b = 2", [("a", ASSIGNMENT, False), ("b", ASSIGNMENT, False)]),
        (b"a.b = c[0] = d = 1", [("d", ASSIGNMENT, False)]),
        (b"type T = int", [("T", ModuleNameKind.TYPE_ALIAS, False)]),
        (b"type T[K] = dict[K, int]", [("T", ModuleNameKind.TYPE_ALIAS, False)]),
        (b"__all__ = ['a', 'b']", [("__all__", ASSIGNMENT, False)]),
        (b"type = match = print = 1", [(n, ASSIGNMENT, False) for n in ("type", "match", "print")]),
        (b"if x:\n    a = 1\nelif y:\n    a = 2\nelse:\n    a = 3", [("a", ASSIGNMENT, True)] * 3),
        (b"try:\n    a = 1\nexcept E:\n    b = 1\nfinally:\n    c = 1",
         [(name, ASSIGNMENT, True) for name in "abc"]),
        (b"for i in x:\n    a = 1\nwhile x:\n    b = 1\nwith x as y:\n    c = 1",
         [(name, ASSIGNMENT, True) for name in "abc"]),
        (b"match x:\n    case 1:\n        a: int", [("a", ModuleNameKind.ANNOTATION, True)]),
        # Not recorded: these change a name, or are not assignment statements.
        (b"a += 1\ndel b\n(c := 1)\nf(d=1)\nimport e", []),
        (b"def f(x=1):\n    a = 1\n    global b\n    b = 2\nclass C:\n    c = 1", []),
        (b"def f():\n    if x:\n        type T = int\nlambda: (a := 1)", []),
    ],
)  # fmt: skip
def test_module_level_names(
    source: bytes, expected: list[tuple[str, ModuleNameKind, bool]]
) -> None:
    assert analyze(source).outcome is ParseOutcome.COMPLETE
    assert module_names(source) == expected


def test_module_level_name_has_the_range_of_its_statement() -> None:
    source = b"x = 1\nA, B = (\n    1,\n    2,\n)\n"

    ranges = [item.range for item in analyze(source).module_names]

    assert [text(source, item) for item in ranges[1:]] == [source[6:-1]] * 2
    assert (ranges[1].start_line, ranges[1].end_line) == (2, 5)


def test_usable_parts_of_a_broken_file() -> None:
    source = b"""\
\xef\xbb\xbfFIRST = 1
import a
class A:
    def before(self): pass
    x = = 1
    def after(self): pass
SECOND = 2
def f(: pass
from c import d
"""
    report = analyze(source)

    assert report.outcome is ParseOutcome.PARTIAL
    assert [item.qualified_name for item in report.definitions] == ["A", "A.before", "A.after", "f"]
    assert [item.name for item in report.module_names] == ["FIRST", "SECOND"]
    assert ("a", 0, None, None) in imports(source)
    assert ("c", 0, "d", None) in imports(source)


def test_body_of_a_broken_function_is_not_at_the_module_level() -> None:
    source = b"def (x):\n    local = 1\n    import a\nMODULE = 1\n"

    report = analyze(source)

    assert report.outcome is ParseOutcome.PARTIAL
    assert [item.name for item in report.module_names] == ["MODULE"]
    assert report.definitions == ()
    # The tree no longer shows what surrounds the import.
    assert [(item.module, item.parent) for item in report.imports] == [("a", None)]


def test_error_recovery_can_give_a_wrong_name() -> None:
    """A known limit: the parser looks for the missing name on the next line."""
    source = b"from a import\nB = 1\nC = 2\n"

    assert analyze(source).outcome is ParseOutcome.PARTIAL
    assert imports(source) == [("a", 0, "B", None)]
    assert module_names(source) == [("C", ASSIGNMENT, False)]


def test_random_code_never_gives_a_wrong_report() -> None:
    """Whatever the syntax errors are, the application must accept what the parser finds."""
    parts = [
        b"def f", b"def ", b"class A", b"(", b")", b":", b"\n", b"\n    ", b"\n        ", b"\r\n",
        b"x", b" ", b"=", b"1", b"@d", b"@x.setter", b"import ", b"from ", b".", b",", b"as ",
        b"*", b"if x:", b"else:", b"async ", b"'s'", b'"""', b"\xc3\xa4", b"\xff", b"\0",
        b"type T", b"[", b"]", b"# c", b"\\\n", b"\xef\xbb\xbf", b"pass", b"__future__ ", b";",
    ]  # fmt: skip
    choice = random.Random(29)  # noqa: S311 - reproducible test data
    found = 0
    for _ in range(4000):
        source = b"".join(choice.choices(parts, k=choice.randrange(1, 40)))
        report = analyze(source)
        assert analyze(source) == report
        found += len(report.definitions) + len(report.imports) + len(report.module_names)
    assert found > 100


@pytest.mark.parametrize(
    ("unit", "symbols"),
    [
        (b"def f(): 0\n", 1),
        (b"class A: 0\n", 1),
        (b"import a\n", 1),
        (b"from a import b as c, d\n", 2),
        (b"a = b = 1\n", 2),
        (b"a, (b, c), d = x\n", 4),
        (b"type T = int\n", 1),
        (b"@a\n@b\n@c\ndef f(): 0\n", 4),
        (b"class A:\n    @property\n    def f(self): 0\n    x = 1\n", 3),
    ],
    ids=lambda value: value.decode() if isinstance(value, bytes) else None,
)
def test_every_symbol_counts(unit: bytes, symbols: int) -> None:
    allowed = MAX_SYMBOLS // symbols

    assert analyze(unit * allowed).outcome is ParseOutcome.COMPLETE
    assert analyze(unit * (allowed + 1)) == ParseReport.failed(DiagnosticCode.TOO_MANY_SYMBOLS)


@pytest.mark.parametrize(
    "source",
    [
        b"import " + b"a," * MAX_SYMBOLS + b"a\n",
        b"a = " * (MAX_SYMBOLS + 1) + b"1\n",
        b"a, " * (MAX_SYMBOLS + 1) + b"= x\n",
        b"@a\n" * MAX_SYMBOLS + b"def f(): 0\n",
    ],
    ids=["imports", "chained", "unpacking", "decorators"],
)
def test_one_statement_can_exceed_the_limit(source: bytes) -> None:
    assert analyze(source) == ParseReport.failed(DiagnosticCode.TOO_MANY_SYMBOLS)


def test_longest_names() -> None:
    longest = "ä" * MAX_NAME_CHARACTERS
    outer = "x" * (MAX_NAME_CHARACTERS - len(".<locals>.") - 1)
    too_long = ParseReport.failed(DiagnosticCode.NAME_TOO_LONG)

    for template in ("def {}(): 0", "import {}", "from a import b as {}", "{} = 1", "type {} = a"):
        report = analyze(template.format(longest).encode())
        assert report.outcome is ParseOutcome.COMPLETE, template
        assert analyze(template.format(longest + "a").encode()) == too_long, template
        assert analyze(template.format(longest * 1000).encode()) == too_long, template

    report = analyze(f"def {outer}():\n    def f(): 0\n".encode())
    assert len(report.definitions[1].qualified_name) == MAX_NAME_CHARACTERS
    assert analyze(f"def {outer}():\n    def fg(): 0\n".encode()) == too_long


@pytest.mark.parametrize(
    "gap", [" " * 4000, "\t\f " * 2000, "\\\n" * 3000, "\\\r\n" * 3000, " " * 500_000]
)  # fmt: skip
def test_only_the_normalized_module_name_is_limited(gap: str) -> None:
    too_long = ParseReport.failed(DiagnosticCode.NAME_TOO_LONG)
    longest = "ä" * (MAX_NAME_CHARACTERS - 2)

    for template in ("from {} import x\n", "import {}\n"):
        for module, spaced in (
            ("a.b", f"a{gap}.b"),
            ("a.b.c", f"a.{gap}b{gap}.c"),
            (f"a.{longest}", f"a{gap}.{longest}"),
        ):
            source = template.format(spaced).encode()
            report = analyze(source)
            (statement,) = ast.parse(source).body
            assert isinstance(statement, ast.Import | ast.ImportFrom)
            expected = (
                statement.module
                if isinstance(statement, ast.ImportFrom)
                else statement.names[0].name
            )
            assert report.outcome is ParseOutcome.COMPLETE
            assert [item.module for item in report.imports] == [expected] == [module]
        assert analyze(template.format(f"a{gap}.{longest}x").encode()) == too_long


def test_relative_module_name_with_much_space() -> None:
    source = b"from .. a" + b" " * 5000 + b". b import (x, y as z)\n"

    assert imports(source) == [("a.b", 2, "x", None), ("a.b", 2, "y", "z")]


def test_long_module_name_is_read_only_a_few_times(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise a file of 1 MB could make both processes read 10,000 times most of it."""
    source = b"from a" + b" " * 900_000 + b".b import " + b"x," * (MAX_SYMBOLS - 1) + b"x\n"
    read = 0

    def counted(source: bytes, span: tuple[int, int]) -> str | None:
        nonlocal read
        read += span[1] - span[0]
        return read_name(source, span)

    monkeypatch.setattr("app.parsers.symbols.read_name", counted)
    monkeypatch.setattr("app.parsers.report_reader.read_name", counted)

    assert len(analyze(source).imports) == MAX_SYMBOLS
    assert read < 5 * len(source)


def test_long_decorator_name_is_not_a_symbol_name() -> None:
    source = b"class A:\n    @" + b"x" * 5000 + b"\n    def f(self): pass\n"

    assert [item.kind for item in analyze(source).definitions] == [
        DefinitionKind.CLASS,
        DefinitionKind.METHOD,
    ]


def test_response_limit_in_the_parser_process(monkeypatch: pytest.MonkeyPatch) -> None:
    source = b"import a\n" * 100
    complete = analyze(source)
    size = len(answer(PARSERS, b"python\n" + source))

    monkeypatch.setattr("app.parsers.worker.MAX_RESPONSE_BYTES", size)
    assert analyze(source) == complete
    assert complete.statement_starts == tuple(range(9, 900, 9))

    # Without room for the statements, all symbols are still there.
    monkeypatch.setattr("app.parsers.worker.MAX_RESPONSE_BYTES", size - 1)
    reduced = analyze(source)
    assert reduced == complete.model_copy(update={"statement_starts": None})

    size = len(answer(PARSERS, b"python\n" + source))
    monkeypatch.setattr("app.parsers.worker.MAX_RESPONSE_BYTES", size)
    assert analyze(source) == reduced
    monkeypatch.setattr("app.parsers.worker.MAX_RESPONSE_BYTES", size - 1)
    assert analyze(source) == ParseReport.failed(DiagnosticCode.RESPONSE_TOO_LARGE)


def test_most_symbols_of_a_large_file_fit_into_a_response() -> None:
    """The largest kind of symbol, in a file of about 1 MB."""
    unit = b"    async def f(self):\n        'd'\n" + b"        #" + b"x" * 60 + b"\n"
    source = b"class A:\n" + unit * (MAX_SYMBOLS - 1)

    assert len(source) > 1024 * 1024
    assert len(answer(PARSERS, b"python\n" + source)) < MAX_RESPONSE_BYTES
    assert len(analyze(source).definitions) == MAX_SYMBOLS


def test_nesting_deeper_than_the_recursion_limit() -> None:
    brackets = b"x = " + b"[" * 20_000 + b"]" * 20_000 + b"\ndef f(): 0\n"
    pattern = b"[" * 5_000 + b"a" + b"]" * 5_000 + b" = x\n"

    assert names(brackets) == [("f", 1)]
    assert names(brackets.replace(b"]", b"", 1)) in ([], [("f", 1)])
    assert module_names(pattern) == [("a", ASSIGNMENT, False)]


def expected_definitions(tree: ast.Module) -> Iterator[tuple[str, bool, int, int, int, str | None]]:
    """What Python's own parser finds, in source order."""
    waiting: list[tuple[ast.AST, str]] = [(tree, "")]
    while waiting:
        node, prefix = waiting.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            name = prefix + node.name
            first_line = min([node.lineno, *(item.lineno for item in node.decorator_list)])
            is_async = isinstance(node, ast.AsyncFunctionDef)
            docstring = ast.get_docstring(node, clean=False)
            yield name, is_async, first_line, node.lineno, len(node.decorator_list), docstring
            prefix = name + ("." if isinstance(node, ast.ClassDef) else ".<locals>.")
        waiting.extend((child, prefix) for child in reversed(list(ast.iter_child_nodes(node))))


@pytest.mark.parametrize("module", [ast, dataclasses, enum, functools, inspect, typing])
def test_real_modules_match_the_parser_of_python(module: ModuleType) -> None:
    """Python's standard library is real code that every test machine has."""
    assert module.__file__ is not None
    source = Path(module.__file__).read_bytes()
    tree = ast.parse(source)

    report = analyze(source)

    def docstring(position: SourceRange | None) -> str | None:
        found = text(source, position)
        value = None if found is None else ast.literal_eval(found.decode())
        assert value is None or isinstance(value, str)
        return value

    assert report.outcome is ParseOutcome.COMPLETE
    assert [
        (
            item.qualified_name,
            item.is_async,
            item.range.start_line,
            item.signature.start_line,
            len(item.decorators),
            docstring(item.docstring),
        )
        for item in report.definitions
    ] == sorted(expected_definitions(tree), key=lambda item: item[2])

    expected: list[tuple[int, str | None, str | None, str | None]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            expected += [(node.lineno, name.name, None, name.asname) for name in node.names]
        elif isinstance(node, ast.ImportFrom):
            expected += [(node.lineno, node.module, name.name, name.asname) for name in node.names]
    assert [
        (item.range.start_line, item.module, item.name, item.alias) for item in report.imports
    ] == sorted(expected, key=lambda item: item[0])
