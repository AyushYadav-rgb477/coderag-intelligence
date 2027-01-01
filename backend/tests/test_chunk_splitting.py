"""Tests for the token limit of chunks."""

import ast
import dataclasses
import enum
import hashlib
import inspect
import random
import shutil
import typing
from collections import Counter
from itertools import pairwise
from pathlib import Path
from types import ModuleType

import pytest
from chunk_helpers import FILE, TOKENIZER, check, chunks, contents, parse, text_chunks

from app.chunking.chunker import Chunker, TokenLimitError
from app.chunking.chunks import Chunk, ChunkKind, embedding_text
from app.chunking.header import Header, HeaderBuilder
from app.chunking.splitter import SplitPlace
from app.chunking.tokenizer import (
    TOKENIZER_FILE,
    TOKENIZER_SHA256,
    EmbeddingTokenizer,
    TokenizerFileError,
)
from app.parsers.report import DiagnosticCode, ParseReport

STATEMENT, LINE, INSIDE_LINE = SplitPlace

# "File: src/größe.py" and the two special tokens.
MODULE_TOKENS = TOKENIZER.count_input(Header(FILE.path, "").text)


def places(result: tuple[Chunk, ...]) -> list[SplitPlace | None]:
    return [chunk.split_place for chunk in result]


def rejoined(result: tuple[Chunk, ...], source: bytes) -> bytes:
    return b"".join(content for chunk in result for content in contents(chunk, source))


# The tokenizer


def test_tokenizer_counts_like_bert() -> None:
    assert TOKENIZER.count_input("") == 2
    assert TOKENIZER.count_input("def get_user(): pass") == 2 + 8
    assert TOKENIZER.count_each(["a b", "", " \n"]) == [2, 0, 0]


@pytest.mark.parametrize("tokens", [510, 511, 512, 513, 5000])
def test_tokenizer_cuts_nothing_off_and_adds_nothing(tokens: int) -> None:
    assert TOKENIZER.count_input("a " * (tokens - 2)) == tokens
    assert TOKENIZER.count_each(["a " * tokens, "a"]) == [tokens, 1]


@pytest.mark.parametrize("window", [7, 8, 20, 101])
def test_windows_do_not_change_the_words(monkeypatch: pytest.MonkeyPatch, window: int) -> None:
    pieces = ["word", "longword" * 13, " ", "[SEP]", "[MASK]", "##", "\u0301", "한", "é", "(", "\0"]
    choice = random.Random(5)  # noqa: S311 - reproducible test data
    for _ in range(300):
        text = "".join(choice.choices(pieces, k=40))
        expected = list(TOKENIZER.words(text))
        with monkeypatch.context() as patch:
            patch.setattr("app.chunking.tokenizer.WINDOW_CHARACTERS", window)
            assert list(TOKENIZER.words(text)) == expected
            assert TOKENIZER.count_each([text, "a", text]) == [
                TOKENIZER.count_input(text) - 2,
                1,
                TOKENIZER.count_input(text) - 2,
            ]


def test_truncation_and_padding_of_the_file_are_switched_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    content = TOKENIZER_FILE.read_text(encoding="utf-8")
    truncation = '{"direction": "Right", "max_length": 8, "strategy": "LongestFirst", "stride": 0}'
    padding = (
        '{"strategy": {"Fixed": 20}, "direction": "Right", "pad_to_multiple_of": null, '
        '"pad_id": 0, "pad_type_id": 0, "pad_token": "[PAD]"}'
    )
    for old, new in (('"truncation": null', truncation), ('"padding": null', padding)):
        assert content.count(old) == 1
        content = content.replace(old, old.replace("null", new))
    file = tmp_path / "tokenizer.json"
    file.write_text(content, encoding="utf-8", newline="\n")
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    monkeypatch.setattr("app.chunking.tokenizer.TOKENIZER_SHA256", digest)

    tokenizer = EmbeddingTokenizer(file)

    assert tokenizer.count_input("a " * 100) == 102
    assert tokenizer.count_input("a") == 3


def test_changed_tokenizer_file_is_rejected(tmp_path: Path) -> None:
    assert hashlib.sha256(TOKENIZER_FILE.read_bytes()).hexdigest() == TOKENIZER_SHA256
    file = tmp_path / "tokenizer.json"
    shutil.copy(TOKENIZER_FILE, file)
    assert EmbeddingTokenizer(file)
    file.write_bytes(file.read_bytes() + b"\n")

    with pytest.raises(TokenizerFileError, match="SHA-256"):
        EmbeddingTokenizer(file)


