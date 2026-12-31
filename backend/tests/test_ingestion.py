"""Tests for the complete ingestion, from the URL to the stored metadata.

They use a local Git repository in place of GitHub, and a real PostgreSQL server.
"""

import os
import subprocess
import sys
import time
from collections.abc import Callable, Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from database_helpers import migrate
from git_helpers import commit_file, git
from local_ingestion import fetch_from
from pydantic import SecretStr
from sqlalchemy import Connection, Engine, create_engine, event, select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from app.config import Settings
from app.database import ingestion as database_ingestion
from app.database.engine import create_database_engine
from app.database.ingestion import (
    RepositoryBusyError,
    current_transaction_id,
    repository_lock,
    store_files,
    was_committed,
)
from app.database.models import Commit, File, Repository
from app.ingestion import pipeline, repository_storage
from app.ingestion.__main__ import FAILED, OUTCOME_UNKNOWN, main
from app.ingestion.file_filter import SkipReason
from app.ingestion.pipeline import (
    IngestionOutcomeUnknownError,
    IngestionResult,
    ingest_repository,
)
from app.ingestion.repository_fetch import (
    BYTES_PER_MB,
    FETCHED_REF,
    RepositoryFetchError,
    remove_directory,
)
from app.ingestion.repository_files import IncludedFile, SkippedFile, SourceLimitError
from app.ingestion.repository_storage import RepositoryStorage, RepositoryStorageError
from app.ingestion.repository_url import parse_repository_url

URL = "https://github.com/owner/name"
# Fixed values prove that Windows and Linux give the same hashes.
CONTENT_HASH = "0a6b2723863928e3231a2ff13125b2491a9a7dc872d92d1668e29ec357473653"
PATH_HASH = "315e4e00837189b377cdda3d5f8adbbb711d30c06ee3bb490f0468e3b502e590"

Row = tuple[Any, ...]


@pytest.fixture(scope="module")
def database(new_database: Callable[[], Engine]) -> Engine:
    engine = new_database()
    migrate(engine, command.upgrade, "head")
    return engine


@pytest.fixture
def settings(database: Engine, tmp_path: Path) -> Settings:
    url = database.url
    assert url.host and url.port and url.database and url.username
    assert isinstance(url.password, str)
    return Settings(
        data_dir=tmp_path / "data",
        database_host=url.host,
        database_port=url.port,
        database_name=url.database,
        database_user=url.username,
        database_password=SecretStr(url.password),
    )


@pytest.fixture
def engine(database: Engine, settings: Settings) -> Iterator[Engine]:
    """An engine that the application creates, on an empty test database."""
    with database.begin() as connection:
        connection.execute(text("TRUNCATE repositories CASCADE"))
    engine = create_database_engine(settings)
    yield engine
    engine.dispose()


