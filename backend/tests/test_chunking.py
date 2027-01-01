"""Tests for the chunks of a file."""

import ast
import dataclasses
import enum
import hashlib
import inspect
import random
import typing
from collections import Counter
from pathlib import Path
from types import ModuleType

import pytest

from app.chunking.chunker import chunk_file
from app.chunking.chunks import Chunk, ChunkKind, FileVersion, embedding_text
from app.ingestion.repository_url import RepositoryURL
from app.parsers.report import (
    MAX_SYMBOLS,
    DiagnosticCode,
    ParseOutcome,
    ParseReport,
    ParserLanguage,
)
from app.parsers.report_reader import read_report
from app.parsers.syntax_tree import create_parser
from app.parsers.worker import answer

PARSERS = {ParserLanguage.PYTHON: create_parser(ParserLanguage.PYTHON)}
FILE = FileVersion(RepositoryURL("owner", "name"), "src/größe.py", "a" * 40)
BYTE_ORDER_MARK = b"\xef\xbb\xbf"


def parse(source: bytes) -> ParseReport:
    return read_report(answer(PARSERS, b"python\n" + source), source)


def chunks(source: bytes, file: FileVersion = FILE) -> tuple[Chunk, ...]:
    return chunk_file(file, source, parse(source))


def by_name(source: bytes) -> dict[tuple[str, int], Chunk]:
    return {(chunk.qualified_name, chunk.occurrence): chunk for chunk in chunks(source)}


def parts(chunk: Chunk, source: bytes) -> list[bytes]:
    return [source[span.start_byte : span.end_byte] for span in chunk.spans]


def texts(source: bytes) -> list[tuple[ChunkKind, str, list[bytes]]]:
    return [(item.kind, item.qualified_name, parts(item, source)) for item in chunks(source)]


def check(source: bytes) -> tuple[Chunk, ...]:
    """Check what must be true for the chunks of every file, and return them."""
    report = parse(source)
    result = chunk_file(FILE, source, report)
    covered = bytearray(len(source))
    for chunk in result:
        previous = 0
        for span, content in zip(chunk.spans, parts(chunk, source), strict=True):
            assert previous <= span.start_byte < span.end_byte
            previous = span.end_byte
            assert content.strip(b" \t\f\r\n")
            assert content.rstrip(b" \t\f\r\n") == content
            assert span.start_line == source.count(b"\n", 0, span.start_byte) + 1
            assert span.end_line == source.count(b"\n", 0, span.end_byte) + 1
            covered[span.start_byte : span.end_byte] = b"\1" * len(content)
        text = embedding_text(chunk, source).encode()
        assert hashlib.sha256(text).hexdigest() == chunk.embedding_input_hash
        if chunk.definitions:
            definition = report.definitions[chunk.definitions[0]]
            assert chunk.qualified_name == definition.qualified_name
            assert chunk.occurrence == definition.occurrence
            for index in chunk.definitions[1:]:
                nested = report.definitions[index]
                assert nested.qualified_name.startswith(chunk.qualified_name + ".<locals>.")
                assert chunk.spans[0].end_byte >= nested.signature.end_byte

    start = len(BYTE_ORDER_MARK) if source.startswith(BYTE_ORDER_MARK) else 0
    missing = bytes(
        byte for byte, seen in zip(source[start:], covered[start:], strict=True) if not seen
    )
    assert missing.strip(b" \t\f\r\n") == b""
    members = [index for chunk in result for index in chunk.definitions]
    assert sorted(members) == list(range(len(report.definitions)))
    assert len({chunk.identity for chunk in result}) == len(result)
    return result


