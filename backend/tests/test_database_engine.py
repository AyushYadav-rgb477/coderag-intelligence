"""Tests for the database connection settings."""

import socket
import time

import pytest
from pydantic import SecretStr
from sqlalchemy import make_url, text
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.database.engine import DatabaseConfigurationError, create_database_engine


def test_missing_password_gives_a_clear_error() -> None:
    with pytest.raises(DatabaseConfigurationError, match="CODERAG_DATABASE_PASSWORD"):
        create_database_engine(Settings(database_password=None))


def test_password_is_not_shown() -> None:
    password = SecretStr("p@ss/word")
    settings = Settings(database_password=password)
    engine = create_database_engine(settings)

    assert engine.url.password == password.get_secret_value()
    assert "p@ss" not in f"{settings!r} {engine!r} {engine.url}"


def test_connecting_stops_after_the_time_limit() -> None:
    # This server accepts the connection and never answers.
    with socket.create_server(("127.0.0.1", 0)) as server:
        engine = create_database_engine(
            Settings(
                database_password=SecretStr("test"),
                database_port=server.getsockname()[1],
                database_connect_timeout_seconds=2,
            )
        )
        started = time.monotonic()
        with pytest.raises(OperationalError):
            engine.connect()

    assert time.monotonic() - started < 10


def test_engine_connects_with_the_settings(server_url: str) -> None:
    url = make_url(server_url)
    assert url.host and url.port and url.database and url.username
    assert isinstance(url.password, str)
    engine = create_database_engine(
        Settings(
            database_host=url.host,
            database_port=url.port,
            database_name=url.database,
            database_user=url.username,
            database_password=SecretStr(url.password),
        )
    )

    with engine.connect() as connection:
        assert connection.execute(text("SELECT current_database()")).scalar_one() == url.database
        assert connection.dialect.server_version_info == (18, 7)
    engine.dispose()
