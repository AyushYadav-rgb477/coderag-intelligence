"""Shared fixtures for tests that need PostgreSQL.

Tests never use the application's database settings. They read ``CODERAG_TEST_DATABASE_URL`` and
create their own databases with random names on that server.
"""

import os
import secrets
from collections.abc import Callable, Iterator

import pytest
from database_helpers import CONNECT_ARGUMENTS, open_test_database, parse_server_url
from sqlalchemy import Engine, create_engine, text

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