# The limit


@pytest.mark.parametrize("target", [64, 65, 384, 511, 512])
def test_exact_limits(target: int) -> None:
    def source(tokens: int) -> bytes:
        return b"a\n" * (tokens - MODULE_TOKENS)

    for tokens in (target - 1, target):
        (chunk,) = check(source(tokens), target)
        assert (chunk.token_count, chunk.split_place) == (tokens, None)

    result = check(source(target + 1), target)
    assert [chunk.token_count for chunk in result] == [target, MODULE_TOKENS + 1]


@pytest.mark.parametrize("target", [-1, 0, 63, 513])
def test_target_outside_the_range_is_rejected(target: int) -> None:
    with pytest.raises(ValueError, match="64 to 512"):
        Chunker(TOKENIZER, target)


def test_default_target() -> None:
    source = b"a\n" * 1000
    assert Chunker(TOKENIZER).chunk_file(FILE, source, parse(source)) == chunks(source, target=384)


def test_wrong_count_is_an_error_and_not_a_silent_cut() -> None:
    class Wrong(EmbeddingTokenizer):
        def count_input(self, text: str) -> int:
            return super().count_input(text) + 1

    source = b"a\n" * (512 - MODULE_TOKENS)

    with pytest.raises(TokenLimitError, match="513 tokens"):
        Chunker(Wrong(), 512).chunk_file(FILE, source, None)


# The places of cuts


def test_statements_are_preferred_to_lines() -> None:
    source = b"def f():\n" + b"    x = [\n        1,\n        2,\n    ]\n" * 20

    result = check(source, 64)

    assert places(result) == [None] + [STATEMENT] * (len(result) - 1)
    assert len(result) > 3
    for chunk in result[1:]:
        assert contents(chunk, source)[0].startswith(b"    x = [\n")
        assert contents(chunk, source)[0].endswith(b"    ]" if chunk is result[-1] else b"    ]\n")


def test_large_statement_is_split_at_lines() -> None:
    source = b"a = 1\nx = [\n" + b"    'text',\n" * 50 + b"]\nb = 2\nc = 3\n"

    result = check(source, 64)

    assert places(result)[:3] == [None, STATEMENT, LINE]
    assert contents(result[0], source) == [b"a = 1\n"]
    assert contents(result[2], source)[0].startswith(b"    'text',\n")


def test_long_line_is_split_between_words() -> None:
    source = b"a = 1\nx = '" + b"word, " * 200 + b"'\nb = 2\n"

    result = check(source, 64)

    assert places(result)[:3] == [None, STATEMENT, INSIDE_LINE]
    assert set(places(result)[2:-1]) == {INSIDE_LINE}
    for chunk in result[2:]:
        assert contents(chunk, source)[0].startswith((b"word", b",", b"'", b"b = 2"))
    # The end of a long line and the code after it share a part.
    assert contents(result[-1], source)[0].endswith(b"b = 2")


def test_long_word_is_split_between_characters() -> None:
    word = "qzxjkvwq" * 12
    assert len(list(TOKENIZER.words(word))) == 1
    source = f"{word}\n".encode()
    file = dataclasses.replace(FILE, path="a" * 90 + "/" + "qzx" * 30)

    result = check(source, 64, file)

    assert len(result) > 1
    assert places(result) == [None] + [INSIDE_LINE] * (len(result) - 1)


def test_statements_that_are_not_known_give_lines() -> None:
    source = b"x = [\n    1,\n]\n" * 50
    report = parse(source)
    assert report.statement_starts

    result = check(source, 64, report=report.model_copy(update={"statement_starts": None}))

    assert set(places(result)) == {None, LINE}
    assert set(places(check(source, 64))) == {None, STATEMENT}


def test_class_with_several_spans() -> None:
    method = b"    def method(self): return 1\n    attribute = 1\n"
    source = b"class A:\n" + method * 40

    result = [chunk for chunk in check(source, 64) if chunk.kind is ChunkKind.CLASS]

    assert len(result) > 5
    assert set(places(tuple(result))) == {None, STATEMENT}
    assert all(len(chunk.spans) > 1 for chunk in result)
    for chunk in result:
        code = embedding_text(chunk, source).split("\n\n", 1)[1]
        assert "return 1" not in code
        assert code == "\n".join(part.decode() for part in contents(chunk, source))


