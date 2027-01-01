"""What a chunk is: its place in the source, its identity and its hashes.

ADR 0014 and ADR 0015 define every value here. If a rule changes, increase ``CHUNKER_VERSION``,
because stored chunks are outdated then.
"""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum

from app.chunking.header import Header
from app.chunking.source_text import source_text
from app.chunking.splitter import Span, SplitPlace
from app.ingestion.repository_url import RepositoryURL
from app.parsers.report import SourceRange

CHUNKER_VERSION = 2

# Between the spans of a chunk in its embedding text. The source and its ranges do not contain it.
SPAN_SEPARATOR = "\n"


class ChunkKind(StrEnum):
    FUNCTION = "function"
    METHOD = "method"
    CLASS = "class"  # Without the bodies of its methods and of the classes inside it.
    MODULE = "module"  # Everything outside functions and classes.
    TEXT = "text"  # A file without known symbols: another language, or parsing failed.


@dataclass(frozen=True, slots=True)
class FileVersion:
    """One file of one commit. The path is the one from Git, which is valid UTF-8."""

    repository: RepositoryURL
    path: str
    commit_sha: str


@dataclass(frozen=True, slots=True)
class Chunk:
    """A part of a file that is embedded and found as one unit.

    ``spans`` are its places in the original source, in order and without overlaps. The chunk has no
    text itself, because the text of many chunks can need much memory. Use ``embedding_text`` for
    one chunk at a time.

    Code that is too large for one embedding has several chunks. They differ in ``part``, and
    together they contain exactly its bytes.

    ``definitions`` are positions in ``ParseReport.definitions``. The first one is the definition
    that the chunk is about, and every part has it. The others are nested inside it and have some of
    their code in this part. Chunks of the kinds module and text have none.
    """

    file: FileVersion
    kind: ChunkKind
    qualified_name: str  # Empty for a module or text chunk.
    occurrence: int
    part: int
    split_place: SplitPlace | None  # Where this part starts, or None for the first one.
    header: Header  # Shorter than the path and the name of this chunk if they are too long.
    token_count: int  # Of the complete embedding input, with special tokens.
    identity: str
    content_hash: str
    embedding_input_hash: str
    spans: tuple[SourceRange, ...]
    definitions: tuple[int, ...]

    @property
    def has_short_header(self) -> bool:
        return self.header != Header(self.file.path, self.qualified_name)


class FileHasher:
    """Calculates the identities of the chunks of one file.

    A path can be very long and a file can have thousands of chunks, so what they have in common is
    processed only once.
    """

    def __init__(self, file: FileVersion) -> None:
        self._identity = hashlib.sha256()
        _add_parts(self._identity, (file.repository.url.encode(), file.path.encode()))

    def identity(self, kind: ChunkKind, qualified_name: str, occurrence: int, part: int) -> str:
        """Return the value that follows a chunk across commits. The commit is not part of it."""
        digest = self._identity.copy()
        values = (kind, qualified_name, str(occurrence), str(part))
        _add_parts(digest, (value.encode() for value in values))
        return digest.hexdigest()


def content_hash(source: bytes, spans: Iterable[Span]) -> str:
    """Return the hash of the exact source bytes of all spans."""
    digest = hashlib.sha256()
    view = memoryview(source)
    _add_parts(digest, (view[start:end] for start, end in spans))
    return digest.hexdigest()


def _add_parts(digest: "hashlib._Hash", parts: Iterable[bytes | memoryview]) -> None:
    """Add each part after its length in 8 bytes, the highest first.

    Without the length, "ab" and "c" would give the same hash as "a" and "bc".
    """
    for part in parts:
        digest.update(len(part).to_bytes(8))
        digest.update(part)


def embedding_text(chunk: Chunk, source: bytes) -> str:
    """Return the complete text for the embedding model. The tokenizer adds the special tokens."""
    return input_text(
        chunk.header, source, ((span.start_byte, span.end_byte) for span in chunk.spans)
    )


def input_text(header: Header, source: bytes, spans: Iterable[Span]) -> str:
    texts = (source_text(source[start:end]) for start, end in spans)
    return header.text + SPAN_SEPARATOR.join(texts)
