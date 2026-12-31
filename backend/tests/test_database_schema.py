"""Tests for the migrations and the constraints of the ingestion tables."""

import hashlib
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, delete, func, insert, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.database.models import Base, Commit, File, Repository
from app.ingestion.file_filter import SkipReason
from app.ingestion.repository_url import InvalidRepositoryURLError, parse_repository_url

BACKEND = Path(__file__).resolve().parents[1]
TABLES = {"repositories", "commits", "files"}
URL = "https://github.com/owner/name"
SHA = "a" * 40
DIGEST = hashlib.sha256(b"content").digest()

INCLUDED: dict[str, Any] = {
    "path": "main.py",
    "path_hash": hashlib.sha256(b"main.py").digest(),
    "language": "python",
    "size_bytes": 7,
    "content_hash": DIGEST,
    "line_count": 1,
}
SKIPPED: dict[str, Any] = {
    "path": "image.png",
    "path_hash": hashlib.sha256(b"image.png").digest(),
    "skip_reason": "binary",
}


def migrate(engine: Engine, action: Callable[..., object], *arguments: str) -> None:
    config = Config(toml_file=BACKEND / "pyproject.toml")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        action(config, *arguments)


def schema(engine: Engine) -> set[tuple[str, ...]]:
    """Describe all columns, constraints and indexes as PostgreSQL stores them."""
    queries = [
        """
        SELECT 'column', table_name, column_name, data_type, is_nullable,
            coalesce(column_default, ''), is_identity, coalesce(identity_generation, '')
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name <> 'alembic_version'
        """,
        """
        SELECT 'constraint', conrelid::regclass::text, conname, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace
            AND conrelid::regclass::text <> 'alembic_version'
        """,
        """
        SELECT 'index', tablename, indexname, indexdef
        FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> 'alembic_version'
        """,
    ]
    with engine.connect() as connection:
        return {tuple(row) for query in queries for row in connection.execute(text(query))}


@pytest.fixture(scope="session")
def migrated(new_database: Callable[[], Engine]) -> Engine:
    engine = new_database()
    migrate(engine, command.upgrade, "head")
    return engine


@pytest.fixture
def connection(migrated: Engine) -> Iterator[Connection]:
    """A connection whose changes are undone after the test."""
    with migrated.connect() as connection:
        yield connection
        connection.rollback()


@pytest.fixture
def commit_id(connection: Connection) -> int:
    return add_commit(connection, add_repository(connection))


def add_repository(connection: Connection, url: str = URL) -> int:
    statement = insert(Repository).values(url=url).returning(Repository.id)
    return connection.execute(statement).scalar_one()


def add_commit(connection: Connection, repository_id: int, sha: str = SHA) -> int:
    statement = insert(Commit).values(repository_id=repository_id, commit_sha=sha)
    return connection.execute(statement.returning(Commit.id)).scalar_one()


def diagnostics(error: IntegrityError) -> psycopg.errors.Diagnostic:
    assert isinstance(error.orig, psycopg.Error)
    return error.orig.diag


def assert_rejected(
    connection: Connection, model: type[Base], values: dict[str, Any], constraint: str
) -> None:
    with pytest.raises(IntegrityError) as error, connection.begin_nested():
        connection.execute(insert(model).values(values))
    assert diagnostics(error.value).constraint_name == constraint


def test_upgrade_downgrade_and_upgrade_again(new_database: Callable[[], Engine]) -> None:
    engine = new_database()
    assert inspect(engine).get_table_names() == []

    migrate(engine, command.upgrade, "head")
    first = schema(engine)
    assert set(inspect(engine).get_table_names()) == TABLES | {"alembic_version"}

    migrate(engine, command.downgrade, "base")
    assert inspect(engine).get_table_names() == ["alembic_version"]
    assert schema(engine) == set()

    migrate(engine, command.upgrade, "head")
    assert schema(engine) == first


def test_migrations_match_the_models(migrated: Engine, new_database: Callable[[], Engine]) -> None:
    from_models = new_database()
    Base.metadata.create_all(from_models)

    # Alembic does not compare check constraints, so compare what PostgreSQL stored as well.
    migrate(migrated, command.check)
    assert schema(migrated) == schema(from_models)


