"""Creates the chunks of a file from its original source and its parse report.

It needs no syntax tree, so it runs in the application and not in the parser process. Everything
takes time in proportion to the file and its symbols, because hostile files can have many of both.
"""

import hashlib
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from typing import NamedTuple

from app.chunking.chunks import (
    Chunk,
    ChunkKind,
    FileHasher,
    FileVersion,
    content_hash,
    input_text,
)
from app.chunking.header import Header, HeaderBuilder
from app.chunking.limits import DEFAULT_TARGET_TOKENS, MAX_TOKENS, MIN_TARGET_TOKENS
from app.chunking.splitter import Cut, Span, SplitPlace, find_cuts
from app.chunking.tokenizer import MAX_WORD_CHARACTERS, SPECIAL_TOKENS, EmbeddingTokenizer
from app.parsers.report import Definition, DefinitionKind, ParseOutcome, ParseReport
from app.parsers.source_lines import SourceLines

BYTE_ORDER_MARK = b"\xef\xbb\xbf"
INDENTATION = b" \t\f"
WHITESPACE = INDENTATION + b"\r\n"


class TokenLimitError(Exception):
    """An embedding input is larger than the target. This is a defect of the splitting."""


class _Unit(NamedTuple):
    """Code that is one chunk if it is not too large."""

    kind: ChunkKind
    qualified_name: str
    occurrence: int
    members: tuple[int, ...]  # See ``Chunk.definitions``.
    spans: list[Span]


class _Part(NamedTuple):
    place: SplitPlace | None
    spans: list[Span]


class _Input(NamedTuple):
    """The finished embedding input of a part, without its text."""

    header: Header
    token_count: int
    sha256: str


