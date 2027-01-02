"""Ingestion of one repository: fetch it, and store its files, symbols and chunks."""

import logging
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass

from sqlalchemy import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from app.chunking.chunker import Chunker
from app.chunking.tokenizer import EmbeddingTokenizer
from app.config import Settings
from app.database.ingestion import (
    FileSummary,
    RepositoryBusyError,
    current_transaction_id,
    repository_lock,
    store_files,
    was_committed,
)
from app.ingestion.deadline import Deadline
from app.ingestion.file_processing import process_files
from app.ingestion.repository_fetch import BYTES_PER_MB, fetch_repository
from app.ingestion.repository_files import read_files
from app.ingestion.repository_reference import RepositoryReference, parse_reference
from app.ingestion.repository_storage import RepositoryStorage, RepositoryStorageError
from app.ingestion.repository_url import RepositoryURL, parse_repository_url
from app.parsers.parser_process import ParserProcess

logger = logging.getLogger(__name__)


class IngestionOutcomeUnknownError(Exception):
    """The connection was lost during the commit, and the result could not be checked.

    Nothing was deleted. The next ingestion of the repository settles it.
    """


@dataclass(frozen=True, slots=True)
class IngestionResult:
    """What was stored for one commit."""

    url: str
    commit_sha: str
    files: FileSummary
    seconds: float


def ingest_repository(
    url: str, reference: str | None, settings: Settings, engine: Engine
) -> IngestionResult:
    """Fetch one commit and make it the index of the repository, completely or not at all.

    The symbols and chunks of the commit that was indexed before are deleted, also if it is the same
    one. After an error, the old index stays. A branch means its latest commit.

    A file that cannot be parsed is stored as plain text chunks, and the result counts it.

    Raises:
        InvalidRepositoryURLError, InvalidReferenceError: The input is not valid.
        RepositoryBusyError: Another process is ingesting the repository.
        RepositoryFetchError, RepositoryReadError: Fetching or reading failed.
        IndexingTimeoutError: Indexing took too long.
        ParserProcessError: The parser process cannot be used.
        RepositoryStorageError: A folder could not be changed.
        IngestionOutcomeUnknownError: It is not known whether the metadata was stored.
        SQLAlchemyError: The database failed, and nothing was stored.
    """
    started = time.monotonic()
    repository = parse_repository_url(url)
    parsed_reference = parse_reference(reference)
    storage = RepositoryStorage(repository, settings.data_dir)
    chunker = Chunker(EmbeddingTokenizer(), settings.chunk_target_tokens)

    # The database lock ends with its session, but this process may still be changing folders then.
    # The file lock covers that. Always take the file lock first.
    with storage.lock(), repository_lock(engine, repository.url) as connection:
        storage.recover(lambda transaction_id: was_committed(connection, transaction_id))
        commit_sha, summary = _ingest(
            repository, parsed_reference, settings, engine, connection, storage, chunker
        )
    return IngestionResult(repository.url, commit_sha, summary, time.monotonic() - started)


def _ingest(
    repository: RepositoryURL,
    reference: RepositoryReference,
    settings: Settings,
    engine: Engine,
    connection: Connection,
    storage: RepositoryStorage,
    chunker: Chunker,
) -> tuple[str, FileSummary]:
    with storage.staging() as staging:
        fetched = fetch_repository(repository, reference, settings, staging / "repository.git")
        deadline = Deadline(settings.index_timeout_seconds)
        # Everything from here to the commit is one transaction. An error before the commit undoes
        # it, because the lock ends with a rollback or a closed connection.
        # Closing stops Git after an error. On Windows its folder cannot be deleted while it runs.
        # The parser process ends here too, which gives its memory back before the commit.
        with (
            closing(read_files(fetched, settings, deadline)) as files,
            ParserProcess(settings.parse_timeout_seconds, settings.parser_memory_mb) as parser,
        ):
            summary = store_files(
                connection,
                repository.url,
                fetched.commit_sha,
                process_files(files, parser, chunker, repository, fetched.commit_sha, deadline),
                # Reuse the limit for one path instead of adding another limit.
                max_batch_bytes=settings.max_file_mb * BYTES_PER_MB,
                target_tokens=settings.chunk_target_tokens,
                deadline=deadline,
            )
        deadline.check()
        # This also proves that the database connection still exists.
        transaction_id = current_transaction_id(connection)
        deadline.check()
        storage.replace(fetched.path, fetched.commit_sha, transaction_id)
        try:
            deadline.check()  # The folders can be changed back only inside this block.
            _commit(connection)
        except BaseException as error:
            stored = _check_commit(error, engine, connection, repository, storage, transaction_id)
            # An interruption by the user still stops the program.
            if not stored or not isinstance(error, SQLAlchemyError):
                raise
        else:
            _clean_up_stored(repository, storage.finish)
    return fetched.commit_sha, summary


def _commit(connection: Connection) -> None:
    connection.commit()


def _check_commit(
    error: BaseException,
    engine: Engine,
    connection: Connection,
    repository: RepositoryURL,
    storage: RepositoryStorage,
    transaction_id: str,
) -> bool:
    """Find out whether a commit that raised an error was stored, and settle the folders.

    The error alone does not tell. If the connection breaks, PostgreSQL may have stored everything
    before its answer was lost. PostgreSQL remembers the result, so ask for it on a new connection.
    The folders change only when the result is certain. The file lock is held all the time, so no
    other process can change them while the database lock is taken again.
    """
    connection.invalidate()  # Ends the old session, so that its lock and transaction end too.
    stored = None
    try:
        with repository_lock(engine, repository.url, wait=True) as checking:
            stored = was_committed(checking, transaction_id)
            if stored:
                _clean_up_stored(repository, storage.finish)
            elif stored is False:
                storage.undo()
    except (SQLAlchemyError, RepositoryBusyError):
        logger.warning("The result of a commit could not be checked.", exc_info=True)
    if stored is None:
        raise IngestionOutcomeUnknownError(
            "The database connection was lost while the metadata was being stored, so the result "
            "is not known. Nothing was deleted. Ingest the repository again when the database is "
            "available."
        ) from error
    return stored


def _clean_up_stored(repository: RepositoryURL, clean_up: Callable[[], None]) -> None:
    """Delete the old copy. A failure is not an error, because the metadata is stored."""
    try:
        clean_up()
    except RepositoryStorageError:
        logger.warning(
            "%s was stored, but its old copy could not be deleted. The next ingestion of the "
            "repository tries again.",
            repository.url,
        )
