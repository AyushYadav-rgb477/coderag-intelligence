"""Parsing and chunking of the files of a commit, one at a time."""

from collections.abc import Generator, Iterable
from dataclasses import dataclass

from app.chunking.chunker import Chunker
from app.chunking.chunks import Chunk, FileVersion
from app.ingestion.deadline import Deadline
from app.ingestion.repository_files import IncludedFile, SkippedFile
from app.ingestion.repository_url import RepositoryURL
from app.parsers.report import ParseReport, ParserLanguage, SourceParser


@dataclass(frozen=True, slots=True)
class ProcessedFile:
    """An included file with its symbols and chunks.

    There is no report if no parser supports the language. If parsing failed, the report says why,
    and the chunks are plain text.
    """

    file: IncludedFile
    report: ParseReport | None
    chunks: tuple[Chunk, ...]


def process_files(
    files: Iterable[IncludedFile | SkippedFile],
    parser: SourceParser,
    chunker: Chunker,
    repository: RepositoryURL,
    commit_sha: str,
    deadline: Deadline,
) -> Generator[ProcessedFile | SkippedFile]:
    """Parse and chunk every included file. The parser and the chunker get the bytes from Git.

    A problem with one file never stops the others.

    Raises:
        IndexingTimeoutError: No time is left.
        ParserProcessError: The parser process cannot be used at all.
    """
    for file in files:
        if isinstance(file, SkippedFile):
            yield file
            continue
        deadline.check()
        report = (
            parser.parse(file.content, ParserLanguage(file.language))
            if file.language in ParserLanguage
            else None
        )
        deadline.check()
        version = FileVersion(repository, file.path, commit_sha)
        yield ProcessedFile(file, report, chunker.chunk_file(version, file.content, report))
