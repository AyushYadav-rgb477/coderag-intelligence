"""Helpers for tests of chunks. Parsing runs in the test process."""

import hashlib
from collections.abc import Iterable, Sequence
from functools import cache

from app.chunking.chunker import Chunker
from app.chunking.chunks import Chunk, ChunkKind, FileVersion, embedding_text
from app.chunking.limits import MAX_TOKENS
from app.chunking.tokenizer import MAX_WORD_CHARACTERS, EmbeddingTokenizer
from app.ingestion.repository_url import RepositoryURL
from app.parsers.report import ParseReport, ParserLanguage, SourceRange
from app.parsers.report_reader import read_report
from app.parsers.syntax_tree import create_parser
from app.parsers.worker import answer

PARSERS = {ParserLanguage.PYTHON: create_parser(ParserLanguage.PYTHON)}
FILE = FileVersion(RepositoryURL("owner", "name"), "src/größe.py", "a" * 40)
BYTE_ORDER_MARK = b"\xef\xbb\xbf"
TOKENIZER = EmbeddingTokenizer()


class FreeTokens(EmbeddingTokenizer):
    """Finds no tokens, so nothing is split."""

    def count_input(self, text: str) -> int:
        return 0

    def count_each(self, texts: Sequence[str]) -> list[int]:
        return [0] * len(texts)


@cache
def chunker(target: int) -> Chunker:
    return Chunker(TOKENIZER, target)


WITHOUT_SPLITTING = Chunker(FreeTokens())


def parse(source: bytes) -> ParseReport:
    return read_report(answer(PARSERS, b"python\n" + source), source)


def chunks(source: bytes, file: FileVersion = FILE, target: int = MAX_TOKENS) -> tuple[Chunk, ...]:
    return chunker(target).chunk_file(file, source, parse(source))


def text_chunks(
    source: bytes, file: FileVersion = FILE, target: int = MAX_TOKENS
) -> tuple[Chunk, ...]:
    return chunker(target).chunk_file(file, source, None)


def contents(chunk: Chunk, source: bytes) -> list[bytes]:
    return [source[span.start_byte : span.end_byte] for span in chunk.spans]


def joined(spans: Iterable[SourceRange]) -> list[tuple[int, int]]:
    """Connect spans that touch each other, as they do where code was split."""
    result: list[tuple[int, int]] = []
    for span in spans:
        if result and result[-1][1] == span.start_byte:
            result[-1] = result[-1][0], span.end_byte
        else:
            result.append((span.start_byte, span.end_byte))
    return result


def check(
    source: bytes,
    target: int = MAX_TOKENS,
    file: FileVersion = FILE,
    report: ParseReport | None = None,
    *,
    is_text: bool = False,
) -> tuple[Chunk, ...]:
    """Check what must be true for the chunks of every file, and return them."""
    if report is None and not is_text:
        report = parse(source)
    result = chunker(target).chunk_file(file, source, report)
    definitions = () if report is None else report.definitions

    # Together, the parts of a symbol are exactly the code that one chunk would have.
    parts: dict[tuple[ChunkKind, str, int], list[Chunk]] = {}
    for chunk in result:
        parts.setdefault((chunk.kind, chunk.qualified_name, chunk.occurrence), []).append(chunk)
    complete = WITHOUT_SPLITTING.chunk_file(file, source, report)
    assert list(parts) == [(c.kind, c.qualified_name, c.occurrence) for c in complete]
    for whole, pieces in zip(complete, parts.values(), strict=True):
        assert [piece.part for piece in pieces] == list(range(1, len(pieces) + 1))
        assert [piece.split_place is None for piece in pieces] == [
            number == 0 for number in range(len(pieces))
        ]
        spans = joined(span for piece in pieces for span in piece.spans)
        assert spans == joined(whole.spans)
        assert len({piece.header for piece in pieces}) == 1
        for index in whole.definitions:
            code = definitions[index].range
            assert [index in piece.definitions for piece in pieces] == [
                index == whole.definitions[0]
                or any(
                    span.start_byte < code.end_byte and code.start_byte < span.end_byte
                    for span in piece.spans
                )
                for piece in pieces
            ]

    covered = bytearray(len(source))
    for chunk in result:
        previous = 0
        for span, content in zip(chunk.spans, contents(chunk, source), strict=True):
            assert previous <= span.start_byte < span.end_byte
            previous = span.end_byte
            assert content.strip(b" \t\f\r\n")
            assert span.start_line == source.count(b"\n", 0, span.start_byte) + 1
            assert span.end_line == source.count(b"\n", 0, span.end_byte - 1) + 1
            covered[span.start_byte : span.end_byte] = b"\1" * len(content)
        text = embedding_text(chunk, source)
        assert hashlib.sha256(text.encode()).hexdigest() == chunk.embedding_input_hash
        assert TOKENIZER.count_input(text) == chunk.token_count <= target
        assert chunk.file is file
        # Half of the target, with the labels and separators.
        assert TOKENIZER.count_each([chunk.header.text])[0] <= target // 2
        assert len(chunk.header.text) <= target // 2 * MAX_WORD_CHARACTERS
        if chunk.definitions:
            definition = definitions[chunk.definitions[0]]
            assert chunk.qualified_name == definition.qualified_name
            assert chunk.occurrence == definition.occurrence
            assert list(chunk.definitions) == sorted(set(chunk.definitions))
            for index in chunk.definitions[1:]:
                nested = definitions[index].qualified_name
                assert nested.startswith(chunk.qualified_name + ".<locals>.")

    start = len(BYTE_ORDER_MARK) if source.startswith(BYTE_ORDER_MARK) else 0
    missing = bytes(
        byte for byte, seen in zip(source[start:], covered[start:], strict=True) if not seen
    )
    assert missing.strip(b" \t\f\r\n") == b""
    assert {index for chunk in result for index in chunk.definitions} == set(
        range(len(definitions))
    )
    assert len({chunk.identity for chunk in result}) == len(result)
    return result
