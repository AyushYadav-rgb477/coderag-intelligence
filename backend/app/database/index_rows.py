"""The rows for the symbols, chunks and diagnostics of one file."""

from collections.abc import Iterator

from app.chunking.chunks import Chunk
from app.database.batches import Row
from app.database.models import (
    Base,
    ChunkDefinition,
    ChunkSpan,
    DefinitionDecorator,
    FileChunk,
    FileDefinition,
    FileDiagnostic,
    FileImport,
    FileModuleName,
    IndexedFile,
)
from app.ingestion.file_processing import ProcessedFile
from app.parsers.report import ParseReport, SourceRange

type TableRow = tuple[type[Base], Row]


def index_rows(commit_id: int, processed: ProcessedFile) -> Iterator[TableRow]:
    """Yield every row of a file, each after the ones that it refers to. ``file_id`` is missing."""
    report = processed.report
    yield (
        IndexedFile,
        {
            "commit_id": commit_id,
            "parse_outcome": None if report is None else report.outcome.value,
            "diagnostic_count": None if report is None else report.diagnostic_count,
            "has_statement_starts": None if report is None else report.statement_starts is not None,
        },
    )
    if report is not None:
        yield from _report_rows(report)
    for position, chunk in enumerate(processed.chunks):
        yield from _chunk_rows(position, chunk)


def _report_rows(report: ParseReport) -> Iterator[TableRow]:
    for position, problem in enumerate(report.diagnostics):
        row = {"position": position, "code": problem.code.value}
        yield FileDiagnostic, row | _range(problem.range)
    for position, item in enumerate(report.definitions):
        yield (
            FileDefinition,
            {
                "position": position,
                "parent_position": item.parent,
                "kind": item.kind.value,
                "is_async": item.is_async,
                "name": item.name,
                "qualified_name": item.qualified_name,
                "occurrence": item.occurrence,
            }
            | _range(item.range)
            | _range(item.signature, "signature_")
            | _range(item.docstring, "docstring_"),
        )
        for number, decorator in enumerate(item.decorators):
            row = {"definition_position": position, "position": number}
            yield DefinitionDecorator, row | _range(decorator)
    for position, imported in enumerate(report.imports):
        yield (
            FileImport,
            {
                "position": position,
                "parent_position": imported.parent,
                "module": imported.module,
                "level": imported.level,
                "name": imported.name,
                "alias": imported.alias,
            }
            | _range(imported.range),
        )
    for position, name in enumerate(report.module_names):
        yield (
            FileModuleName,
            {
                "position": position,
                "name": name.name,
                "kind": name.kind.value,
                "conditional": name.conditional,
            }
            | _range(name.range),
        )


def _chunk_rows(position: int, chunk: Chunk) -> Iterator[TableRow]:
    yield (
        FileChunk,
        {
            "position": position,
            "kind": chunk.kind.value,
            "qualified_name": chunk.qualified_name,
            "occurrence": chunk.occurrence,
            "part": chunk.part,
            "split_place": None if chunk.split_place is None else chunk.split_place.value,
            "header_path": chunk.header.path,
            "header_symbol": chunk.header.symbol,
            "token_count": chunk.token_count,
            "identity": bytes.fromhex(chunk.identity),
            "content_hash": bytes.fromhex(chunk.content_hash),
            "embedding_input_hash": bytes.fromhex(chunk.embedding_input_hash),
        },
    )
    for number, span in enumerate(chunk.spans):
        yield ChunkSpan, {"chunk_position": position, "position": number} | _range(span)
    for number, definition in enumerate(chunk.definitions):
        yield (
            ChunkDefinition,
            {
                "chunk_position": position,
                "position": number,
                "definition_position": definition,
            },
        )


def _range(value: SourceRange | None, prefix: str = "") -> Row:
    return {
        f"{prefix}{name}": None if value is None else getattr(value, name)
        for name in SourceRange.model_fields
    }
