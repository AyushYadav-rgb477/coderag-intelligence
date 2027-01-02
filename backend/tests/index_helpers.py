"""Reading the index of a repository back from the database."""

from dataclasses import dataclass
from typing import Any, NamedTuple

from sqlalchemy import Connection, Engine, select

from app.chunking.chunks import Chunk, ChunkKind, FileVersion
from app.chunking.header import Header
from app.chunking.splitter import SplitPlace
from app.database.models import (
    Base,
    ChunkDefinition,
    ChunkSpan,
    Commit,
    DefinitionDecorator,
    File,
    FileChunk,
    FileDefinition,
    FileDiagnostic,
    FileImport,
    FileModuleName,
    IndexedFile,
    Repository,
    RepositoryIndex,
)
from app.ingestion.repository_url import RepositoryURL
from app.parsers.report import (
    Definition,
    DefinitionKind,
    Diagnostic,
    DiagnosticCode,
    ImportedName,
    ModuleName,
    ModuleNameKind,
    ParseOutcome,
    ParseReport,
    SourceRange,
)

INDEX_TABLES: tuple[type[Base], ...] = (
    RepositoryIndex,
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


class StoredFile(NamedTuple):
    """Everything about a file in the index, built again from its rows."""

    report: ParseReport | None  # Without the places of statements, which are not stored.
    has_statement_starts: bool | None
    chunks: tuple[Chunk, ...]


@dataclass
class StoredIndex:
    commit_sha: str
    chunker_version: int
    target_tokens: int
    files: dict[str, StoredFile]


def contents(engine: Engine) -> dict[str, list[tuple[Any, ...]]]:
    """Every row of every index table, in the order of its key."""
    with engine.connect() as connection:
        return {
            table.__tablename__: [
                tuple(row)
                for row in connection.execute(
                    select(table.__table__).order_by(*table.__table__.primary_key)
                )
            ]
            for table in INDEX_TABLES
        }


def read_index(engine: Engine, repository: RepositoryURL) -> StoredIndex | None:
    with engine.connect() as connection:
        found = connection.execute(
            select(
                RepositoryIndex.commit_id,
                Commit.commit_sha,
                RepositoryIndex.chunker_version,
                RepositoryIndex.target_tokens,
            )
            .join(Commit, Commit.id == RepositoryIndex.commit_id)
            .join(Repository, Repository.id == RepositoryIndex.repository_id)
            .where(Repository.url == repository.url)
        ).one_or_none()
        if found is None:
            return None
        commit_id, commit_sha, version, target = found
        files = connection.execute(
            select(
                File.path,
                IndexedFile.file_id,
                IndexedFile.parse_outcome,
                IndexedFile.diagnostic_count,
                IndexedFile.has_statement_starts,
            )
            .join(File, File.id == IndexedFile.file_id)
            .where(IndexedFile.commit_id == commit_id)
        ).all()
        return StoredIndex(
            commit_sha,
            version,
            target,
            {
                path: StoredFile(
                    None
                    if outcome is None or count is None
                    else _report(connection, file_id, outcome, count),
                    has_starts,
                    _chunks(connection, file_id, FileVersion(repository, path, commit_sha)),
                )
                for path, file_id, outcome, count, has_starts in files
            },
        )


def _rows(connection: Connection, table: type[Base], file_id: int) -> list[Any]:
    columns = table.__table__.columns
    statement = select(table.__table__).where(columns["file_id"] == file_id)
    return list(connection.execute(statement.order_by(*table.__table__.primary_key)))


def _range(row: Any, prefix: str = "") -> SourceRange | None:
    values = {name: getattr(row, prefix + name) for name in SourceRange.model_fields}
    return None if values["start_byte"] is None else SourceRange(**values)


def _full_range(row: Any, prefix: str = "") -> SourceRange:
    result = _range(row, prefix)
    assert result is not None
    return result


def _report(connection: Connection, file_id: int, outcome: str, count: int) -> ParseReport:
    decorators = _rows(connection, DefinitionDecorator, file_id)
    return ParseReport(
        outcome=ParseOutcome(outcome),
        diagnostic_count=count,
        diagnostics=tuple(
            Diagnostic(code=DiagnosticCode(row.code), range=_range(row))
            for row in _rows(connection, FileDiagnostic, file_id)
        ),
        definitions=tuple(
            Definition(
                kind=DefinitionKind(row.kind),
                is_async=row.is_async,
                name=row.name,
                qualified_name=row.qualified_name,
                occurrence=row.occurrence,
                parent=row.parent_position,
                range=_full_range(row),
                signature=_full_range(row, "signature_"),
                docstring=_range(row, "docstring_"),
                decorators=tuple(
                    _full_range(item)
                    for item in decorators
                    if item.definition_position == row.position
                ),
            )
            for row in _rows(connection, FileDefinition, file_id)
        ),
        imports=tuple(
            ImportedName(
                module=row.module,
                level=row.level,
                name=row.name,
                alias=row.alias,
                parent=row.parent_position,
                range=_full_range(row),
            )
            for row in _rows(connection, FileImport, file_id)
        ),
        module_names=tuple(
            ModuleName(
                name=row.name,
                kind=ModuleNameKind(row.kind),
                conditional=row.conditional,
                range=_full_range(row),
            )
            for row in _rows(connection, FileModuleName, file_id)
        ),
    )


def _chunks(connection: Connection, file_id: int, file: FileVersion) -> tuple[Chunk, ...]:
    spans = _rows(connection, ChunkSpan, file_id)
    definitions = _rows(connection, ChunkDefinition, file_id)
    return tuple(
        Chunk(
            file=file,
            kind=ChunkKind(row.kind),
            qualified_name=row.qualified_name,
            occurrence=row.occurrence,
            part=row.part,
            split_place=None if row.split_place is None else SplitPlace(row.split_place),
            header=Header(row.header_path, row.header_symbol),
            token_count=row.token_count,
            identity=row.identity.hex(),
            content_hash=row.content_hash.hex(),
            embedding_input_hash=row.embedding_input_hash.hex(),
            spans=tuple(_full_range(span) for span in spans if span.chunk_position == row.position),
            definitions=tuple(
                item.definition_position
                for item in definitions
                if item.chunk_position == row.position
            ),
        )
        for row in _rows(connection, FileChunk, file_id)
    )
