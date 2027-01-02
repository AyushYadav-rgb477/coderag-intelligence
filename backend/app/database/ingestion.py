"""Storage of an indexed commit, and the lock that allows one ingestion for each repository."""

import hashlib
import logging
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from psycopg.errors import LockNotAvailable
from sqlalchemy import Connection, Engine, delete, exists, func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.exc import DataError, OperationalError, SQLAlchemyError

from app.chunking.chunks import CHUNKER_VERSION
from app.database.batches import BatchWriter
from app.database.index_rows import index_rows
from app.database.models import Commit, File, Repository, RepositoryIndex
from app.database.seen_files import SEEN_FILES
from app.ingestion.deadline import Deadline
from app.ingestion.file_filter import SkipReason
from app.ingestion.file_processing import ProcessedFile
from app.ingestion.repository_files import IncludedFile, SkippedFile
from app.parsers.report import DiagnosticCode, ParseOutcome

logger = logging.getLogger(__name__)

DATABASE_ID = """
(SELECT system_identifier FROM pg_control_system())
    || '/' || (SELECT oid FROM pg_database WHERE datname = current_database())
"""


class RepositoryBusyError(Exception):
    """Another process is ingesting the repository. The message can be shown to users."""


@dataclass(slots=True)
class FileSummary:
    """Counts of what was stored for one commit.

    ``outcomes`` counts the files that a parser supports. ``fallbacks`` counts those of them that
    could not be parsed and have only plain text chunks, by the reason. ``line_splitting`` counts
    the other parsed files whose statement places are missing. Their large code is split at lines.
    """

    included: int = 0
    source_bytes: int = 0
    skipped: Counter[SkipReason] = field(default_factory=Counter)
    outcomes: Counter[ParseOutcome] = field(default_factory=Counter)
    fallbacks: Counter[DiagnosticCode] = field(default_factory=Counter)
    line_splitting: int = 0
    diagnostics: int = 0
    definitions: int = 0
    imports: int = 0
    module_names: int = 0
    chunks: int = 0

    def add(self, item: ProcessedFile | SkippedFile) -> None:
        if isinstance(item, SkippedFile):
            self.skipped[item.reason] += 1
            return
        self.included += 1
        self.source_bytes += item.file.size_bytes
        self.chunks += len(item.chunks)
        if (report := item.report) is None:
            return
        self.outcomes[report.outcome] += 1
        if report.outcome is ParseOutcome.FAILED:
            self.fallbacks[report.diagnostics[0].code] += 1
        elif report.statement_starts is None:
            self.line_splitting += 1
        self.diagnostics += report.diagnostic_count
        self.definitions += len(report.definitions)
        self.imports += len(report.imports)
        self.module_names += len(report.module_names)


@contextmanager
def repository_lock(engine: Engine, url: str, *, wait: bool = False) -> Iterator[Connection]:
    """Lock a repository and provide the connection that holds the lock.

    This is a PostgreSQL session lock. It works across processes and is not tied to a transaction.
    PostgreSQL releases it when the connection ends, so a crash cannot leave it behind. Use the same
    connection for the changes: if it breaks, the changes are undone together with the lock.

    With ``wait`` it waits for the lock until the lock timeout.

    Raises:
        RepositoryBusyError: Another connection holds the lock.
    """
    key = _lock_key(url)
    with engine.connect() as connection:
        try:
            if wait:
                connection.execute(select(func.pg_advisory_lock(key)))
            elif not connection.execute(select(func.pg_try_advisory_lock(key))).scalar_one():
                raise RepositoryBusyError(
                    "This repository is already being ingested. Try again when that has finished."
                )
            # End the transaction, because fetching takes long. The lock stays.
            connection.commit()
        except BaseException as error:
            # The lock may be held already, so do not return this connection to the pool.
            connection.invalidate()
            if isinstance(error, OperationalError) and isinstance(error.orig, LockNotAvailable):
                raise RepositoryBusyError("The repository is still locked.") from error
            raise
        try:
            yield connection
        finally:
            _unlock(connection, key)


def _unlock(connection: Connection, key: int) -> None:
    """Release the lock, or close the connection, which releases it too."""
    if connection.invalidated:
        return  # The connection is closed already.
    try:
        connection.rollback()
        connection.execute(select(func.pg_advisory_unlock(key)))
        connection.commit()
    except BaseException as error:
        # Never return a connection to the pool that may still hold the lock.
        connection.invalidate()
        if not isinstance(error, SQLAlchemyError):
            raise
        logger.warning("The database connection was closed to release a repository lock.")


