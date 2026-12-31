"""Safe access to the databases that tests create."""

from collections.abc import Callable
from pathlib import Path

from alembic.config import Config
from sqlalchemy import URL, Engine, create_engine, func, make_url, select

BACKEND = Path(__file__).resolve().parents[1]
CONNECT_ARGUMENTS = {"connect_timeout": 5}


def parse_server_url(server_url: str) -> URL:
    """Parse the address of the test server.

    Parameters are rejected, because the driver receives them after the other parts. ``dbname``
    replaces the database name, for example.
    """
    url = make_url(server_url)
    if url.query:
        raise ValueError("The address of the test server must not have parameters after '?'.")
    return url


def open_test_database(server_url: str, name: str) -> Engine:
    """Return an engine for one database on the test server.

    The server confirms the database name before the engine is returned, so the caller cannot
    change another database by mistake.
    """
    url = parse_server_url(server_url).set(database=name)
    engine = create_engine(url, connect_args=CONNECT_ARGUMENTS)
    try:
        with engine.connect() as connection:
            actual = connection.execute(select(func.current_database())).scalar_one()
        if actual != name:
            raise RuntimeError(f"The connected database {actual!r} is not the test database.")
    except BaseException:
        engine.dispose()
        raise
    return engine


def migrate(engine: Engine, action: Callable[..., object], *arguments: str) -> None:
    config = Config(toml_file=BACKEND / "pyproject.toml")
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        action(config, *arguments)