@pytest.fixture
def source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A local repository that is fetched in place of the one on GitHub."""
    repository = tmp_path / "source"
    (repository / "src").mkdir(parents=True)
    git(repository, "init", "--quiet", "--initial-branch=main")
    (repository / ".env").write_bytes(b"PASSWORD=x\n")
    (repository / "image.png").write_bytes(b"\x89PNG\0")
    commit_file(repository, "src/first.py", b"first = 1\r\n")

    monkeypatch.setattr(pipeline, "fetch_repository", fetch_from(repository))
    return repository


@pytest.fixture
def storage(settings: Settings) -> RepositoryStorage:
    return RepositoryStorage(parse_repository_url(URL), settings.data_dir)


@pytest.fixture
def ingest(engine: Engine, settings: Settings, source: Path) -> Callable[..., IngestionResult]:
    def run(reference: str | None = None, **changes: Any) -> IngestionResult:
        return ingest_repository(URL, reference, settings.model_copy(update=changes), engine)

    return run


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


def test_metadata_of_a_commit_is_stored(
    ingest: Callable[..., IngestionResult], engine: Engine, source: Path, storage: RepositoryStorage
) -> None:
    result = ingest()

    head = git(source, "rev-parse", "HEAD")
    assert result.url == URL
    assert result.commit_sha == head
    assert (result.files.included, result.files.source_bytes) == (1, 11)
    assert result.files.skipped == {
        SkipReason.EXCLUDED_BY_CONFIGURATION: 1,
        SkipReason.BINARY: 1,
    }
    stored = {row[2]: row for row in rows(engine)}
    assert set(stored) == {".env", "image.png", "src/first.py"}
    assert stored["src/first.py"] == (
        URL,
        head,
        "src/first.py",
        bytes.fromhex(PATH_HASH),
        None,
        "python",
        11,
        bytes.fromhex(CONTENT_HASH),
        1,
    )
    assert stored["image.png"][4:] == ("binary", None, None, None, None)
    assert stored_commit(storage) == head
    assert_unlocked(engine, storage)


def test_same_commit_twice_gives_the_same_metadata(
    ingest: Callable[..., IngestionResult], engine: Engine, storage: RepositoryStorage
) -> None:
    first = ingest()
    before = rows(engine), ids(engine), file_versions(engine)

    second = ingest()

    assert second.files == first.files
    # The same row versions also show that unchanged files were not written again.
    assert (rows(engine), ids(engine), file_versions(engine)) == before
    assert stored_commit(storage) == first.commit_sha


def test_changed_filter_settings_update_the_files_and_keep_their_ids(
    ingest: Callable[..., IngestionResult], engine: Engine
) -> None:
    ingest()
    before = ids(engine), file_ids(engine)
    original = rows(engine)

    result = ingest(excluded_files=("src",))

    assert result.files.skipped == {SkipReason.EXCLUDED_BY_CONFIGURATION: 1, SkipReason.BINARY: 1}
    reasons = {row[2]: row[4] for row in rows(engine)}
    assert reasons == {
        ".env": None,
        "image.png": "binary",
        "src/first.py": "excluded_by_configuration",
    }
    # Every column of the file belongs to the new result, not only its reason.
    [skipped] = [row for row in rows(engine) if row[2] == "src/first.py"]
    assert skipped[4:] == ("excluded_by_configuration", None, None, None, None)
    assert (ids(engine), file_ids(engine)) == before

    ingest()
    assert rows(engine) == original
    assert (ids(engine), file_ids(engine)) == before


def store(engine: Engine, files: list[SkippedFile], commit_sha: str = "a" * 40) -> None:
    with engine.connect() as connection:
        store_files(connection, URL, commit_sha, files, max_batch_bytes=BYTES_PER_MB)
        connection.commit()


def test_files_that_are_no_longer_listed_are_deleted(engine: Engine) -> None:
    # More than one batch, with files that disappear, stay and arrive in different batches.
    files = [SkippedFile(f"{n}", f"{n:064x}", SkipReason.BINARY) for n in range(2600)]
    store(engine, files[:2500])
    store(engine, files[:2500], "b" * 40)
    before = file_ids(engine)

    store(engine, files[1:1200] + files[1201:])

    after = file_ids(engine)
    first = {path: id_ for (sha, path), id_ in after.items() if sha == "a" * 40}
    assert set(first) == {file.path for file in files} - {"0", "1200"}
    # Files that stayed keep their IDs, and new files never get the ID of an older one.
    assert all(before.get(("a" * 40, path), id_) == id_ for path, id_ in first.items())
    assert {first[str(n)] for n in range(2500, 2600)}.isdisjoint(before.values())
    # Another commit with the same paths is not touched.
    other = {key: id_ for key, id_ in after.items() if key[0] == "b" * 40}
    assert other == {key: id_ for key, id_ in before.items() if key[0] == "b" * 40}
    assert len(other) == 2500


def test_commit_without_files_deletes_all_of_them(engine: Engine) -> None:
    store(engine, [SkippedFile("a", "0" * 64, SkipReason.BINARY)])

    store(engine, [])

    assert rows(engine) == []


@pytest.mark.parametrize("distance", [1, 1000])
def test_repeated_path_is_rejected_and_changes_nothing(distance: int, engine: Engine) -> None:
    store(engine, [SkippedFile("0", f"{0:064x}", SkipReason.BINARY)])
    before = rows(engine), file_versions(engine)
    files = [SkippedFile(f"{n}", f"{n:064x}", SkipReason.LFS_POINTER) for n in range(distance)]

    # The repeated path is in the same batch, or in the next one.
    with pytest.raises(IntegrityError):
        store(engine, [*files, SkippedFile("0", f"{0:064x}", SkipReason.SYMBOLIC_LINK)])

    assert (rows(engine), file_versions(engine)) == before


def test_failure_undoes_updates_and_deletions(engine: Engine) -> None:
    files = [SkippedFile(f"{n}", f"{n:064x}", SkipReason.BINARY) for n in range(2500)]
    store(engine, files)
    before = rows(engine), file_versions(engine)

    changed = [SkippedFile(f"{n}", f"{n:064x}", SkipReason.LFS_POINTER) for n in range(2000)]
    with engine.connect() as connection:
        store_files(connection, URL, "a" * 40, changed, max_batch_bytes=BYTES_PER_MB)
        reasons = connection.execute(select(File.skip_reason)).scalars().all()
        assert reasons == ["lfs_pointer"] * 2000
        connection.rollback()

    assert (rows(engine), file_versions(engine)) == before


def test_another_commit_keeps_the_metadata_of_the_first(
    ingest: Callable[..., IngestionResult], engine: Engine, source: Path, storage: RepositoryStorage
) -> None:
    first = ingest()
    before = rows(engine)
    latest = commit_file(source, "second.py", b"")

    second = ingest("main")

    assert second.commit_sha == latest
    assert [row for row in rows(engine) if row[1] == first.commit_sha] == before
    assert len(ids(engine)[0]) == 1
    assert stored_commit(storage) == latest


@pytest.mark.parametrize("ingested_before", [False, True])
def test_failure_after_several_batches_changes_nothing(
    ingested_before: bool,
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = ingest().commit_sha if ingested_before else None
    before = rows(engine), ids(engine), file_versions(engine)
    commit_file(source, "second.py", b"")
    batches: list[int] = []

    def count(_: Any, __: Any, statement: str, values: Any, ___: Any, many: bool) -> None:
        if statement.startswith("INSERT INTO files"):
            batches.append(len(values) if many else 1)

    def many_files(*_: object) -> Generator[IncludedFile | SkippedFile]:
        for number in range(2500):
            yield SkippedFile(f"{number}", f"{number:064x}", SkipReason.BINARY)
        raise SourceLimitError("The repository has too many files.")

    monkeypatch.setattr(pipeline, "read_files", many_files)
    event.listen(engine, "before_cursor_execute", count)

    with pytest.raises(SourceLimitError):
        ingest()

    assert batches == [1000, 1000]
    assert (rows(engine), ids(engine), file_versions(engine)) == before
    assert stored_commit(storage) == old
    assert_unlocked(engine, storage)


def test_batches_are_limited_by_rows_and_path_bytes(engine: Engine) -> None:
    batches: list[list[str]] = []

    def record(_: Any, __: Any, statement: str, values: Any, ___: Any, many: bool) -> None:
        if statement.startswith("INSERT INTO files"):
            batches.append([row["path"] for row in (values if many else [values])])

    paths = ["aaaa", "bbbbbb", "c", "d" * 11, "éé", "ffffff", "g"]
    files = [SkippedFile(path, f"{n:064x}", SkipReason.BINARY) for n, path in enumerate(paths)]
    event.listen(engine, "before_cursor_execute", record)
    with engine.connect() as connection:
        summary = store_files(connection, URL, "a" * 40, files, max_batch_bytes=10)

    assert batches == [["aaaa", "bbbbbb"], ["c"], ["d" * 11], ["éé", "ffffff"], ["g"]]
    assert summary.skipped == {SkipReason.BINARY: 7}
    assert rows(engine) == []


@pytest.mark.parametrize("rows_in_batch", [999, 1000, 1001])
def test_batch_row_limit(rows_in_batch: int, engine: Engine) -> None:
    sizes: list[int] = []

    def record(_: Any, __: Any, statement: str, values: Any, ___: Any, many: bool) -> None:
        if statement.startswith("INSERT INTO files"):
            sizes.append(len(values) if many else 1)

    event.listen(engine, "before_cursor_execute", record)
    files = [SkippedFile("a", f"{n:064x}", SkipReason.BINARY) for n in range(rows_in_batch)]
    with engine.connect() as connection:
        store_files(connection, URL, "a" * 40, files, max_batch_bytes=BYTES_PER_MB)

    assert sizes == ([1000, 1] if rows_in_batch == 1001 else [rows_in_batch])


def test_escaped_path_above_the_batch_limit_gets_its_own_batch(engine: Engine) -> None:
    batches: list[list[str]] = []

    def record(_: Any, __: Any, statement: str, values: Any, ___: Any, many: bool) -> None:
        if statement.startswith("INSERT INTO files"):
            batches.append([row["path"] for row in (values if many else [values])])

    # The path has ten bytes, which the path limit allows. Its escaped text is four times longer.
    escaped = (b"\xff" * 10).decode("utf-8", errors="backslashreplace")
    assert len(escaped) == 40
    paths = ["a", escaped, "b", "c"]
    files = [
        SkippedFile(path, f"{n:064x}", SkipReason.INVALID_PATH) for n, path in enumerate(paths)
    ]
    event.listen(engine, "before_cursor_execute", record)
    with engine.connect() as connection:
        store_files(connection, URL, "a" * 40, files, max_batch_bytes=10)
        connection.commit()

    assert batches == [["a"], [escaped], ["b", "c"]]
    assert {row[2] for row in rows(engine)} == set(paths)


def test_result_of_one_transaction_is_known(engine: Engine) -> None:
    with engine.connect() as connection, engine.connect() as other:
        committed = current_transaction_id(connection)
        connection.commit()
        rolled_back = current_transaction_id(connection)
        connection.rollback()
        still_open = current_transaction_id(connection)

        assert was_committed(other, committed) is True
        assert was_committed(other, rolled_back) is False
        assert was_committed(other, still_open) is None


def test_result_is_not_known_for_a_foreign_or_future_transaction(engine: Engine) -> None:
    with engine.connect() as connection:
        committed = current_transaction_id(connection)
        connection.commit()
        installation, database, number = committed.split("/")

        for foreign in (f"1/{database}/{number}", f"{installation}/1/{number}"):
            assert was_committed(connection, foreign) is None
        assert was_committed(connection, f"{installation}/{database}/{int(number) + 10**9}") is None


def test_failed_fetch_changes_nothing(
    ingest: Callable[..., IngestionResult], engine: Engine, storage: RepositoryStorage
) -> None:
    old = ingest().commit_sha
    before = rows(engine)

    with pytest.raises(RepositoryFetchError):
        ingest("missing")

    assert rows(engine) == before
    assert stored_commit(storage) == old
    assert_unlocked(engine, storage)


def test_failed_folder_replacement_changes_nothing(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = ingest().commit_sha
    before = rows(engine), ids(engine)
    commit_file(source, "second.py", b"")
    rename = Path.rename

    def fail_for_new_repository(self: Path, target: Path) -> Path:
        if self.name == "repository.git" and target == storage.path:
            raise PermissionError("in use")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_for_new_repository)
    with pytest.raises(RepositoryStorageError, match="moved into place"):
        ingest()

    assert (rows(engine), ids(engine)) == before
    assert stored_commit(storage) == old
    assert_unlocked(engine, storage)


def test_commit_that_postgresql_rejects_changes_nothing(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = ingest().commit_sha
    before = rows(engine), ids(engine)
    commit_file(source, "second.py", b"")

    def rejected(connection: Connection) -> None:
        # PostgreSQL checks this constraint only during the commit.
        connection.execute(
            text("CREATE TEMP TABLE once (id int UNIQUE DEFERRABLE INITIALLY DEFERRED)")
        )
        connection.execute(text("INSERT INTO once VALUES (1), (1)"))
        connection.commit()

    monkeypatch.setattr(pipeline, "_commit", rejected)
    with pytest.raises(IntegrityError):
        ingest()

    assert (rows(engine), ids(engine)) == before
    assert stored_commit(storage) == old
    assert_unlocked(engine, storage)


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


@pytest.mark.parametrize("ingested_before", [False, True])
def test_lost_connection_after_the_commit_is_a_success(
    ingested_before: bool,
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if ingested_before:
        ingest()
    latest = commit_file(source, "second.py", b"")
    monkeypatch.setattr(pipeline, "_commit", lose_connection(engine, stored=True))

    result = ingest()

    assert result.commit_sha == latest
    assert latest in {row[1] for row in rows(engine)}
    assert stored_commit(storage) == latest
    assert_unlocked(engine, storage)


@pytest.mark.parametrize("ingested_before", [False, True])
def test_lost_connection_before_the_commit_changes_nothing(
    ingested_before: bool,
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = ingest().commit_sha if ingested_before else None
    before = rows(engine), ids(engine)
    commit_file(source, "second.py", b"")
    monkeypatch.setattr(pipeline, "_commit", lose_connection(engine, stored=False))

    with pytest.raises(OperationalError):
        ingest()

    assert (rows(engine), ids(engine)) == before
    assert stored_commit(storage) == old
    assert_unlocked(engine, storage)


def lose_the_outcome(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    reference: str,
    *,
    stored: bool,
) -> None:
    """Start an ingestion whose connection breaks, and whose result cannot be checked."""

    def unreachable(*arguments: Any, **options: Any) -> Any:
        if options.get("wait"):
            raise OperationalError("connect", None, Exception("The server is gone."))
        return repository_lock(*arguments, **options)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "_commit", lose_connection(engine, stored=stored))
        patch.setattr(pipeline, "repository_lock", unreachable)
        with pytest.raises(IngestionOutcomeUnknownError, match="not known"):
            ingest(reference)


@pytest.mark.parametrize("delayed", [False, True])
def test_failed_ingestion_of_an_older_commit_keeps_the_latest(
    delayed: bool,
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The older commit is in the database, but this attempt to ingest it again fails.
    older = ingest().commit_sha
    latest = commit_file(source, "second.py", b"")
    assert ingest().commit_sha == latest
    before = rows(engine), ids(engine)

    if delayed:
        lose_the_outcome(ingest, engine, monkeypatch, older, stored=False)
        with pytest.raises(RepositoryFetchError):
            ingest("missing")
    else:
        with monkeypatch.context() as patch:
            patch.setattr(pipeline, "_commit", lose_connection(engine, stored=False))
            with pytest.raises(OperationalError):
                ingest(older)

    assert stored_commit(storage) == latest
    assert (rows(engine), ids(engine)) == before


@pytest.mark.parametrize("delayed", [False, True])
def test_repeated_ingestion_of_an_older_commit_can_succeed(
    delayed: bool,
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    older = ingest().commit_sha
    commit_file(source, "second.py", b"")
    ingest()

    if delayed:
        lose_the_outcome(ingest, engine, monkeypatch, older, stored=True)
        with pytest.raises(RepositoryFetchError):
            ingest("missing")
    else:
        monkeypatch.setattr(pipeline, "_commit", lose_connection(engine, stored=True))
        assert ingest(older).commit_sha == older

    assert stored_commit(storage) == older


def test_recovery_without_an_answer_keeps_both_folders(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = ingest().commit_sha
    latest = commit_file(source, "second.py", b"")
    lose_the_outcome(ingest, engine, monkeypatch, "main", stored=False)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "was_committed", lambda *_: None)
        with pytest.raises(RepositoryStorageError, match="cannot be determined"):
            ingest()

    assert git(storage.path, "rev-parse", FETCHED_REF) == latest
    assert git(storage.previous, "rev-parse", FETCHED_REF) == old
    assert storage.pending.exists()


@pytest.mark.parametrize("stored", [False, True])
def test_unknown_outcome_keeps_both_folders_until_the_next_ingestion(
    stored: bool,
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = ingest().commit_sha
    latest = commit_file(source, "second.py", b"")

    lose_the_outcome(ingest, engine, monkeypatch, "main", stored=stored)

    assert git(storage.path, "rev-parse", FETCHED_REF) == latest
    assert git(storage.previous, "rev-parse", FETCHED_REF) == old
    assert storage.pending.exists()

    # Recovery happens first, so it also works when the ingestion itself then fails.
    with pytest.raises(RepositoryFetchError):
        ingest("missing")
    assert stored_commit(storage) == (latest if stored else old)
    assert stored_commit(storage) in {row[1] for row in rows(engine)}


def test_interruption_after_the_commit_keeps_the_result(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def interrupted(connection: Connection) -> None:
        connection.commit()
        raise KeyboardInterrupt

    monkeypatch.setattr(pipeline, "_commit", interrupted)
    with pytest.raises(KeyboardInterrupt):
        ingest()

    assert {row[1] for row in rows(engine)} == {stored_commit(storage)}
    assert_unlocked(engine, storage)


def test_failed_cleanup_after_the_commit_is_a_success(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ingest()
    latest = commit_file(source, "second.py", b"")

    with monkeypatch.context() as patch:
        patch.setattr(
            repository_storage,
            "remove_directory",
            lambda folder: None if folder == storage.previous else remove_directory(folder),
        )
        assert ingest().commit_sha == latest

    assert "could not be deleted" in caplog.text
    assert latest in {row[1] for row in rows(engine)}
    assert storage.previous.exists()

    ingest()
    assert stored_commit(storage) == latest


# Holds only the database lock, like an ingestion with another data folder.
LOCK_HOLDER = """
import sys, time
from app.config import Settings
from app.database.engine import create_database_engine
from app.database.ingestion import repository_lock
with repository_lock(create_database_engine(Settings()), sys.argv[1]):
    print("locked", flush=True)
    time.sleep(60)
