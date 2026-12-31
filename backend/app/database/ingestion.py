"""Storage of ingestion metadata, and the lock that allows one ingestion for each repository."""

import hashlib
import logging
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from psycopg.errors import LockNotAvailable
from sqlalchemy import Connection, Engine, delete, func, insert, select, text
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.database.models import Commit, File, Repository
from app.ingestion.file_filter import SkipReason
from app.ingestion.repository_files import IncludedFile, SkippedFile

logger = logging.getLogger(__name__)

BATCH_ROWS = 1000


class RepositoryBusyError(Exception):
    """Another process is ingesting the repository. The message can be shown to users."""


@dataclass(slots=True)
class FileSummary:
    """Counts of the files that were stored for one commit."""

    included: int = 0
    source_bytes: int = 0
    skipped: Counter[SkipReason] = field(default_factory=Counter)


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


def is_commit_stored(connection: Connection, url: str, commit_sha: str) -> bool:
    statement = (
        select(Commit.id)
        .join(Repository, Commit.repository_id == Repository.id)
        .where(Repository.url == url, Commit.commit_sha == commit_sha)
    )
    stored = connection.execute(statement).first() is not None
    connection.rollback()  # End the transaction that reading started.
    return stored


def store_files(
    connection: Connection,
    url: str,
    commit_sha: str,
    files: Iterable[IncludedFile | SkippedFile],
    max_batch_bytes: int,
) -> FileSummary:
    """Replace the files of one commit, without committing the transaction.

    The rows of the repository and the commit are kept if they exist. The files are deleted and
    inserted again, so their IDs change.

    A batch has at most ``BATCH_ROWS`` rows and ``max_batch_bytes`` of path text. A single longer
    path gets its own batch.
    """
    commit_id = _commit_id(connection, _repository_id(connection, url), commit_sha)
    connection.execute(delete(File).where(File.commit_id == commit_id))

    summary = FileSummary()
    batch: list[dict[str, Any]] = []
    batch_bytes = 0
    for file in files:
        path_bytes = len(file.path.encode())
        if batch and (len(batch) == BATCH_ROWS or batch_bytes + path_bytes > max_batch_bytes):
            connection.execute(insert(File), batch)
            batch = []
            batch_bytes = 0
        batch.append(_file_row(commit_id, file))
        batch_bytes += path_bytes
        if isinstance(file, IncludedFile):
            summary.included += 1
            summary.source_bytes += file.size_bytes
        else:
            summary.skipped[file.reason] += 1
    if batch:
        connection.execute(insert(File), batch)
    return summary


def current_transaction_id(connection: Connection) -> str:
    """Return the ID of the open transaction, for :func:`was_committed`."""
    transaction_id: str = connection.execute(text("SELECT pg_current_xact_id()::text")).scalar_one()
    return transaction_id


def was_committed(connection: Connection, transaction_id: str) -> bool | None:
    """Return whether an earlier transaction was committed, or ``None`` if it is not known."""
    status = connection.execute(
        text("SELECT pg_xact_status(CAST(:id AS xid8))"), {"id": transaction_id}
    ).scalar_one()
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
