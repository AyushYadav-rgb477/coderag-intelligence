"""Decides where to split source that has too many tokens for one embedding input.

It splits before a statement if possible, then before a line, and inside a line only if the line
alone is too long. White space never counts as a token, so the tokens of lines can be added.
"""

from collections.abc import Iterator, Sequence
from enum import StrEnum
from itertools import batched, pairwise
from typing import NamedTuple

from app.chunking.source_text import NO_CUT, byte_positions, source_text
from app.chunking.tokenizer import EmbeddingTokenizer

type Span = tuple[int, int]

LINES_PER_BATCH = 1000  # Only how many lines are tokenized at once. It does not change the result.


class SplitPlace(StrEnum):
    """Where a part starts that is not the first one of its symbol."""

    STATEMENT = "statement"
    LINE = "line"
    INSIDE_LINE = "inside_line"


class Cut(NamedTuple):
    position: int  # The first byte of the next part.
    place: SplitPlace


class _Line(NamedTuple):
    start: int
    end: int
    starts_statement: bool


def find_cuts(
    source: bytes,
    spans: Sequence[Span],
    statement_lines: frozenset[int],
    max_tokens: int,
    tokenizer: EmbeddingTokenizer,
) -> list[Cut]:
    """Return where to split the spans, so that each part has at most this many tokens.

    Each part gets as much as possible, up to the last statement that fits.
    """
    cuts: list[Cut] = []
    tokens = 0  # In the current part.
    statement: tuple[int, int] | None = None  # The last one in this part, and the tokens before it.
    for line, line_tokens in _counted_lines(source, spans, statement_lines, tokenizer):
        if tokens == 0:
            pass  # A part never starts with a cut, and lines without tokens always fit.
        elif tokens + line_tokens <= max_tokens:
            if line.starts_statement:
                statement = line.start, tokens
        elif line.starts_statement:
            cuts.append(Cut(line.start, SplitPlace.STATEMENT))
            tokens, statement = 0, None
        else:
            if statement is not None:
                cuts.append(Cut(statement[0], SplitPlace.STATEMENT))
                tokens -= statement[1]
                statement = None
            if tokens + line_tokens > max_tokens:
                cuts.append(Cut(line.start, SplitPlace.LINE))
                tokens = 0
        if line_tokens > max_tokens:
            inside, tokens = _split_line(source[line.start : line.end], max_tokens, tokenizer)
            cuts.extend(Cut(line.start + cut, SplitPlace.INSIDE_LINE) for cut in inside)
        else:
            tokens += line_tokens
    return cuts


def _counted_lines(
    source: bytes,
    spans: Sequence[Span],
    statement_lines: frozenset[int],
    tokenizer: EmbeddingTokenizer,
) -> Iterator[tuple[_Line, int]]:
    for lines in batched(_lines(source, spans, statement_lines), LINES_PER_BATCH):
        texts = [source_text(source[line.start : line.end]) for line in lines]
        yield from zip(lines, tokenizer.count_each(texts), strict=True)


def _lines(
    source: bytes, spans: Sequence[Span], statement_lines: frozenset[int]
) -> Iterator[_Line]:
    for start, end in spans:
        position = start
        while position < end:
            following = source.find(b"\n", position, end) + 1 or end
            # Something was left out before a span, so its start is always a good place.
            starts_statement = position == start or position in statement_lines
            yield _Line(position, following, starts_statement)
            position = following


def _split_line(
    line: bytes, max_tokens: int, tokenizer: EmbeddingTokenizer
) -> tuple[list[int], int]:
    """Return where to split one line, and the tokens after the last cut.

    Words stay complete unless one alone has too many tokens.
    """
    line = line.removesuffix(b"\n").removesuffix(b"\r")
    text = source_text(line)
    positions = byte_positions(line)
    starts: list[int] = []
    counts: list[int] = []
    for start, count in tokenizer.words(text):
        if positions[start] == NO_CUT:
            counts[-1] += count  # It starts inside an invalid byte of the previous word.
        else:
            starts.append(start)
            counts.append(count)

    cuts: list[int] = []
    tokens = 0
    for start, end, count in zip(starts, [*starts[1:], len(text)], counts, strict=True):
        if tokens > 0 and tokens + count > max_tokens:
            cuts.append(positions[start])
            tokens = 0
        while count > max_tokens:
            start += _characters_that_fit(
                text[start:end], positions[start:end], max_tokens, tokenizer
            )
            cuts.append(positions[start])
            # The rest is another word now, so it can have other tokens.
            count = len(tokenizer.token_starts(text[start:end]))
        tokens += count
    return cuts, tokens


def _characters_that_fit(
    word: str, positions: Sequence[int], max_tokens: int, tokenizer: EmbeddingTokenizer
) -> int:
    """Return where to split one word. One character or invalid byte has at most a few tokens."""
    starts = tokenizer.token_starts(word)[: max_tokens + 1]
    return max(
        after for before, after in pairwise(starts) if before < after and positions[after] != NO_CUT
    )