def test_kinds_and_places_of_chunks() -> None:
    source = b'''\
"""Module."""
import os

@decorator
class A(Base):
    """Class."""

    x = 1  # comment

    # before f
    @property
    def f(self) -> int:
        """Method."""
        return 1

    y = 2
    async def g(self): pass

    class Inner:
        z = 3
        def h(self):
            pass

LIMIT = 1

@decorator
async def function(
    a,
):
    return a
if x:
    def conditional():
        pass
'''
    assert texts(source) == [
        (
            ChunkKind.MODULE,
            "",
            [b'"""Module."""\nimport os', b"LIMIT = 1", b"if x:"],
        ),
        (
            ChunkKind.CLASS,
            "A",
            [
                b'@decorator\nclass A(Base):\n    """Class."""\n\n    x = 1  # comment\n\n'
                b"    # before f\n    @property\n    def f(self) -> int:",
                b"    y = 2\n    async def g(self):",
                b"    class Inner:",
            ],
        ),
        (
            ChunkKind.METHOD,
            "A.f",
            [b'    @property\n    def f(self) -> int:\n        """Method."""\n        return 1'],
        ),
        (ChunkKind.METHOD, "A.g", [b"    async def g(self): pass"]),
        (ChunkKind.CLASS, "A.Inner", [b"    class Inner:\n        z = 3\n        def h(self):"]),
        (ChunkKind.METHOD, "A.Inner.h", [b"        def h(self):\n            pass"]),
        (
            ChunkKind.FUNCTION,
            "function",
            [b"@decorator\nasync def function(\n    a,\n):\n    return a"],
        ),
        (ChunkKind.FUNCTION, "conditional", [b"    def conditional():\n        pass"]),
    ]
    lines = [[(span.start_line, span.end_line) for span in item.spans] for item in check(source)]
    assert lines[:3] == [[(1, 2), (24, 24), (31, 31)], [(4, 12), (16, 17), (19, 19)], [(11, 14)]]


def test_nested_definitions_stay_in_the_chunk_of_the_outermost_function() -> None:
    source = b"""\
def outer():
    def inner():
        class Local:
            def deep(self): pass
    return inner
class A:
    def method(self):
        def helper(): pass
    def other(self): pass
"""
    result = check(source)
    names = [item.qualified_name for item in parse(source).definitions]

    assert [[names[index] for index in chunk.definitions] for chunk in result] == [
        [
            "outer",
            "outer.<locals>.inner",
            "outer.<locals>.inner.<locals>.Local",
            "outer.<locals>.inner.<locals>.Local.deep",
        ],
        ["A"],
        ["A.method", "A.method.<locals>.helper"],
        ["A.other"],
    ]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (b"", []),
        (b" \r\n\t\n", []),
        (BYTE_ORDER_MARK, []),
        (BYTE_ORDER_MARK + b"\n", []),
        (BYTE_ORDER_MARK + b"x = 1\n", [(ChunkKind.MODULE, "", [b"x = 1"])]),
        (b"# only a comment", [(ChunkKind.MODULE, "", [b"# only a comment"])]),
        (b"\n\nx = 1\n\n\ny = 2\n\n", [(ChunkKind.MODULE, "", [b"x = 1\n\n\ny = 2"])]),
        (BYTE_ORDER_MARK + b"def f(): 0", [(ChunkKind.FUNCTION, "f", [b"def f(): 0"])]),
        (b"class A: pass", [(ChunkKind.CLASS, "A", [b"class A: pass"])]),
        (b"class A: x = 1; y = 2\n", [(ChunkKind.CLASS, "A", [b"class A: x = 1; y = 2"])]),
        (
            b"def f(): pass; x = 1\ny = 2",
            [
                (ChunkKind.MODULE, "", [b"y = 2"]),
                (ChunkKind.FUNCTION, "f", [b"def f(): pass; x = 1"]),
            ],
        ),
    ],
)
def test_small_files(source: bytes, expected: list[tuple[ChunkKind, str, list[bytes]]]) -> None:
    assert parse(source).outcome is ParseOutcome.COMPLETE
    assert texts(source) == expected
    check(source)