class Chunker:
    """Creates the chunks of files. Loading the tokenizer takes time, so use it for many files."""

    def __init__(
        self, tokenizer: EmbeddingTokenizer, target_tokens: int = DEFAULT_TARGET_TOKENS
    ) -> None:
        if not MIN_TARGET_TOKENS <= target_tokens <= MAX_TOKENS:
            raise ValueError(f"The target must be from {MIN_TARGET_TOKENS} to {MAX_TOKENS} tokens.")
        self._tokenizer = tokenizer
        self._target_tokens = target_tokens

    def chunk_file(
        self, file: FileVersion, source: bytes, report: ParseReport | None
    ) -> tuple[Chunk, ...]:
        """Return the chunks of a file: the module chunk, then the others in source order.

        Together they contain every byte except white space between them and a byte order mark. No
        embedding input has more tokens than the target.

        Use no report for a file that no parser supports. Such a file and one that could not be
        parsed get chunks of the kind ``TEXT``.
        """
        if report is None or report.outcome is ParseOutcome.FAILED:
            definitions: Sequence[Definition] = ()
            statement_starts: frozenset[int] = frozenset()
            units = _text_units(source)
        else:
            definitions = report.definitions
            statement_starts = frozenset(report.statement_starts or ())
            units = _units(source, definitions)

        # Half of the target, so that there is always room for code.
        headers = HeaderBuilder(file.path, self._target_tokens // 2, self._tokenizer)
        split_units = [
            (unit, self._split(unit, source, statement_starts, headers)) for unit in units
        ]
        lines = SourceLines(
            source, (span for _, parts in split_units for part, _ in parts for span in part.spans)
        )
        hasher = FileHasher(file)
        chunks: list[Chunk] = []
        for unit, parts in split_units:
            members = _members_of_parts(unit, [part for part, _ in parts], definitions)
            for number, ((part, finished), part_members) in enumerate(
                zip(parts, members, strict=True), start=1
            ):
                chunks.append(
                    Chunk(
                        file=file,
                        kind=unit.kind,
                        qualified_name=unit.qualified_name,
                        occurrence=unit.occurrence,
                        part=number,
                        split_place=part.place,
                        header=finished.header,
                        token_count=finished.token_count,
                        identity=hasher.identity(
                            unit.kind, unit.qualified_name, unit.occurrence, number
                        ),
                        content_hash=content_hash(source, part.spans),
                        embedding_input_hash=finished.sha256,
                        spans=tuple(lines.range(span) for span in part.spans),
                        definitions=part_members,
                    )
                )
        return tuple(chunks)

    def _split(
        self,
        unit: _Unit,
        source: bytes,
        statement_starts: frozenset[int],
        headers: HeaderBuilder,
    ) -> list[tuple[_Part, _Input]]:
        header, header_tokens = headers.build(unit.qualified_name)
        complete = _Part(None, unit.spans)
        # Nearly all code fits. Only much white space could make a longer text fit too.
        size = sum(end - start for start, end in unit.spans)
        if size <= self._target_tokens * MAX_WORD_CHARACTERS:
            finished = self._finish(header, source, complete)
            if finished.token_count <= self._target_tokens:
                return [(complete, finished)]

        max_tokens = self._target_tokens - SPECIAL_TOKENS - header_tokens
        cuts = find_cuts(source, unit.spans, statement_starts, max_tokens, self._tokenizer)
        result: list[tuple[_Part, _Input]] = []
        for part in _parts(unit.spans, cuts):
            finished = self._finish(header, source, part)
            if finished.token_count > self._target_tokens:
                raise TokenLimitError(f"An embedding input has {finished.token_count} tokens.")
            result.append((part, finished))
        return result

    def _finish(self, header: Header, source: bytes, part: _Part) -> _Input:
        """Count the complete text that the model gets. Splitting only adds the tokens of pieces."""
        text = input_text(header, source, part.spans)
        digest = hashlib.sha256(text.encode()).hexdigest()
        return _Input(header, self._tokenizer.count_input(text), digest)


def _content_start(source: bytes) -> int:
    return len(BYTE_ORDER_MARK) if source.startswith(BYTE_ORDER_MARK) else 0


def _text_units(source: bytes) -> list[_Unit]:
    spans = _spans_between(source, _content_start(source), len(source), [])
    return [_Unit(ChunkKind.TEXT, "", 1, (), spans)] if spans else []


def _units(source: bytes, definitions: Sequence[Definition]) -> list[_Unit]:
    children: dict[int | None, list[Definition]] = {}
    for definition in definitions:
        children.setdefault(definition.parent, []).append(definition)

    start = _content_start(source)
    holes = [(item.range.start_byte, item.range.end_byte) for item in children.get(None, [])]
    module = _spans_between(source, start, len(source), holes)
    units = [_Unit(ChunkKind.MODULE, "", 1, (), module)] if module else []
    for index, members in _definition_groups(definitions).items():
        item = definitions[index]
        inside = children.get(index, []) if item.kind is DefinitionKind.CLASS else []
        first = _line_start(source, item.range.start_byte, start)
        bodies = [(child.signature.end_byte, child.range.end_byte) for child in inside]
        spans = _spans_between(source, first, item.range.end_byte, bodies)
        units.append(
            _Unit(_kind(item.kind), item.qualified_name, item.occurrence, tuple(members), spans)
        )
    return units


def _parts(spans: Sequence[Span], cuts: Sequence[Cut]) -> list[_Part]:
    """Split the spans at the cuts. No byte is lost or used twice."""
    parts: list[_Part] = []
    place: SplitPlace | None = None
    current: list[Span] = []
    remaining = iter(cuts)
    cut = next(remaining, None)
    for start, end in spans:
        while cut is not None and cut.position < end:
            if start < cut.position:
                current.append((start, cut.position))
            parts.append(_Part(place, current))
            start, place, current = cut.position, cut.place, []
            cut = next(remaining, None)
        current.append((start, end))
    parts.append(_Part(place, current))
    return parts


def _members_of_parts(
    unit: _Unit, parts: Sequence[_Part], definitions: Sequence[Definition]
) -> list[tuple[int, ...]]:
    """Return the definitions of each part: the one of the unit, and nested ones with code in it."""
    if len(parts) == 1:
        return [unit.members]
    members: list[list[int]] = [list(unit.members[:1]) for _ in parts]
    starts = [part.spans[0][0] for part in parts]
    ends = [part.spans[-1][1] for part in parts]
    for index in unit.members[1:]:
        code = definitions[index].range
        first = bisect_right(ends, code.start_byte)
        for found in members[first : bisect_left(starts, code.end_byte)]:
            found.append(index)
    return [tuple(found) for found in members]


def _kind(kind: DefinitionKind) -> ChunkKind:
    """Kinds of methods are not told apart, so adding "@staticmethod" keeps the identity."""
    if kind is DefinitionKind.CLASS:
        return ChunkKind.CLASS
    return ChunkKind.FUNCTION if kind is DefinitionKind.FUNCTION else ChunkKind.METHOD


def _definition_groups(definitions: Sequence[Definition]) -> dict[int, list[int]]:
    """Return the definitions that get a chunk, each with itself and everything in its chunk.

    Functions and classes inside a function stay in the chunk of the outermost function.
    """
    groups: dict[int, list[int]] = {}
    chunk_of: list[int] = []
    for index, item in enumerate(definitions):
        owner = index
        # A parent comes before its children, so its chunk is known already.
        if item.parent is not None:
            parent = chunk_of[item.parent]
            if definitions[parent].kind is not DefinitionKind.CLASS:
                owner = parent
        chunk_of.append(owner)
        groups.setdefault(owner, []).append(index)
    return groups


def _spans_between(source: bytes, start: int, end: int, holes: Sequence[Span]) -> list[Span]:
    """Return what remains of a range without its holes and without white space around them."""
    return [
        span
        for piece in _pieces(start, end, holes)
        if (span := _without_blank_edges(source, *piece)) is not None
    ]


def _pieces(start: int, end: int, holes: Sequence[Span]) -> Iterator[Span]:
    position = start
    for hole_start, hole_end in holes:
        yield position, hole_start
        position = hole_end
    yield position, end


def _without_blank_edges(source: bytes, start: int, end: int) -> Span | None:
    """Remove blank lines at the start and white space at the end, but keep the indentation."""
    piece = source[start:end]
    first = start + len(piece) - len(piece.lstrip(WHITESPACE))
    if first == end:
        return None
    return _line_start(source, first, start), start + len(piece.rstrip(WHITESPACE))


def _line_start(source: bytes, position: int, limit: int) -> int:
    """Return the start of the line, if only its indentation is before the position.

    The result is not below the limit.
    """
    start = position
    while start > limit and source[start - 1] in INDENTATION:
        start -= 1
    before = source[max(0, start - 3) : start]
    is_line_start = (
        before.endswith(b"\n") or start == 0 or (start == 3 and before == BYTE_ORDER_MARK)
    )
    return start if is_line_start else position