def _lock_key(url: str) -> int:
    """Return a 64-bit number for a URL. Two URLs with the same number would only wait in turn."""
    return int.from_bytes(hashlib.sha256(url.encode()).digest()[:8], signed=True)


def store_files(
    connection: Connection,
    url: str,
    commit_sha: str,
    files: Iterable[ProcessedFile | SkippedFile],
    *,
    max_batch_bytes: int,
    target_tokens: int,
    deadline: Deadline,
) -> FileSummary:
    """Make ``files`` the index of the repository, without committing the transaction.

    The symbols and chunks of the commit that was indexed before are deleted, also if it is the same
    one. Until the transaction is committed, other connections still see them.

    Rows that exist already keep their IDs: those of the repository, the commit, and every file
    with the same path. Files that are no longer listed are deleted. Older commits keep their
    files, without symbols and chunks. Call this once for each transaction.

    See ``BatchWriter`` for the limits of a batch.

    Raises:
        IndexingTimeoutError: No time is left.
    """
    repository_id = _repository_id(connection, url)
    commit_id = _commit_id(connection, repository_id, commit_sha)
    SEEN_FILES.create(connection, checkfirst=False)

    deadline.check()
    # This deletes everything that belongs to the old index.
    connection.execute(delete(RepositoryIndex).filter_by(repository_id=repository_id))
    connection.execute(
        insert(RepositoryIndex).values(
            repository_id=repository_id,
            commit_id=commit_id,
            chunker_version=CHUNKER_VERSION,
            target_tokens=target_tokens,
        )
    )

    summary = FileSummary()
    batch = BatchWriter(connection, commit_id, max_batch_bytes, deadline)
    for item in files:
        if isinstance(item, SkippedFile):
            batch.add_file(_file_row(commit_id, item))
        else:
            batch.add_file(_file_row(commit_id, item.file))
            for table, row in index_rows(commit_id, item):
                batch.add(table, row)
        summary.add(item)
    batch.flush()

    deadline.check()
    connection.execute(
        delete(File).where(
            File.commit_id == commit_id,
            ~exists().where(SEEN_FILES.c.path_hash == File.path_hash),
        )
    )
    return summary


def current_transaction_id(connection: Connection) -> str:
    """Return a name for the open transaction, for :func:`was_committed`.

    Transaction numbers are only unique within one PostgreSQL installation, so the name starts with
    the installation and the database.
    """
    transaction_id: str = connection.execute(
        text(f"SELECT {DATABASE_ID} || '/' || pg_current_xact_id()")
    ).scalar_one()
    return transaction_id


def was_committed(connection: Connection, transaction_id: str) -> bool | None:
    """Return whether one earlier transaction was committed, or ``None`` if it is not known.

    It is not known if the transaction is still open, belongs to another database, or is so old that
    PostgreSQL has forgotten it.
    """
    database_id, _, number = transaction_id.rpartition("/")
    try:
        if connection.execute(text(f"SELECT {DATABASE_ID}")).scalar_one() != database_id:
            return None
        status = connection.execute(
            text("SELECT pg_xact_status(CAST(:number AS xid8))"), {"number": number}
        ).scalar_one()
    except DataError:
        # PostgreSQL has not reached this number, for example after an old backup was restored.
        return None
    finally:
        connection.rollback()  # End the transaction that reading started.
    return {"committed": True, "aborted": False}.get(status)


def _repository_id(connection: Connection, url: str) -> int:
    connection.execute(postgresql_insert(Repository).values(url=url).on_conflict_do_nothing())
    return connection.execute(select(Repository.id).where(Repository.url == url)).scalar_one()


def _commit_id(connection: Connection, repository_id: int, commit_sha: str) -> int:
    values = {"repository_id": repository_id, "commit_sha": commit_sha}
    connection.execute(postgresql_insert(Commit).values(values).on_conflict_do_nothing())
    return connection.execute(select(Commit.id).filter_by(**values)).scalar_one()


def _file_row(commit_id: int, file: IncludedFile | SkippedFile) -> dict[str, Any]:
    row: dict[str, Any] = {
        "commit_id": commit_id,
        "path": file.path,
        "path_hash": bytes.fromhex(file.path_sha256),
        "skip_reason": None,
        "language": None,
        "size_bytes": None,
        "content_hash": None,
        "line_count": None,
    }
    if isinstance(file, SkippedFile):
        return row | {"skip_reason": file.reason.value}
    return row | {
        "language": file.language,
        "size_bytes": file.size_bytes,
        "content_hash": bytes.fromhex(file.sha256),
        "line_count": file.line_count,
    }