def test_large_span_of_a_class_is_split_too() -> None:
    values = b"".join(b"    x%d = 1\n" % number for number in range(60))
    source = b"class A:\n    def f(self): return 1\n" + values + b"    def g(self): return 2\n"

    result = [chunk for chunk in check(source, 64) if chunk.kind is ChunkKind.CLASS]

    assert len(result) > 3
    assert [chunk.definitions for chunk in result] == [(0,)] * len(result)


def test_nested_definitions_belong_to_all_parts_with_their_code() -> None:
    body = b"        x = 1\n" * 30
    source = b"def f():\n    def g():\n" + body + b"    def h():\n" + body + b"    return g\n"

    result = check(source, 64)

    names = [item.qualified_name for item in parse(source).definitions]
    mapped = [[names[index] for index in chunk.definitions] for chunk in result]
    assert mapped[0] == ["f", "f.<locals>.g"]
    assert all(item[0] == "f" for item in mapped)
    assert sum("f.<locals>.g" in item for item in mapped) > 2
    assert sum("f.<locals>.h" in item for item in mapped) > 2
    assert sum(len(item) == 3 for item in mapped) <= 1
    assert "f.<locals>.g" not in mapped[-1]


# Identity and hashes


def test_parts_have_their_own_identity() -> None:
    source = b"def f():\n" + b"    x = 1\n" * 100

    result = check(source, 64)

    assert [chunk.part for chunk in result] == list(range(1, len(result) + 1))
    assert {chunk.qualified_name for chunk in result} == {"f"}
    # The first part has the identity of the chunk that was not split.
    assert result[0].identity == chunks(b"def f(): pass\n", target=64)[0].identity


def test_change_in_one_part_keeps_the_parts_before_it() -> None:
    lines = [b"    x%d = 1\n" % number for number in range(100)]
    before = check(b"def f():\n" + b"".join(lines), 64)
    lines[-1] = b"    y = 2\n"
    after = check(b"def f():\n" + b"".join(lines), 64)

    assert before[:-1] == after[:-1]
    assert before[-1].identity == after[-1].identity
    assert before[-1].content_hash != after[-1].content_hash


@pytest.mark.parametrize("target", [64, 384, 512])
def test_line_endings_do_not_change_the_parts(target: int) -> None:
    source = Path(enum.__file__).read_bytes().replace(b"\r\n", b"\n")
    source += b"y = '" + b"word, " * 1000 + b"'\n"

    before = check(source, target)
    after = check(source.replace(b"\n", b"\r\n"), target)

    def values(chunk: Chunk) -> tuple[object, ...]:
        return (
            chunk.identity,
            chunk.embedding_input_hash,
            chunk.split_place,
            chunk.token_count,
            chunk.definitions,
            [(span.start_line, span.end_line) for span in chunk.spans],
        )

    assert [values(chunk) for chunk in before] == [values(chunk) for chunk in after]


def test_chunks_are_the_same_every_time() -> None:
    source = Path(inspect.__file__).read_bytes()

    assert chunks(source, target=64) == chunks(source, target=64)


# Unicode


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("größe", id="accents"),
        pytest.param("e\u0301x", id="combining marks"),
        pytest.param("한국어", id="one character with several tokens"),
        pytest.param("漢字", id="each character is a word"),
        pytest.param("👩‍💻🎉", id="emoji"),
        pytest.param("\u202eabc", id="invisible characters"),
        pytest.param("İ≠ﷺ½", id="characters that the tokenizer changes"),
        pytest.param("мир", id="cyrillic"),
    ],
)
@pytest.mark.parametrize("separator", ["", " ", ","])
def test_no_character_is_cut(text: str, separator: str) -> None:
    line = (text + separator) * 400
    source = f"x = '{line}'\n".encode()

    result = check(source, 64)

    for chunk in result:
        for content in contents(chunk, source):
            content.decode()  # Fails if a character is cut.
        assert "\\x" not in embedding_text(chunk, source)
    assert rejoined(result, source) == source.rstrip()


def test_invalid_bytes_are_not_cut() -> None:
    source = b"# " + b"\xff\xfeabc\xc3 \xe4\xbd" * 300 + b"\n"

    result = check(source, 64)

    assert len(result) > 10
    complete = "".join(embedding_text(chunk, source).split("\n\n", 1)[1] for chunk in result)
    assert complete == source.rstrip().decode(errors="backslashreplace")


