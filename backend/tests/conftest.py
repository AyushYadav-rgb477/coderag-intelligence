"""Shared fixtures for tests that need PostgreSQL.

Tests never use the application's database settings. They read ``CODERAG_TEST_DATABASE_URL`` and
create their own databases with random names on that server.
"""

import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from database_helpers import CONNECT_ARGUMENTS, migrate, open_test_database, parse_server_url
from git_helpers import commit_file, git
from ingestion_helpers import URL
from local_ingestion import fetch_from
from pydantic import SecretStr
from sqlalchemy import Engine, create_engine, text

from app.config import Settings
from app.database.engine import create_database_engine
from app.ingestion import pipeline
from app.ingestion.pipeline import IngestionResult, ingest_repository
from app.ingestion.repository_storage import RepositoryStorage
from app.ingestion.repository_url import parse_repository_url

TEST_URL_VARIABLE = "CODERAG_TEST_DATABASE_URL"


@pytest.fixture(scope="session")
def server_url() -> str:
    """The URL of the test server.

    Tests are skipped only when the variable is missing outside CI. A server that is configured but
    cannot be used makes them fail.
    """
    url = os.environ.get(TEST_URL_VARIABLE)
    if not url:
        message = f"{TEST_URL_VARIABLE} is not set. See the README."
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    parse_server_url(url)  # Reject an unsafe address before the first connection.
    return url


@pytest.fixture(scope="session")
def new_database(server_url: str) -> Iterator[Callable[[], Engine]]:
    """Return a function that creates an empty database. All of them are dropped at the end."""
    server = create_engine(server_url, isolation_level="AUTOCOMMIT", connect_args=CONNECT_ARGUMENTS)
    names: list[str] = []
    engines: list[Engine] = []

    def create() -> Engine:
        name = f"coderag_test_{secrets.token_hex(8)}"
        with server.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        names.append(name)
        engine = open_test_database(server_url, name)
        engines.append(engine)
        return engine

    yield create

    for engine in engines:
        engine.dispose()
    with server.connect() as connection:
        for name in names:
            connection.execute(text(f'DROP DATABASE "{name}"'))
    server.dispose()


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