"""


def database_environment(settings: Settings) -> dict[str, str]:
    assert settings.database_password is not None
    return {
        "CODERAG_DATA_DIR": str(settings.data_dir),
        "CODERAG_DATABASE_HOST": settings.database_host,
        "CODERAG_DATABASE_PORT": str(settings.database_port),
        "CODERAG_DATABASE_NAME": settings.database_name,
        "CODERAG_DATABASE_USER": settings.database_user,
        "CODERAG_DATABASE_PASSWORD": settings.database_password.get_secret_value(),
    }


def test_database_lock_of_another_process_rejects_the_ingestion(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    settings: Settings,
    storage: RepositoryStorage,
) -> None:
    holder = subprocess.Popen(
        [sys.executable, "-c", LOCK_HOLDER, URL],
        cwd=Path(__file__).resolve().parents[1],
        env=os.environ | database_environment(settings),
        stdout=subprocess.PIPE,
        text=True,
    )
    with holder:
        try:
            assert holder.stdout is not None
            assert holder.stdout.readline() == "locked\n"
            with pytest.raises(RepositoryBusyError, match="already being ingested"):
                ingest()
            assert stored_commit(storage) is None
            with repository_lock(engine, "https://github.com/owner/other"):
                pass
        finally:
            holder.kill()

    # The end of the process released the lock. PostgreSQL may need a moment to notice it.
    with repository_lock(engine, URL, wait=True):
        pass
    ingest()


def ingest_in_another_process(settings: Settings, source: Path) -> subprocess.CompletedProcess[str]:
    """Run the command line in a new process, with the local repository in place of GitHub."""
    tests = Path(__file__).resolve().parent
    return subprocess.run(
        [sys.executable, str(tests / "local_ingestion.py"), str(source), URL],
        env=os.environ | database_environment(settings) | {"PYTHONPATH": str(tests.parent)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def end_lock_holder(engine: Engine) -> None:
    """End the database session that holds the repository lock."""
    other = other_engine(engine)
    with other.connect() as administrator:
        ended = administrator.execute(
            text(
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_locks WHERE locktype = 'advisory' "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            )
        )
        assert ended.scalars().all() == [True]
    other.dispose()


# A complete ingestion that stops just before its commit, when the new repository is in place.
STOP_BEFORE_COMMIT = """
import sys, time
from pathlib import Path
from app.ingestion import pipeline
from app.ingestion.__main__ import main
from local_ingestion import fetch_from

