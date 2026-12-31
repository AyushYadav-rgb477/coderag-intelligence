"""Connections to PostgreSQL."""

from sqlalchemy import URL, Engine, create_engine

from app.config import Settings


class DatabaseConfigurationError(Exception):
    """The database settings are incomplete."""


def create_database_engine(settings: Settings) -> Engine:
    """Create an engine from the settings. It connects when it is first used.

    Raises:
        DatabaseConfigurationError: No password is set.
    """
    if settings.database_password is None:
        raise DatabaseConfigurationError(
            "Set CODERAG_DATABASE_PASSWORD in the .env file or the environment."
        )
    url = URL.create(
        "postgresql+psycopg",
        username=settings.database_user,
        password=settings.database_password.get_secret_value(),
        host=settings.database_host,
        port=settings.database_port,
        database=settings.database_name,
    )
    return create_engine(
        url,
        connect_args={"connect_timeout": settings.database_connect_timeout_seconds},
        # Also limit the wait for a free connection when all of them are in use.
        pool_timeout=settings.database_connect_timeout_seconds,
        # Error messages would otherwise repeat values from untrusted repositories.
        hide_parameters=True,
    )