def test_one_line_methods() -> None:
    source = b"""\
class A:
    def f(self): return {1: 2}
    def g(self, a={1: 2}, b=lambda: 0) -> "x:y": pass  # comment
    async def h(self): ...; x = 1
    z = 1
"""
    result = check(source)

    assert parts(result[0], source) == [
        b"class A:\n    def f(self):",
        b'    def g(self, a={1: 2}, b=lambda: 0) -> "x:y":',
        b"    async def h(self):",
        b"    z = 1",
    ]
    assert parts(result[1], source) == [b"    def f(self): return {1: 2}"]
    assert parts(result[3], source) == [b"    async def h(self): ...; x = 1"]
    assert b"# comment" in parts(result[2], source)[0]


def test_hashes_have_the_documented_values() -> None:
    """These values are stored. If this test fails, the chunker version must change.

    The expected values are built here step by step, and the fixed ones prove that they are the same
    on every platform.
    """

    def framed(*values: bytes) -> bytes:
        return b"".join(len(value).to_bytes(8, "big") + value for value in values)

    source = b"class A:\r\n    def f(self): pass\r\n    x = '\xff'\r\n"
    chunk = chunks(source)[0]

    spans = (b"class A:\r\n    def f(self):", b"    x = '\xff'")
    content = hashlib.sha256(framed(*spans)).hexdigest()
    path = "src/größe.py".encode()
    fields = (b"https://github.com/owner/name", path, b"class", b"A", b"1", b"1")
    identity = hashlib.sha256(framed(*fields)).hexdigest()
    text = "File: src/größe.py\nSymbol: A\n\nclass A:\n    def f(self):\n    x = '\\xff'"

    assert parts(chunk, source) == list(spans)
    assert embedding_text(chunk, source) == text
    assert (
        chunk.content_hash
        == content
        == "8869feedf5d63a3c845ab2c66281c8af51995332e2e3d2d7d259056591373599"
    )
    assert (
        chunk.identity
        == identity
        == "5416e415456654a12daa74a2a45cd0a5b06536ab6dae356b94c40560bbc72f01"
    )
    assert (
        chunk.embedding_input_hash
        == hashlib.sha256(text.encode()).hexdigest()
        == "19fad106bc60270f335537299d253fb46cc57cba825ce65b0df0ce45767424a2"
    )


def test_module_text_has_no_symbol() -> None:
    source = b"x = 1\ndef f(): pass\ny = 2\n"

    chunk = chunks(source)[0]

    assert embedding_text(chunk, source) == "File: src/größe.py\n\nx = 1\ny = 2"


def test_span_borders_change_the_content_hash() -> None:
    """The separator makes both texts equal, but the code comes from different places."""
    one_span = b"class A:\n    x = 1\n    y = 1\n"
    joined = b"x = 1\ny = 1\n"
    separate = b"x = 1\ndef f(): pass\ny = 1\n"

    first, second = chunks(joined)[0], chunks(separate)[0]

    assert embedding_text(first, joined) == embedding_text(second, separate)
    assert first.embedding_input_hash == second.embedding_input_hash
    assert first.identity == second.identity
    assert first.content_hash != second.content_hash
    assert len(chunks(one_span)[0].spans) == 1


CLASS = b"""\
import os
class A:
    def f(self, a):
        return a
    def g(self): pass
def h(): pass
"""


