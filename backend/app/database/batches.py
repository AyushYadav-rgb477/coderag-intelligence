"""Writing the rows of a commit in batches with limited memory."""

from collections import defaultdict
from typing import Any

from sqlalchemy import Connection, insert, select, tuple_
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

from app.database.models import (
    Base,
    ChunkDefinition,
    ChunkSpan,
    DefinitionDecorator,
    File,
    FileChunk,
    FileDefinition,
    FileDiagnostic,
    FileImport,
    FileModuleName,
    IndexedFile,
)
from app.database.seen_files import SEEN_FILES
from app.ingestion.deadline import Deadline

BATCH_ROWS = 1000

# Rows can refer only to tables before their own one.
TABLES: tuple[type[Base], ...] = (
    IndexedFile,
    FileDiagnostic,
    FileDefinition,
    DefinitionDecorator,
    FileImport,
    FileModuleName,
    FileChunk,
    ChunkSpan,
    ChunkDefinition,
)

# Columns whose text comes from the repository. All others have a small fixed size.
TEXT_COLUMNS = (
    "path",
    "name",
    "qualified_name",
    "module",
    "alias",
    "header_path",
    "header_symbol",
)

type Row = dict[str, Any]


class BatchWriter:
    """Collects rows of all tables and writes them together.

    A batch has at most ``BATCH_ROWS`` rows in total, and at most ``max_bytes`` of text from the
    repository. A single row with more text gets its own batch. The rows of one file can be in
    several batches.

    Add a file first, and then its other rows. Each row must come after the ones that it refers to.
    Call ``flush`` at the end.
    """

    def __init__(
        self, connection: Connection, commit_id: int, max_bytes: int, deadline: Deadline
    ) -> None:
        self._connection = connection
        self._commit_id = commit_id
        self._max_bytes = max_bytes
        self._deadline = deadline
        self._files: list[Row] = []
        self._rows: defaultdict[type[Base], list[Row]] = defaultdict(list)
        self._row_count = 0
        self._bytes = 0
        # The hash of the path of the last file, and its ID as soon as it is stored.
        self._path_hash = b""
        self._file_id: int | None = None

    def add_file(self, row: Row) -> None:
        self._make_room(row)
        self._files.append(row)
        self._path_hash = row["path_hash"]
        self._file_id = None

    def add(self, table: type[Base], row: Row) -> None:
        """Add a row that belongs to the last file."""
        self._make_room(row)
        # The file may not be stored yet. Then flush replaces its hash by its ID.
        row["file_id"] = self._path_hash if self._file_id is None else self._file_id
        self._rows[table].append(row)

    def flush(self) -> None:
        """Write everything that was added.

        Raises:
            IndexingTimeoutError: No time is left.
        """
        if self._row_count == 0:
            return
        self._deadline.check()
        ids: dict[bytes, int] = {}
        if self._files:
            self._store_files()
            ids = self._stored_ids()
            self._file_id = ids.get(self._path_hash)
        for table in TABLES:
            if rows := self._rows[table]:
                for row in rows:
                    if isinstance(row["file_id"], bytes):
                        row["file_id"] = ids[row["file_id"]]
                self._connection.execute(insert(table), rows)
        self._files = []
        self._rows.clear()
        self._row_count = self._bytes = 0

    def _make_room(self, row: Row) -> None:
        size = sum(len(row[name].encode()) for name in TEXT_COLUMNS if row.get(name))
        if self._row_count and (
            self._row_count == BATCH_ROWS or self._bytes + size > self._max_bytes
        ):
            self.flush()
        self._row_count += 1
        self._bytes += size

    def _stored_ids(self) -> dict[bytes, int]:
        """Find the IDs of the files in this batch that other rows refer to."""
        hashes = [row["path_hash"] for row in self._files if row["skip_reason"] is None]
        if not hashes:
            return {}
        statement = select(File.path_hash, File.id).where(
            File.commit_id == self._commit_id, File.path_hash.in_(hashes)
        )
        return {path_hash: id_ for path_hash, id_ in self._connection.execute(statement)}

    def _store_files(self) -> None:
        """Insert new files and update changed ones."""
        # This also rejects a repeated path. The next statement alone would overwrite the first one.
        seen = [{"path_hash": row["path_hash"]} for row in self._files]
        self._connection.execute(insert(SEEN_FILES), seen)

        statement = postgresql_insert(File)
        changes = {
            column.name: statement.excluded[column.name]
            for column in File.__table__.columns
            if column.name not in ("id", "commit_id", "path_hash")
        }
        stored = tuple_(*(File.__table__.columns[name] for name in changes))
        self._connection.execute(
            statement.on_conflict_do_update(
                index_elements=[File.commit_id, File.path_hash],
                set_=changes,
                # Do not write unchanged rows again, because PostgreSQL would store a new copy of
                # each.
                where=stored.is_distinct_from(tuple_(*changes.values())),
            ),
            self._files,
        )
