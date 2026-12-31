"""Safe access to the databases that tests create."""

from sqlalchemy import Engine, create_engine, make_url

CONNECT_ARGUMENTS = {"connect_timeout": 5}


def open_test_database(server_url: str, name: str) -> Engine:
    """Return an engine for one database on the test server."""
    return create_engine(make_url(server_url).set(database=name), connect_args=CONNECT_ARGUMENTS)