# Plain text


def test_plain_text_is_split_at_lines() -> None:
    source = "# Überschrift\r\n\r\nEin Satz mit Wörtern.\r\n".encode() * 50

    result = check(source, 64, is_text=True)

    assert {chunk.kind for chunk in result} == {ChunkKind.TEXT}
    assert set(places(result)) == {None, LINE}
    assert all(not chunk.definitions for chunk in result)
    assert result == text_chunks(source, target=64)


# The header


def test_header_at_its_limit() -> None:
    """Half of 64 tokens. "File", ":" and each letter and slash are one token."""
    path = "a/" * 14 + "bc"
    (chunk,) = check(b"x\n", 64, dataclasses.replace(FILE, path=path))
    assert TOKENIZER.count_each([chunk.header.text]) == [31]
    assert not chunk.has_short_header

    (chunk,) = check(b"x\n", 64, dataclasses.replace(FILE, path="/" + path))
    assert TOKENIZER.count_each([chunk.header.text]) == [32]
    assert not chunk.has_short_header

    long_path = "a/" + path
    (chunk,) = check(b"x\n", 64, dataclasses.replace(FILE, path=long_path))
    assert TOKENIZER.count_each([chunk.header.text]) == [32]
    assert chunk.header == Header("…" + long_path[2:], "")
    assert chunk.has_short_header


def test_short_header_changes_only_the_embedding_input() -> None:
    paths = ["a/" * 500 + "main.py", "b/" + "a/" * 499 + "main.py"]
    source = b"class A:\n    def method(self): pass\n"
    first, second = (check(source, 384, dataclasses.replace(FILE, path=path)) for path in paths)

    for one, other, path in zip(first, second, paths, strict=False):
        assert one.has_short_header and other.has_short_header
        assert one.file.path == paths[0]
        assert other.file.path == paths[1]
        assert one.header == other.header
        assert one.header.path.startswith("…")
        assert one.header.path.endswith("a/main.py")
        assert embedding_text(one, source).startswith(f"File: {one.header.path}\n")
        # The code and the shown header are equal, but these are different chunks.
        assert one.embedding_input_hash == other.embedding_input_hash
        assert one.identity != other.identity
        fields = (b"https://github.com/owner/name", path.encode())
        digest = hashlib.sha256()
        for value in (*fields, one.kind.encode(), one.qualified_name.encode(), b"1", b"1"):
            digest.update(len(value).to_bytes(8, "big") + value)
        assert digest.hexdigest() in {one.identity, other.identity}


def test_long_symbol_is_shortened_after_the_path() -> None:
    names = ["Aaa" + "_b" * 30, "Ccc" + "_d" * 30]
    source = f"class {names[0]}:\n  class {names[1]}:\n    def last(self): pass\n".encode()

    *_, chunk = check(source, 64)

    assert chunk.qualified_name == f"{names[0]}.{names[1]}.last"
    assert chunk.header.path == "…"
    assert chunk.header.symbol.startswith("…")
    assert chunk.header.symbol.endswith("_d_d.last")


@pytest.mark.parametrize(
    "path",
    [
        pytest.param("x" * 1_000_000, id="one word"),
        pytest.param("\u0301" * 500_000, id="no tokens"),
        pytest.param(" " * 1_000_000, id="spaces"),
        pytest.param("a/" * 500_000, id="many words"),
        pytest.param("한" * 300_000, id="large characters"),
        pytest.param("a\n" * 500_000, id="lines"),
    ],
)
def test_hostile_path(path: str) -> None:
    source = b"def f(): pass\n"
    for target in (64, 512):
        (chunk,) = check(source, target, dataclasses.replace(FILE, path=path))
        assert chunk.has_short_header
        assert len(embedding_text(chunk, source)) < 100 * target


def test_complete_header_has_a_character_limit() -> None:
    """A long word is one token, so these headers have few tokens. 32 of them allow 3,200."""
    source = f"def {'b' * 1000}(): pass\n".encode()
    path = "a" * 3197 + ".py"

    (chunk,) = chunks(source, dataclasses.replace(FILE, path=path), 64)

    assert len(chunk.header.text) <= 3200
    assert chunk.header == Header("….py", "b" * 1000)
    assert chunk.file.path == path