def test_schema_comparison_notices_a_changed_check(new_database: Callable[[], Engine]) -> None:
    engine = new_database()
    migrate(engine, command.upgrade, "head")
    before = schema(engine)

    with engine.begin() as connection:
        name = "ck_files_size_not_negative"
        connection.execute(text(f"ALTER TABLE files DROP CONSTRAINT {name}"))
        connection.execute(text(f"ALTER TABLE files ADD CONSTRAINT {name} CHECK (size_bytes > 0)"))

    assert schema(engine) != before


def test_included_and_skipped_files_are_stored(connection: Connection, commit_id: int) -> None:
    connection.execute(insert(File).values(commit_id=commit_id, **INCLUDED))
    connection.execute(insert(File).values(commit_id=commit_id, **SKIPPED))

    rows = connection.execute(select(File.path, File.skip_reason).order_by(File.path)).all()

    assert [tuple(row) for row in rows] == [("image.png", "binary"), ("main.py", None)]


def test_empty_file_is_accepted(connection: Connection, commit_id: int) -> None:
    values = INCLUDED | {"size_bytes": 0, "line_count": 0}
    connection.execute(insert(File).values(commit_id=commit_id, **values))


@pytest.mark.parametrize("reason", SkipReason)
def test_every_skip_reason_is_accepted(
    reason: SkipReason, connection: Connection, commit_id: int
) -> None:
    values = SKIPPED | {"skip_reason": reason.value}
    connection.execute(insert(File).values(commit_id=commit_id, **values))


def test_repository_url_is_unique(connection: Connection) -> None:
    add_repository(connection)

    assert_rejected(connection, Repository, {"url": URL}, "uq_repositories_url")


@pytest.mark.parametrize(
    "url",
    [
        "",
        "https://github.com/Owner/name",
        "http://github.com/owner/name",
        "https://github.com/owner/name/",
        "https://github.com/owner/name\n",
        "https://example.com/https://github.com/owner/name",
        "https://githubxcom/owner/name",
    ],
)
def test_url_must_be_normalized(url: str, connection: Connection) -> None:
    assert_rejected(connection, Repository, {"url": url}, "ck_repositories_normalized_url")


@pytest.mark.parametrize(
    ("path", "accepted"),
    [
        ("owner/name", True),
        ("owner/.github", True),
        ("owner/name.github.io", True),
        ("owner/name.git.", True),
        ("owner/namegit", True),
        ("a" * 39 + "/" + "b" * 100, True),
        ("owner/name.git", False),
        ("owner/name.git.git", False),
        ("owner/.git", False),
        ("owner/.", False),
        ("owner/..", False),
        ("owner/...", False),
        ("a" * 40 + "/name", False),
        ("owner/" + "b" * 101, False),
        ("-owner/name", False),
        ("own.er/name", False),
        ("owner/", False),
        ("/name", False),
        ("owner/name/extra", False),
    ],
)
def test_url_rules_match_the_parser(path: str, accepted: bool, connection: Connection) -> None:
    url = f"https://github.com/{path}"
    try:
        canonical = parse_repository_url(url).url == url
    except InvalidRepositoryURLError:
        canonical = False
    assert canonical is accepted

    if accepted:
        add_repository(connection, url)
    else:
        assert_rejected(connection, Repository, {"url": url}, "ck_repositories_normalized_url")


def test_commit_is_unique_within_its_repository(connection: Connection) -> None:
    first = add_repository(connection)
    second = add_repository(connection, "https://github.com/owner/other")
    add_commit(connection, first)
    add_commit(connection, first, "b" * 40)
    add_commit(connection, second)

    values = {"repository_id": first, "commit_sha": SHA}
    assert_rejected(connection, Commit, values, "uq_commits_repository_id_commit_sha")


@pytest.mark.parametrize("sha", ["", "a" * 39, "a" * 41, "A" * 40, "g" * 40, "a" * 40 + "\n"])
def test_commit_sha_must_be_complete(sha: str, connection: Connection) -> None:
    values = {"repository_id": add_repository(connection), "commit_sha": sha}
    assert_rejected(connection, Commit, values, "ck_commits_full_commit_sha")