def changed(old: bytes, new: bytes) -> set[tuple[str, int]]:
    """Return the chunks whose hashes differ. All identities must be equal."""
    before, after = by_name(old), by_name(new)
    assert {item.identity for item in before.values()} == {item.identity for item in after.values()}
    result = set()
    for key, chunk in before.items():
        other = after[key]
        is_same = chunk.content_hash == other.content_hash
        assert is_same == (chunk.embedding_input_hash == other.embedding_input_hash)
        if not is_same:
            result.add(key)
    return result


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        pytest.param(b"return a", b"return a + 1", {("A.f", 1)}, id="body"),
        pytest.param(b"return a", b"return a\n\n\n", set(), id="blank lines after the body"),
        pytest.param(b"(self, a)", b"(self, a=1)", {("A", 1), ("A.f", 1)}, id="signature"),
        pytest.param(b"    def g", b"    @x\n    def g", {("A", 1), ("A.g", 1)}, id="decorator"),
        pytest.param(
            b"    def g", b"    @staticmethod\n    def g", {("A", 1), ("A.g", 1)}, id="method kind"
        ),
        pytest.param(b"    def g", b"    x = 1\n    def g", {("A", 1)}, id="attribute"),
        pytest.param(b"(self): pass", b"(self): return 1", {("A.g", 1)}, id="one-line body"),
        pytest.param(b"import os", b"import os, sys", {("", 1)}, id="import"),
        pytest.param(b"import os", b"# new\nimport os", {("", 1)}, id="line at the top"),
        pytest.param(b"import os", b"\n\n\nimport os", set(), id="blank lines at the top"),
    ],
)
def test_changes_affect_only_their_chunks(
    old: bytes, new: bytes, expected: set[tuple[str, int]]
) -> None:
    assert CLASS.count(old) == 1
    assert changed(CLASS, CLASS.replace(old, new)) == expected


def test_line_at_the_top_moves_only_the_ranges() -> None:
    before, after = chunks(CLASS)[1:], chunks(b"# new line\n" + CLASS)[1:]

    for old, new in zip(before, after, strict=True):
        assert [span.start_line + 1 for span in old.spans] == [s.start_line for s in new.spans]
        assert [span.start_byte + 11 for span in old.spans] == [s.start_byte for s in new.spans]
        assert dataclasses.replace(new, spans=old.spans) == old


def test_line_endings_do_not_need_a_new_embedding() -> None:
    source = CLASS + b"def k():\n    '''a\n    b'''  \n    # end\n"
    windows = source.replace(b"\n", b"\r\n")

    before, after = check(source), check(windows)

    for old, new in zip(before, after, strict=True):
        assert new.identity == old.identity
        assert new.embedding_input_hash == old.embedding_input_hash
        # The content hash describes the exact bytes.
        several_lines = any(b"\n" in part for part in parts(old, source))
        assert (new.content_hash != old.content_hash) == several_lines
    assert embedding_text(after[-1], windows) == embedding_text(before[-1], source)
    assert parts(after[-1], windows) == [b"def k():\r\n    '''a\r\n    b'''  \r\n    # end"]


def test_other_line_endings_are_kept() -> None:
    source = b"x = '''a\rb\r\r\nc'''\n"

    (chunk,) = chunks(source)

    assert embedding_text(chunk, source).endswith("x = '''a\rb\r\nc'''")


def test_duplicate_names_have_different_identities() -> None:
    source = b"""\
class A:
    @property
    def size(self): return 1
    @size.setter
    def size(self, value): pass
class A:
    def size(self): return 1
def size(): return 1
def size(): return 1
"""
    result = check(source)

    assert [(item.qualified_name, item.occurrence) for item in result] == [
        ("A", 1),
        ("A.size", 1),
        ("A.size", 2),
        ("A", 2),
        ("A.size", 3),
        ("size", 1),
        ("size", 2),
    ]
    # Equal code has the same hashes. Only the identity tells these two apart.
    assert result[5].content_hash == result[6].content_hash
    assert result[5].embedding_input_hash == result[6].embedding_input_hash


def test_identity_depends_on_repository_and_path_but_not_on_the_commit() -> None:
    source = b"def f(): pass\n"

    def identity(**changes: object) -> Chunk:
        return chunks(source, dataclasses.replace(FILE, **changes))[0]  # type: ignore[arg-type]

    original = identity()
    assert identity(commit_sha="b" * 40).identity == original.identity
    others = [identity(path="a.py"), identity(repository=RepositoryURL("owner", "other"))]
    assert len({original.identity, *(item.identity for item in others)}) == 3
    assert {item.content_hash for item in others} == {original.content_hash}
    assert others[0].embedding_input_hash != original.embedding_input_hash
    assert others[1].embedding_input_hash == original.embedding_input_hash