@pytest.mark.parametrize("symbol", ["", "b" * 1000])
def test_header_at_its_character_limit(symbol: str) -> None:
    source = f"def {symbol}(): pass\n".encode() if symbol else b"x\n"
    longest = 3200 - len(Header("", symbol).text)

    (chunk,) = check(source, 64, dataclasses.replace(FILE, path="a" * longest))
    assert len(chunk.header.text) == 3200
    assert not chunk.has_short_header

    (chunk,) = check(source, 64, dataclasses.replace(FILE, path="a" * (longest + 1)))
    assert chunk.header == Header("…", symbol)


def test_shortened_header_is_as_long_as_possible() -> None:
    """Compare with trying every word of the path and the symbol."""
    randomness = random.Random(31)  # noqa: S311 - repeatable, not for security
    pieces = ["a" * 90, "b" * 300, "/", ".", " " * 50, "\u0301" * 200, "größe", "한" * 40]
    for _ in range(150):
        path, symbol = ("".join(randomness.choices(pieces, k=k)) for k in (20, 12))
        header, tokens = HeaderBuilder(path, 32, TOKENIZER).build(symbol)

        def fits(header: Header) -> bool:
            count = TOKENIZER.count_each([header.text])[0]
            return count <= 32 and len(header.text) <= 3200

        def ends(text: str) -> list[str]:
            starts = [word.start for word in TOKENIZER.words(text)]
            return [text, *("…" + text[start:] for start in starts if start > 0), "…"]

        assert fits(header)
        assert tokens == TOKENIZER.count_each([header.text])[0]
        symbols = [end for end in ends(symbol) if fits(Header("…", end))]
        assert header.symbol == max(symbols, key=len)
        paths = [end for end in ends(path) if fits(Header(end, header.symbol))]
        assert header.path == max(paths, key=len)


# Everything together


@pytest.mark.parametrize("target", [64, 384])
@pytest.mark.parametrize("module", [ast, enum, inspect, typing])
def test_real_modules(module: ModuleType, target: int) -> None:
    source = Path(str(module.__file__)).read_bytes()
    result = check(source, target)
    assert sum(chunk.part > 1 for chunk in result) > 5
    check(source, target, is_text=True)


def test_random_sources() -> None:
    pieces = [
        b"def f():\n    ", b"class A:\n    ", b"\n", b"\n    ", b"\r\n", b"\r", b" ", b"\t",
        b"x = 1\n", b"    y = 2\n", b"# c\n", b"[", b")", b"word ", b"longword" * 11,
        "größe".encode(), "한국".encode(), "e\u0301".encode(), "👩‍💻".encode(), b"\xff",
        b"\xe4\xbd", b"z" * 101, b"\0", b"\f", b"[SEP]", b"[CLS] ", b"##a", b"'''",
        b"if x:\n        ", b"else:\n", b"\\\n",
        b"    def g(self): pass\n", "\u2028".encode(), b"qzxj" * 20, b"\xef\xbb\xbf",
    ]  # fmt: skip
    choice = random.Random(31)  # noqa: S311 - reproducible test data
    found: Counter[SplitPlace | None] = Counter()
    for number in range(700):
        weights = [choice.random() ** 4 for _ in pieces]
        source = b"".join(choice.choices(pieces, weights, k=choice.randrange(1, 300)))
        result = check(source, choice.choice((64, 65, 100, 384)), is_text=number % 4 == 0)
        found.update(places(result))
    assert min(found[place] for place in SplitPlace) > 100


@pytest.mark.parametrize(
    "source",
    [
        pytest.param(b"a\n" * 150_000, id="short lines"),
        pytest.param(b"a=1;" * 75_000, id="statements in one line"),
        pytest.param(b"x" * 300_000, id="one word"),
        pytest.param(b"(" * 300_000, id="brackets"),
        pytest.param(b"\xff" * 100_000, id="invalid bytes"),
        pytest.param(b"#" + b" " * 300_000 + b"a", id="spaces"),
        pytest.param("\u0301".encode() * 150_000, id="only marks"),
    ],
)
def test_hostile_files(source: bytes) -> None:
    result = check(source, 64)
    assert all(before.token_count > 32 for before, _ in pairwise(result))


def test_failed_file_is_split_too() -> None:
    source = b"word " * 2000
    result = check(source, 64, report=ParseReport.failed(DiagnosticCode.PARSER_CRASHED))
    assert {chunk.kind for chunk in result} == {ChunkKind.TEXT}