def test_path_hash_is_unique_within_its_commit(connection: Connection) -> None:
    repository = add_repository(connection)
    first = add_commit(connection, repository)
    second = add_commit(connection, repository, "b" * 40)
    for commit in (first, second):
        connection.execute(insert(File).values(commit_id=commit, **INCLUDED))

    # The skipped file has another path text but the same hash.
    values = SKIPPED | {"commit_id": first, "path_hash": INCLUDED["path_hash"]}
    assert_rejected(connection, File, values, "uq_files_commit_id_path_hash")


def test_paths_with_the_same_text_are_told_apart(connection: Connection, commit_id: int) -> None:
    for raw in (b"\xff.png", b"\\xff.png"):
        values = SKIPPED | {"path": "\\xff.png", "path_hash": hashlib.sha256(raw).digest()}
        connection.execute(insert(File).values(commit_id=commit_id, **values))

    assert connection.execute(select(func.count()).select_from(File)).scalar_one() == 2


def test_very_long_path_is_accepted(connection: Connection, commit_id: int) -> None:
    # PostgreSQL could not index this text itself.
    values = SKIPPED | {"path": "".join(f"{number}/" for number in range(100_000))}
    connection.execute(insert(File).values(commit_id=commit_id, **values))


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ({"path": ""}, "ck_files_path_not_empty"),
        ({"path_hash": b""}, "ck_files_path_hash_length"),
        ({"path_hash": DIGEST[:31]}, "ck_files_path_hash_length"),
        ({"path_hash": DIGEST + b"a"}, "ck_files_path_hash_length"),
        ({"content_hash": DIGEST[:31]}, "ck_files_content_hash_length"),
        ({"content_hash": DIGEST + b"a"}, "ck_files_content_hash_length"),
        ({"size_bytes": -1}, "ck_files_size_not_negative"),
        ({"line_count": -1}, "ck_files_line_count_not_negative"),
        ({"language": ""}, "ck_files_language_not_empty"),
        ({"language": None}, "ck_files_included_or_skipped"),
        ({"size_bytes": None}, "ck_files_included_or_skipped"),
        ({"content_hash": None}, "ck_files_included_or_skipped"),
        ({"line_count": None}, "ck_files_included_or_skipped"),
        ({"skip_reason": "binary"}, "ck_files_included_or_skipped"),
    ],
)
def test_invalid_included_file_is_rejected(
    change: dict[str, Any], constraint: str, connection: Connection, commit_id: int
) -> None:
    values = INCLUDED | {"commit_id": commit_id} | change
    assert_rejected(connection, File, values, constraint)


@pytest.mark.parametrize(
    ("change", "constraint"),
    [
        ({"skip_reason": None}, "ck_files_included_or_skipped"),
        ({"skip_reason": "other"}, "ck_files_known_skip_reason"),
        ({"skip_reason": ""}, "ck_files_known_skip_reason"),
        ({"skip_reason": "BINARY"}, "ck_files_known_skip_reason"),
        ({"language": "python"}, "ck_files_included_or_skipped"),
        ({"size_bytes": 1}, "ck_files_included_or_skipped"),
        ({"content_hash": DIGEST}, "ck_files_included_or_skipped"),
        ({"line_count": 1}, "ck_files_included_or_skipped"),
    ],
)
def test_invalid_skipped_file_is_rejected(
    change: dict[str, Any], constraint: str, connection: Connection, commit_id: int
) -> None:
    values = SKIPPED | {"commit_id": commit_id} | change
    assert_rejected(connection, File, values, constraint)


@pytest.mark.parametrize("column", ["commit_id", "path", "path_hash"])
def test_file_identity_is_required(column: str, connection: Connection, commit_id: int) -> None:
    values = INCLUDED | {"commit_id": commit_id, column: None}

    with pytest.raises(IntegrityError, match="null value") as error, connection.begin_nested():
        connection.execute(insert(File).values(values))

    assert diagnostics(error.value).column_name == column


def test_file_needs_an_existing_commit(connection: Connection) -> None:
    values = INCLUDED | {"commit_id": 0}
    assert_rejected(connection, File, values, "fk_files_commit_id_commits")


def test_deleting_a_repository_deletes_its_commits_and_files(
    connection: Connection, commit_id: int
) -> None:
    connection.execute(insert(File).values(commit_id=commit_id, **INCLUDED))

    connection.execute(delete(Repository))

    for model in (Commit, File):
        assert connection.execute(select(func.count()).select_from(model)).scalar_one() == 0
