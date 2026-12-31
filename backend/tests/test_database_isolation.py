"""Tests that database tests can only change databases they created. They change nothing."""

import database_helpers
import pytest
from database_helpers import open_test_database
from sqlalchemy import Engine, create_engine

ADDRESS = "postgresql+psycopg://postgres:test@127.0.0.1:1/postgres"


@pytest.mark.parametrize(
    "query",
    [
        "dbname=development",
        "sslmode=disable&dbname=development",
        "conninfo=dbname%3Ddevelopment",
        "service=development",
        "host=other.example",
        "options=-csearch_path%3Dother",
    ],
)
def test_address_with_parameters_is_rejected(query: str) -> None:
    # SQLAlchemy lets the parameter "dbname" replace the database name of the address.
    with pytest.raises(ValueError, match="must not have parameters"):
        open_test_database(f"{ADDRESS}?{query}", "coderag_test_1")


def test_connection_to_another_database_is_rejected(
    server_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def ignore_the_name(*_: object, **__: object) -> Engine:
        return create_engine(server_url)

    monkeypatch.setattr(database_helpers, "create_engine", ignore_the_name)

    with pytest.raises(RuntimeError, match="is not the test database"):
        open_test_database(server_url, "coderag_test_1")