def stop(connection):
    print("replaced", flush=True)
    time.sleep(60)

pipeline.fetch_repository = fetch_from(Path(sys.argv[1]))
pipeline._commit = stop
main(sys.argv[2:])
"""


def test_killed_ingestion_releases_its_locks_and_is_undone(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    settings: Settings,
    source: Path,
    storage: RepositoryStorage,
) -> None:
    old = ingest().commit_sha
    before = rows(engine), ids(engine)
    latest = commit_file(source, "second.py", b"")
    tests = Path(__file__).resolve().parent
    process = subprocess.Popen(
        [sys.executable, "-c", STOP_BEFORE_COMMIT, str(source), URL],
        env=os.environ
        | database_environment(settings)
        | {"PYTHONPATH": os.pathsep.join([str(tests.parent), str(tests)])},
        stdout=subprocess.PIPE,
        text=True,
    )
    with process:
        try:
            assert process.stdout is not None
            assert process.stdout.readline() == "replaced\n"
            with pytest.raises(RepositoryBusyError, match="already being ingested"):
                ingest()
            assert git(storage.path, "rev-parse", FETCHED_REF) == latest
            assert git(storage.previous, "rev-parse", FETCHED_REF) == old
        finally:
            process.kill()

    # The operating system and PostgreSQL may need a moment to notice the end of the process.
    deadline = time.monotonic() + 5
    while True:
        try:
            with storage.lock(), repository_lock(engine, URL, wait=True):
                break
        except RepositoryBusyError:
            assert time.monotonic() < deadline
            time.sleep(0.05)

    with pytest.raises(RepositoryFetchError):
        ingest("missing")
    assert (rows(engine), ids(engine)) == before
    assert stored_commit(storage) == old
    assert_unlocked(engine, storage)


def test_file_lock_is_taken_first_and_released_last(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file_lock_held: list[tuple[str, bool]] = []

    def record(moment: str) -> None:
        try:
            with RepositoryStorage(parse_repository_url(URL), storage.path.parents[1]).lock():
                file_lock_held.append((moment, False))
        except RepositoryBusyError:
            file_lock_held.append((moment, True))

    @contextmanager
    def recorded(*arguments: Any, **options: Any) -> Iterator[Connection]:
        record("before")
        with repository_lock(*arguments, **options) as connection:
            yield connection
        record("after")

    monkeypatch.setattr(pipeline, "repository_lock", recorded)
    monkeypatch.setattr(pipeline, "_commit", lose_connection(engine, stored=True))
    ingest()
    record("end")

    # The inner pair is the new connection that checks the result of the commit.
    assert file_lock_held == [
        ("before", True),
        ("before", True),
        ("after", True),
        ("after", True),
        ("end", False),
    ]


@pytest.mark.parametrize("move", ["old repository away", "new repository into place"])
def test_lost_session_while_folders_change_keeps_other_processes_out(
    move: str,
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    settings: Settings,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = ingest().commit_sha
    before = rows(engine), ids(engine)
    latest = commit_file(source, "second.py", b"")
    target_of_move = storage.previous if move == "old repository away" else storage.path
    rename = Path.rename
    others: list[subprocess.CompletedProcess[str]] = []

    def interrupted(self: Path, target: Path) -> Path:
        if target == target_of_move and not others:
            end_lock_holder(engine)
            others.append(ingest_in_another_process(settings, source))
        return rename(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupted)
        with pytest.raises((OperationalError, RepositoryStorageError)) as caught:
            ingest()

    [other] = others
    assert (other.returncode, "already being ingested" in other.stderr) == (FAILED, True)
    # The database error shows that the folder changes themselves were not disturbed.
    assert caught.type is OperationalError
    assert (rows(engine), ids(engine)) == before
    assert stored_commit(storage) == old

    # Both locks are free again, also for another process.
    assert ingest_in_another_process(settings, source).returncode == 0
    assert stored_commit(storage) == latest


def test_lost_session_during_cleanup_keeps_other_processes_out(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    settings: Settings,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ingest()
    latest = commit_file(source, "second.py", b"")
    finish = RepositoryStorage.finish
    others: list[subprocess.CompletedProcess[str]] = []

    def interrupted(self: RepositoryStorage) -> None:
        end_lock_holder(engine)
        others.append(ingest_in_another_process(settings, source))
        finish(self)

    monkeypatch.setattr(RepositoryStorage, "finish", interrupted)
    assert ingest().commit_sha == latest

    [other] = others
    assert (other.returncode, "already being ingested" in other.stderr) == (FAILED, True)
    assert stored_commit(storage) == latest


def test_checking_a_lost_commit_keeps_other_processes_out(
    ingest: Callable[..., IngestionResult],
    engine: Engine,
    settings: Settings,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = ingest().commit_sha
    commit_file(source, "second.py", b"")
    others: list[subprocess.CompletedProcess[str]] = []

    def reconnect(*arguments: Any, **options: Any) -> Any:
        if options.get("wait"):
            others.append(ingest_in_another_process(settings, source))
        return repository_lock(*arguments, **options)

    monkeypatch.setattr(pipeline, "_commit", lose_connection(engine, stored=False))
    monkeypatch.setattr(pipeline, "repository_lock", reconnect)
    with pytest.raises(OperationalError):
        ingest()

    [other] = others
    assert (other.returncode, "already being ingested" in other.stderr) == (FAILED, True)
    assert stored_commit(storage) == old


def test_waiting_for_a_lock_is_limited(engine: Engine, settings: Settings) -> None:
    other = create_database_engine(
        settings.model_copy(update={"database_connect_timeout_seconds": 1})
    )
    with (
        repository_lock(engine, URL),
        pytest.raises(RepositoryBusyError, match="still locked"),
        repository_lock(other, URL, wait=True),
    ):
        pass
    other.dispose()


def test_statement_time_is_limited(settings: Settings) -> None:
    engine = create_database_engine(settings.model_copy(update={"fetch_timeout_seconds": 1}))
    with (
        engine.connect() as connection,
        pytest.raises(OperationalError, match="statement timeout"),
    ):
        connection.execute(text("SELECT pg_sleep(10)"))
    engine.dispose()


def test_lock_is_released_when_the_connection_breaks(
    engine: Engine, storage: RepositoryStorage
) -> None:
    with repository_lock(engine, URL) as connection:
        end_session(engine, connection)

    assert_unlocked(engine, storage)


@pytest.fixture
def command_line(
    settings: Settings, engine: Engine, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in database_environment(settings).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setitem(Settings.model_config, "env_file", None)


@pytest.mark.usefixtures("command_line")
def test_command_prints_the_result(source: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([URL, "--ref", "main"]) == 0

    output = capsys.readouterr().out
    assert git(source, "rev-parse", "HEAD") in output
    assert "Included:   1 files, 11 bytes" in output
    assert "Skipped:    2 files\n  binary: 1\n  excluded_by_configuration: 1\n" in output


@pytest.mark.usefixtures("command_line")
@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        (["https://example.com/owner/name"], "Only repositories on"),
        ([URL, "--ref", "missing"], "was not found"),
    ],
)
def test_command_reports_errors(
    arguments: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(arguments) == FAILED
    assert message in capsys.readouterr().err


@pytest.mark.usefixtures("command_line")
def test_command_reports_an_unknown_outcome(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unknown(*_: object) -> IngestionResult:
        raise IngestionOutcomeUnknownError("The result is not known.")

    monkeypatch.setattr("app.ingestion.__main__.ingest_repository", unknown)

    assert main([URL]) == OUTCOME_UNKNOWN
    assert "not known" in capsys.readouterr().err


@pytest.mark.usefixtures("command_line")
def test_command_explains_a_missing_migration(
    new_database: Callable[[], Engine],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CODERAG_DATABASE_NAME", str(new_database().url.database))

    assert main([URL]) == FAILED
    assert "alembic upgrade head" in capsys.readouterr().err


def test_row_limit_is_the_approved_one() -> None:
    assert database_ingestion.BATCH_ROWS == 1000
