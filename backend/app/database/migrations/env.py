"""Alembic runs this file for every migration command."""

from alembic import context
from sqlalchemy import Connection

from app.config import Settings
from app.database.engine import create_database_engine
from app.database.models import Base


def run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Printing SQL with --sql is not supported.")

# Tests pass their own connection, so they never use the development database.
test_connection: Connection | None = context.config.attributes.get("connection")
if test_connection is not None:
    run_migrations(test_connection)
else:
    engine = create_database_engine(Settings())
    with engine.connect() as new_connection:
        run_migrations(new_connection)
    engine.dispose()
