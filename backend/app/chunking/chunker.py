"""Creates the chunks of a file from its original source and its parse report.

It needs no syntax tree, so it runs in the application and not in the parser process. Everything
takes time in proportion to the file and its symbols, because hostile files can have many of both.
"""

from collections.abc import Iterator, Sequence

from app.chunking.chunks import (
    Chunk,
    ChunkKind,
    FileHasher,
    FileVersion,
    content_hash,
)
from app.parsers.report import Definition, DefinitionKind, ParseOutcome, ParseReport, SourceRange
from app.parsers.source_lines import SourceLines

type Span = tuple[int, int]

BYTE_ORDER_MARK = b"\xef\xbb\xbf"
INDENTATION = b" \t\f"
WHITESPACE = INDENTATION + b"\r\n"


def chunk_file(file: FileVersion, source: bytes, report: ParseReport) -> tuple[Chunk, ...]:
    """Return the chunks of a file: the module chunk, then the others in source order.

    Together they contain every byte except white space between them and a byte order mark. Each
    definition belongs to exactly one chunk. Chunks can be larger than the embedding model allows.

    Raises:
        ValueError: The file could not be parsed, so its symbols are not known.
    """
    if report.outcome is ParseOutcome.FAILED:
        raise ValueError("A file that could not be parsed has no symbols to follow.")
    definitions = report.definitions
    children: dict[int | None, list[Definition]] = {}
    for definition in definitions:
        children.setdefault(definition.parent, []).append(definition)

    start = len(BYTE_ORDER_MARK) if source.startswith(BYTE_ORDER_MARK) else 0
    holes = [(item.range.start_byte, item.range.end_byte) for item in children.get(None, [])]
    module = _spans_between(source, start, len(source), holes)
    places: list[tuple[int | None, tuple[int, ...], list[Span]]] = []
    if module:
        places.append((None, (), module))
    for index, members in _definition_groups(definitions).items():
        item = definitions[index]
        inside = children.get(index, []) if item.kind is DefinitionKind.CLASS else []
        first = _line_start(source, item.range.start_byte, start)
        bodies = [(child.signature.end_byte, child.range.end_byte) for child in inside]
        spans = _spans_between(source, first, item.range.end_byte, bodies)
        places.append((index, tuple(members), spans))

    lines = SourceLines(source, (span for _, _, spans in places for span in spans))
    hasher = FileHasher(file)
    return tuple(
        _chunk(
            file,
            source,
            None if index is None else definitions[index],
            members,
            tuple(lines.range(span) for span in spans),
            hasher,
        )
        for index, members, spans in places
    )


def _chunk(
    file: FileVersion,
    source: bytes,
    definition: Definition | None,
    members: tuple[int, ...],
    spans: tuple[SourceRange, ...],
    hasher: FileHasher,
) -> Chunk:
    kind = ChunkKind.MODULE if definition is None else _kind(definition.kind)
    qualified_name = "" if definition is None else definition.qualified_name
    occurrence = 1 if definition is None else definition.occurrence
    return Chunk(
        file=file,
        kind=kind,
        qualified_name=qualified_name,
        occurrence=occurrence,
        part=1,
        identity=hasher.identity(kind, qualified_name, occurrence, part=1),
        content_hash=content_hash(source, spans),
        embedding_input_hash=hasher.embedding_input(qualified_name, source, spans),
        spans=spans,
        definitions=members,
    )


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
