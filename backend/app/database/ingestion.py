"""Storage of ingestion metadata, and the lock that allows one ingestion for each repository."""

import hashlib
import logging
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from psycopg.errors import LockNotAvailable
from sqlalchemy import (
    Column,
    Connection,
    Engine,
    LargeBinary,
    MetaData,
    Table,
    delete,
    exists,
    func,
    insert,
    select,
    text,
    tuple_,
)
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.exc import DataError, OperationalError, SQLAlchemyError

from app.database.models import Commit, File, Repository
from app.ingestion.file_filter import SkipReason
from app.ingestion.repository_files import IncludedFile, SkippedFile

logger = logging.getLogger(__name__)

BATCH_ROWS = 1000
DATABASE_ID = """
(SELECT system_identifier FROM pg_control_system())
    || '/' || (SELECT oid FROM pg_database WHERE datname = current_database())
"""

# The files of the current ingestion. PostgreSQL deletes this table when the transaction ends, and
# other connections cannot see it. It is not part of the schema, so it needs no migration.
_SEEN_FILES = Table(
    "seen_files",
    MetaData(),
    Column("path_hash", LargeBinary, primary_key=True),
    prefixes=["TEMPORARY"],
    postgresql_on_commit="DROP",
)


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


def store_files(
    connection: Connection,
    url: str,
    commit_sha: str,
    files: Iterable[IncludedFile | SkippedFile],
    max_batch_bytes: int,
) -> FileSummary:
    """Make the stored files of one commit match ``files``, without committing the transaction.

    Rows that exist already keep their IDs: those of the repository, the commit, and every file
    with the same path. Files that are no longer listed are deleted. Call this once for each
    transaction.

    A batch has at most ``BATCH_ROWS`` rows and ``max_batch_bytes`` of path text. A single longer
    path gets its own batch.
    """
    commit_id = _commit_id(connection, _repository_id(connection, url), commit_sha)
    _SEEN_FILES.create(connection, checkfirst=False)

    summary = FileSummary()
    batch: list[dict[str, Any]] = []
    batch_bytes = 0
    for file in files:
        path_bytes = len(file.path.encode())
        if batch and (len(batch) == BATCH_ROWS or batch_bytes + path_bytes > max_batch_bytes):
            _store_batch(connection, batch)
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
        _store_batch(connection, batch)
    connection.execute(
        delete(File).where(
            File.commit_id == commit_id,
            ~exists().where(_SEEN_FILES.c.path_hash == File.path_hash),
        )
    )
    return summary


def _store_batch(connection: Connection, batch: list[dict[str, Any]]) -> None:
    """Insert new files and update changed ones."""
    # This also rejects a repeated path. The next statement alone would overwrite the first one.
    connection.execute(insert(_SEEN_FILES), [{"path_hash": row["path_hash"]} for row in batch])

    statement = postgresql_insert(File)
    changes = {
        column.name: statement.excluded[column.name]
        for column in File.__table__.columns
        if column.name not in ("id", "commit_id", "path_hash")
    }
    stored = tuple_(*(File.__table__.columns[name] for name in changes))
    connection.execute(
        statement.on_conflict_do_update(
            index_elements=[File.commit_id, File.path_hash],
            set_=changes,
            # Do not write unchanged rows again, because PostgreSQL would store a new copy of each.
            where=stored.is_distinct_from(tuple_(*changes.values())),
        ),
        batch,
    )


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
