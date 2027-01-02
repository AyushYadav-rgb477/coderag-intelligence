"""Helpers for tests of the complete ingestion. Its fixtures are in ``conftest``."""

from collections.abc import Callable
from typing import Any

from git_helpers import git
from sqlalchemy import Connection, Engine, create_engine, select, text

from app.database.ingestion import repository_lock
from app.database.models import Commit, File, Repository
from app.ingestion.repository_fetch import FETCHED_REF
from app.ingestion.repository_storage import RepositoryStorage

URL = "https://github.com/owner/name"

Row = tuple[Any, ...]


def rows(engine: Engine) -> list[Row]:
    """All stored file metadata, without the generated IDs."""
    statement = (
        select(
            Repository.url,
            Commit.commit_sha,
            File.path,
            File.path_hash,
            File.skip_reason,
            File.language,
            File.size_bytes,
            File.content_hash,
            File.line_count,
        )
        .join(Commit, Commit.repository_id == Repository.id)
        .join(File, File.commit_id == Commit.id)
        .order_by(Commit.commit_sha, File.path_hash)
    )
    with engine.connect() as connection:
        return [tuple(row) for row in connection.execute(statement)]


def ids(engine: Engine) -> tuple[list[Row], list[Row]]:
    with engine.connect() as connection:
        repositories = connection.execute(select(Repository.id, Repository.url)).all()
        commits = connection.execute(select(Commit.id, Commit.commit_sha)).all()
    return [tuple(row) for row in repositories], [tuple(row) for row in commits]


def file_versions(engine: Engine) -> dict[tuple[str, str], tuple[int, str]]:
    """The ID of every file by commit and path, with the number of the transaction that wrote it."""
    statement = select(Commit.commit_sha, File.path, File.id, text("files.xmin::text")).join(
        Commit, Commit.id == File.commit_id
    )
    with engine.connect() as connection:
        return {(sha, path): (id_, xmin) for sha, path, id_, xmin in connection.execute(statement)}


def file_ids(engine: Engine) -> dict[tuple[str, str], int]:
    return {key: id_ for key, (id_, _) in file_versions(engine).items()}


def stored_commit(storage: RepositoryStorage) -> str | None:
    """The commit in the data folder, after checking that nothing else is left."""
    folder = storage.path.parent
    # The lock file always stays.
    assert set(folder.iterdir()) - {storage.path} == {storage.lock_file}
    return git(storage.path, "rev-parse", FETCHED_REF) if storage.path.exists() else None


def assert_unlocked(engine: Engine, storage: RepositoryStorage) -> None:
    other = other_engine(engine)
    with storage.lock(), repository_lock(other, URL):
        pass
    other.dispose()


def other_engine(engine: Engine) -> Engine:
    """An engine with its own connections, like another process."""
    return create_engine(engine.url)


def end_session(engine: Engine, connection: Connection) -> None:
    """Break a connection from the server's side."""
    pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
    other = other_engine(engine)
    with other.connect() as administrator:
        # Wait up to five seconds, so that the session has really ended.
        ended = administrator.execute(text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid})
        assert ended.scalar_one()
    other.dispose()


def lose_connection(engine: Engine, *, stored: bool) -> Callable[[Connection], None]:
    """Return a commit that breaks the connection before or after PostgreSQL stored the data."""

    def commit(connection: Connection) -> None:
        if stored:
            connection.commit()
        end_session(engine, connection)
        # Fails with the same error in both cases.
        connection.commit()
        connection.execute(text("SELECT 1"))

    return commit
