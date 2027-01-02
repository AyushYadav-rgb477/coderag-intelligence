"""The files that the current ingestion has listed."""

from sqlalchemy import Column, LargeBinary, MetaData, Table

# PostgreSQL deletes this table when the transaction ends, and other connections cannot see it. It
# is not part of the schema, so it needs no migration.
SEEN_FILES = Table(
    "seen_files",
    MetaData(),
    Column("path_hash", LargeBinary, primary_key=True),
    prefixes=["TEMPORARY"],
    postgresql_on_commit="DROP",
)
