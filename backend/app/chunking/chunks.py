"""What a chunk is: its place in the source, its identity and its hashes.

ADR 0014 defines every value here. If a rule changes, increase ``CHUNKER_VERSION``, because stored
chunks are outdated then.
"""

import hashlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum

from app.ingestion.repository_url import RepositoryURL
from app.parsers.report import SourceRange

CHUNKER_VERSION = 1

# Between the spans of a chunk in its embedding text. The source and its ranges do not contain it.
SPAN_SEPARATOR = "\n"


class ChunkKind(StrEnum):
    FUNCTION = "function"
    METHOD = "method"
    CLASS = "class"  # Without the bodies of its methods and of the classes inside it.
    MODULE = "module"  # Everything outside functions and classes.


@dataclass(frozen=True, slots=True)
class FileVersion:
    """One file of one commit. The path is the one from Git, which is valid UTF-8."""

    repository: RepositoryURL
    path: str
    commit_sha: str


@dataclass(frozen=True, slots=True)
class Chunk:
    """A part of a file that is embedded and found as one unit.

    ``spans`` are its places in the original source, in order and without overlaps. Most chunks have
    one. The chunk has no text itself, because the text of many chunks can need much memory. Use
    ``embedding_text`` for one chunk at a time.

    ``definitions`` are positions in ``ParseReport.definitions``. The first one is the definition
    that the chunk is about, and the others are nested inside it. A module chunk has none.
    """

    file: FileVersion
    kind: ChunkKind
    qualified_name: str  # Empty for a module chunk.
    occurrence: int
    part: int  # Always 1, until oversized chunks are split.
    identity: str
    content_hash: str
    embedding_input_hash: str
    spans: tuple[SourceRange, ...]
    definitions: tuple[int, ...]


class FileHasher:
    """Calculates the hashes of the chunks of one file.

    A path can be very long and a file can have thousands of chunks, so what they have in common is
    processed only once.
    """

    def __init__(self, file: FileVersion) -> None:
        self._identity = hashlib.sha256()
        _add_parts(self._identity, (file.repository.url.encode(), file.path.encode()))
        self._embedding_input = hashlib.sha256(_file_header(file).encode())

    def identity(self, kind: ChunkKind, qualified_name: str, occurrence: int, part: int) -> str:
        """Return the value that follows a chunk across commits. The commit is not part of it."""
        digest = self._identity.copy()
        values = (kind, qualified_name, str(occurrence), str(part))
        _add_parts(digest, (value.encode() for value in values))
        return digest.hexdigest()

    def embedding_input(
        self, qualified_name: str, source: bytes, spans: Iterable[SourceRange]
    ) -> str:
        """Return the hash of ``embedding_text`` in UTF-8, without creating the whole text."""
        digest = self._embedding_input.copy()
        digest.update(_symbol_header(qualified_name).encode())
        for text in _source_texts(source, spans):
            digest.update(text.encode())
        return digest.hexdigest()


def content_hash(source: bytes, spans: Iterable[SourceRange]) -> str:
    """Return the hash of the exact source bytes of all spans."""
    digest = hashlib.sha256()
    view = memoryview(source)
    _add_parts(digest, (view[span.start_byte : span.end_byte] for span in spans))
    return digest.hexdigest()


def _add_parts(digest: "hashlib._Hash", parts: Iterable[bytes | memoryview]) -> None:
    """Add each part after its length in 8 bytes, the highest first.

    Without the length, "ab" and "c" would give the same hash as "a" and "bc".
    """
    for part in parts:
        digest.update(len(part).to_bytes(8))
        digest.update(part)


def embedding_text(chunk: Chunk, source: bytes) -> str:
    """Return the complete text for the embedding model. It can be longer than its limit."""
    header = _file_header(chunk.file) + _symbol_header(chunk.qualified_name)
    return header + "".join(_source_texts(source, chunk.spans))


def _file_header(file: FileVersion) -> str:
    return f"File: {file.path}\n"


def _symbol_header(qualified_name: str) -> str:
    return f"Symbol: {qualified_name}\n\n" if qualified_name else "\n"


def _source_texts(source: bytes, spans: Iterable[SourceRange]) -> Iterator[str]:
    """Yield the text of each span and the separators between them.

    CRLF becomes LF, so a different line ending alone needs no new embedding. Bytes that are not
    UTF-8 become text such as ``\\xff``, because comments and strings can contain them.
    """
    for index, span in enumerate(spans):
        if index > 0:
            yield SPAN_SEPARATOR
        content = source[span.start_byte : span.end_byte].replace(b"\r\n", b"\n")
        yield content.decode(errors="backslashreplace")