def test_broken_code_stays_in_a_chunk() -> None:
    source = b"import a\nx = = 1\ndef f(): pass\nclass A:\n    y = )\n    def g(self): pass\n"

    result = check(source)

    assert parse(source).outcome is ParseOutcome.PARTIAL
    assert b"x = = 1" in parts(result[0], source)[0]
    assert [item.qualified_name for item in result] == ["", "f", "A", "A.g"]


def test_file_without_symbols_because_of_a_failure_is_rejected() -> None:
    with pytest.raises(ValueError, match="could not be parsed"):
        chunk_file(FILE, b"x = 1", ParseReport.failed(DiagnosticCode.TIMEOUT))


@pytest.mark.parametrize("module", [ast, dataclasses, enum, inspect, typing])
def test_real_modules(module: ModuleType) -> None:
    assert module.__file__ is not None
    assert len(check(Path(module.__file__).read_bytes())) > 10


def test_random_code() -> None:
    pieces = [
        b"def f", b"def ", b"class A", b"(self)", b")", b":", b"\n", b"\n    ", b"\n        ",
        b"\r\n", b"x", b" ", b"=", b"1", b"@d\n", b"@d\n    ", b"import a", b"if x:", b"else:",
        b"async ", b"'s'", b'"""', b"\xc3\xa4", b"\xff", b"\0", b"\f", b"# c", b"\\\n",
        b"\xef\xbb\xbf", b"pass", b";", b"\ndef f(): pass", b"\n    def g(self): pass\n",
        b"\nclass A:\n", b"\n    class B:\n        ",
    ]  # fmt: skip
    choice = random.Random(30)  # noqa: S311 - reproducible test data
    kinds: Counter[ChunkKind] = Counter()
    several_spans = 0
    for _ in range(3000):
        result = check(b"".join(choice.choices(pieces, k=choice.randrange(1, 40))))
        kinds.update(chunk.kind for chunk in result)
        several_spans += sum(len(chunk.spans) > 1 for chunk in result)
    assert min(kinds[kind] for kind in ChunkKind) > 100
    assert several_spans > 100


def test_most_symbols() -> None:
    method = b"    def f(self): pass\n"
    source = b"class A:\n" + method * (MAX_SYMBOLS - 1)
    nested = b"def f():\n" + method * (MAX_SYMBOLS - 1)

    result = chunks(source)
    assert len(result) == MAX_SYMBOLS
    assert len(result[0].spans) == MAX_SYMBOLS - 1
    assert result[-1].occurrence == MAX_SYMBOLS - 1
    (chunk,) = chunks(nested)
    assert len(chunk.definitions) == MAX_SYMBOLS


def test_deep_nesting() -> None:
    for word in (b"class A:", b"def f():"):
        depth = 90
        lines = [b" " * level + word for level in range(depth)]
        result = check(b"\n".join(lines) + b"\n" + b" " * depth + b"pass\n")
        assert len(result) == (depth if word.startswith(b"class") else 1)
    brackets = b"def f():\n    return " + b"[" * 20_000 + b"]" * 20_000
    assert len(check(brackets)) == 1


def test_long_path_is_processed_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Otherwise a path of 1 MB and 10,000 chunks would mean hashing 20 GB."""

    class CountedPath(str):
        __slots__ = ()
        encoded = 0

        def encode(self, encoding: str = "utf-8", errors: str = "strict") -> bytes:
            CountedPath.encoded += 1
            return super().encode(encoding, errors)

        def __format__(self, format_spec: str) -> str:
            CountedPath.encoded += 1
            return str(self)

    file = dataclasses.replace(FILE, path=CountedPath("a" * 1_000_000))

    assert len(chunks(b"def f(): 0\n" * 1000, file)) == 1000
    assert CountedPath.encoded == 2
