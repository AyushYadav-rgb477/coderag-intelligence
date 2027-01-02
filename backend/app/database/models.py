"""Tables for the files of a commit, and for its symbols and chunks.

Migrations create the tables. After a change here, add a migration; a test compares both.
"""

from collections.abc import Iterable
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.chunking.chunks import ChunkKind
from app.chunking.splitter import SplitPlace
from app.ingestion.file_filter import SkipReason
from app.parsers.report import DefinitionKind, DiagnosticCode, ModuleNameKind, ParseOutcome


def _list(values: Iterable[StrEnum]) -> str:
    """Write the values for SQL. They are names from the code and contain no quotes."""
    return ", ".join(f"'{value.value}'" for value in values)


SKIP_REASONS = _list(SkipReason)

# The same rules as parse_repository_url. The parser returns only one form of each URL, and other
# forms would let one repository be stored twice.
NORMALIZED_URL = r"""
url ~ '^https://github\.com/[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$'
AND url !~ '(/\.+|\.git)$'
"""

# Each side tests every column with IS NULL, which is never unknown. A check whose result is
# unknown would accept the row.
INCLUDED_OR_SKIPPED = """
(skip_reason IS NULL AND language IS NOT NULL AND size_bytes IS NOT NULL
    AND content_hash IS NOT NULL AND line_count IS NOT NULL)
OR (skip_reason IS NOT NULL AND language IS NULL AND size_bytes IS NULL
    AND content_hash IS NULL AND line_count IS NULL)
"""


class Base(DeclarativeBase):
    """Base class of all tables. Fixed constraint names let migrations refer to them."""

    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        }
    )


class Repository(Base):
    """A GitHub repository, identified by its normalized URL."""

    __tablename__ = "repositories"
    __table_args__ = (
        UniqueConstraint("url"),
        CheckConstraint(NORMALIZED_URL, name="normalized_url"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    url: Mapped[str] = mapped_column(Text)


class Commit(Base):
    """One commit of a repository."""

    __tablename__ = "commits"
    __table_args__ = (
        UniqueConstraint("repository_id", "commit_sha"),
        # Only so that an index can refer to both, and its commit must be one of its repository.
        UniqueConstraint("repository_id", "id"),
        CheckConstraint("commit_sha ~ '^[0-9a-f]{40}$'", name="full_commit_sha"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    repository_id: Mapped[int] = mapped_column(ForeignKey(Repository.id, ondelete="CASCADE"))
    commit_sha: Mapped[str] = mapped_column(Text)


class File(Base):
    """One file of a commit, either included or skipped.

    An included file has a language, size, content hash and line count. A skipped file has only a
    reason.
    """

    __tablename__ = "files"
    __table_args__ = (
        UniqueConstraint("commit_id", "path_hash"),
        UniqueConstraint("commit_id", "id"),  # For IndexedFile, like the one of Commit.
        CheckConstraint("path <> ''", name="path_not_empty"),
        CheckConstraint("octet_length(path_hash) = 32", name="path_hash_length"),
        CheckConstraint(f"skip_reason IN ({SKIP_REASONS})", name="known_skip_reason"),
        CheckConstraint("language <> ''", name="language_not_empty"),
        CheckConstraint("size_bytes >= 0", name="size_not_negative"),
        CheckConstraint("octet_length(content_hash) = 32", name="content_hash_length"),
        CheckConstraint("line_count >= 0", name="line_count_not_negative"),
        CheckConstraint(INCLUDED_OR_SKIPPED, name="included_or_skipped"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    commit_id: Mapped[int] = mapped_column(ForeignKey(Commit.id, ondelete="CASCADE"))
    # For display only. Paths that are not UTF-8 are escaped, so two files can have the same text.
    path: Mapped[str] = mapped_column(Text)
    # SHA-256 of the path's original bytes in Git. This identifies the file within the commit.
    path_hash: Mapped[bytes] = mapped_column(LargeBinary)
    skip_reason: Mapped[str | None] = mapped_column(Text)
    language: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    content_hash: Mapped[bytes | None] = mapped_column(LargeBinary)
    line_count: Mapped[int | None] = mapped_column(BigInteger)


def _range_checks(prefix: str = "") -> tuple[CheckConstraint, CheckConstraint]:
    """A range can be empty, but it cannot end before it starts. Lines start at 1."""
    name = prefix or "range_"
    return (
        CheckConstraint(
            f"{prefix}start_byte >= 0 AND {prefix}end_byte >= {prefix}start_byte",
            name=f"{name}bytes",
        ),
        CheckConstraint(
            f"{prefix}start_line >= 1 AND {prefix}end_line >= {prefix}start_line",
            name=f"{name}lines",
        ),
    )


def _all_or_none(prefix: str = "") -> str:
    columns = ("start_byte", "end_byte", "start_line", "end_line")
    return f"num_nulls({', '.join(prefix + column for column in columns)}) IN (0, 4)"


class RepositoryIndex(Base):
    """The commit of a repository whose symbols and chunks are stored now.

    A repository has one index or none. This row alone says which commit is indexed and that it is
    complete, also if the commit has no files. Everything below it belongs to this index and is
    deleted with it, so there are never chunks of another commit.
    """

    __tablename__ = "repository_indexes"
    __table_args__ = (
        UniqueConstraint("commit_id"),
        ForeignKeyConstraint(
            ["repository_id", "commit_id"],
            ["commits.repository_id", "commits.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("chunker_version > 0", name="chunker_version_positive"),
        CheckConstraint("target_tokens > 0", name="target_tokens_positive"),
    )

    repository_id: Mapped[int] = mapped_column(
        ForeignKey(Repository.id, ondelete="CASCADE"), primary_key=True
    )
    commit_id: Mapped[int] = mapped_column(BigInteger)
    chunker_version: Mapped[int] = mapped_column(Integer)
    target_tokens: Mapped[int] = mapped_column(Integer)


class IndexedFile(Base):
    """An included file of the indexed commit, and how its parsing went.

    There is no outcome if no parser supports the language. If parsing failed, the file has only
    chunks of the kind ``text`` and no symbols.
    """

    __tablename__ = "indexed_files"
    __table_args__ = (
        UniqueConstraint("commit_id", "file_id"),
        ForeignKeyConstraint(["commit_id"], [RepositoryIndex.commit_id], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["commit_id", "file_id"], ["files.commit_id", "files.id"], ondelete="CASCADE"
        ),
        CheckConstraint(f"parse_outcome IN ({_list(ParseOutcome)})", name="known_parse_outcome"),
        CheckConstraint(
            """
            (parse_outcome IS NULL AND diagnostic_count IS NULL)
            OR (parse_outcome IS NOT NULL AND diagnostic_count IS NOT NULL
                AND diagnostic_count >= 0
                AND (parse_outcome = 'complete') = (diagnostic_count = 0)
                AND (parse_outcome <> 'failed' OR diagnostic_count = 1))
            """,
            name="outcome_matches_diagnostics",
        ),
        CheckConstraint(
            "(parse_outcome IS NULL) = (has_statement_starts IS NULL)"
            " AND (parse_outcome <> 'failed' OR NOT has_statement_starts)",
            name="outcome_matches_statement_starts",
        ),
    )

    file_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    commit_id: Mapped[int] = mapped_column(BigInteger)
    parse_outcome: Mapped[str | None] = mapped_column(Text)
    # All problems. Only the first ones have a row in "diagnostics".
    diagnostic_count: Mapped[int | None] = mapped_column(BigInteger)
    # Whether the parser gave the places where statements start, also if there are none. Without
    # them, large code is split at lines. The places themselves are not stored.
    has_statement_starts: Mapped[bool | None] = mapped_column(Boolean)


class _PartOfFile:
    """Columns of everything that is found in a file. Positions start at 0, in source order."""

    file_id: Mapped[int] = mapped_column(
        ForeignKey(IndexedFile.file_id, ondelete="CASCADE"), primary_key=True, sort_order=-3
    )
    position: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False, sort_order=-1
    )


class _Range:
    """A part of the original bytes. See ``SourceRange``."""

    start_byte: Mapped[int] = mapped_column(BigInteger)
    end_byte: Mapped[int] = mapped_column(BigInteger)
    start_line: Mapped[int] = mapped_column(BigInteger)
    end_line: Mapped[int] = mapped_column(BigInteger)


class FileDiagnostic(_PartOfFile, Base):
    """A problem of a file. A problem of the whole file has no range."""

    __tablename__ = "diagnostics"
    __table_args__ = (
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint(f"code IN ({_list(DiagnosticCode)})", name="known_code"),
        CheckConstraint(_all_or_none(), name="complete_range"),
        *_range_checks(),
    )

    code: Mapped[str] = mapped_column(Text)
    start_byte: Mapped[int | None] = mapped_column(BigInteger)
    end_byte: Mapped[int | None] = mapped_column(BigInteger)
    start_line: Mapped[int | None] = mapped_column(BigInteger)
    end_line: Mapped[int | None] = mapped_column(BigInteger)


class FileDefinition(_PartOfFile, _Range, Base):
    """A function, method or class. See ``Definition``."""

    __tablename__ = "definitions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "parent_position"],
            ["definitions.file_id", "definitions.position"],
            ondelete="CASCADE",
        ),
        # Without it, deleting a file with many definitions reads all of them for each one.
        Index("ix_definitions_parent", "parent_position", "file_id"),
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint("parent_position < position", name="parent_before_child"),
        CheckConstraint(f"kind IN ({_list(DefinitionKind)})", name="known_kind"),
        CheckConstraint("name <> ''", name="name_not_empty"),
        CheckConstraint("qualified_name <> ''", name="qualified_name_not_empty"),
        CheckConstraint("occurrence >= 1", name="occurrence_positive"),
        CheckConstraint(_all_or_none("docstring_"), name="complete_docstring"),
        *_range_checks(),
        *_range_checks("signature_"),
        *_range_checks("docstring_"),
    )

    parent_position: Mapped[int | None] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(Text)
    is_async: Mapped[bool] = mapped_column(Boolean)
    name: Mapped[str] = mapped_column(Text)
    qualified_name: Mapped[str] = mapped_column(Text)
    occurrence: Mapped[int] = mapped_column(Integer)
    signature_start_byte: Mapped[int] = mapped_column(BigInteger)
    signature_end_byte: Mapped[int] = mapped_column(BigInteger)
    signature_start_line: Mapped[int] = mapped_column(BigInteger)
    signature_end_line: Mapped[int] = mapped_column(BigInteger)
    docstring_start_byte: Mapped[int | None] = mapped_column(BigInteger)
    docstring_end_byte: Mapped[int | None] = mapped_column(BigInteger)
    docstring_start_line: Mapped[int | None] = mapped_column(BigInteger)
    docstring_end_line: Mapped[int | None] = mapped_column(BigInteger)


class DefinitionDecorator(_Range, Base):
    """The place of one decorator of a definition."""

    __tablename__ = "definition_decorators"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "definition_position"],
            ["definitions.file_id", "definitions.position"],
            ondelete="CASCADE",
        ),
        CheckConstraint("position >= 0", name="position_not_negative"),
        *_range_checks(),
    )

    file_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, sort_order=-1
    )
    definition_position: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False, sort_order=-1
    )
    position: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False, sort_order=-1
    )


class FileImport(_PartOfFile, _Range, Base):
    """One imported name. See ``ImportedName``."""

    __tablename__ = "imports"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "parent_position"],
            ["definitions.file_id", "definitions.position"],
            ondelete="CASCADE",
        ),
        Index("ix_imports_parent", "parent_position", "file_id"),
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint("level >= 0", name="level_not_negative"),
        *_range_checks(),
    )

    parent_position: Mapped[int | None] = mapped_column(Integer)
    module: Mapped[str | None] = mapped_column(Text)
    # The number of leading dots. A file can have as many as it has bytes.
    level: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str | None] = mapped_column(Text)
    alias: Mapped[str | None] = mapped_column(Text)


class FileModuleName(_PartOfFile, _Range, Base):
    """A name outside all functions and classes. See ``ModuleName``."""

    __tablename__ = "module_names"
    __table_args__ = (
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint("name <> ''", name="name_not_empty"),
        CheckConstraint(f"kind IN ({_list(ModuleNameKind)})", name="known_kind"),
        *_range_checks(),
    )

    name: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(Text)
    conditional: Mapped[bool] = mapped_column(Boolean)


class FileChunk(_PartOfFile, Base):
    """A part of a file that is embedded as one unit. See ``Chunk``.

    The source text is not stored. ``header_path`` and ``header_symbol`` are the header that was
    really used. It is shorter than the path and the name if those are too long. Together with the
    spans and the source, it gives exactly the text of ``embedding_input_hash``.
    """

    __tablename__ = "chunks"
    __table_args__ = (
        # "file_id" is not first here and in other indexes. Without statistics, PostgreSQL could
        # otherwise check a foreign key with this index and read all rows of the file each time.
        UniqueConstraint("identity", "file_id"),
        CheckConstraint("position >= 0", name="position_not_negative"),
        CheckConstraint(f"kind IN ({_list(ChunkKind)})", name="known_kind"),
        CheckConstraint(
            "(qualified_name = '') = (kind IN ('module', 'text'))", name="name_matches_kind"
        ),
        CheckConstraint("occurrence >= 1", name="occurrence_positive"),
        CheckConstraint("part >= 1", name="part_positive"),
        CheckConstraint(f"split_place IN ({_list(SplitPlace)})", name="known_split_place"),
        CheckConstraint("(part = 1) = (split_place IS NULL)", name="split_place_matches_part"),
        CheckConstraint("header_path <> ''", name="header_path_not_empty"),
        CheckConstraint("token_count > 0", name="token_count_positive"),
        CheckConstraint("octet_length(identity) = 32", name="identity_length"),
        CheckConstraint("octet_length(content_hash) = 32", name="content_hash_length"),
        CheckConstraint(
            "octet_length(embedding_input_hash) = 32", name="embedding_input_hash_length"
        ),
    )

    kind: Mapped[str] = mapped_column(Text)
    qualified_name: Mapped[str] = mapped_column(Text)
    occurrence: Mapped[int] = mapped_column(Integer)
    part: Mapped[int] = mapped_column(Integer)
    split_place: Mapped[str | None] = mapped_column(Text)
    header_path: Mapped[str] = mapped_column(Text)
    header_symbol: Mapped[str] = mapped_column(Text)
    token_count: Mapped[int] = mapped_column(Integer)
    # The same in every commit, unlike the file ID. Later milestones refer to a chunk by this.
    identity: Mapped[bytes] = mapped_column(LargeBinary)
    content_hash: Mapped[bytes] = mapped_column(LargeBinary)
    embedding_input_hash: Mapped[bytes] = mapped_column(LargeBinary)


class _PartOfChunk:
    file_id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True, autoincrement=False, sort_order=-3
    )
    chunk_position: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False, sort_order=-2
    )
    position: Mapped[int] = mapped_column(
        Integer, primary_key=True, autoincrement=False, sort_order=-1
    )


class ChunkSpan(_PartOfChunk, _Range, Base):
    """One of the places of a chunk in the source, in order."""

    __tablename__ = "chunk_spans"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "chunk_position"],
            ["chunks.file_id", "chunks.position"],
            ondelete="CASCADE",
        ),
        CheckConstraint("position >= 0", name="position_not_negative"),
        *_range_checks(),
    )


class ChunkDefinition(_PartOfChunk, Base):
    """A definition with code in a chunk. Position 0 is the one that the chunk is about."""

    __tablename__ = "chunk_definitions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id", "chunk_position"],
            ["chunks.file_id", "chunks.position"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["file_id", "definition_position"],
            ["definitions.file_id", "definitions.position"],
            ondelete="CASCADE",
        ),
        # Also finds the chunks of a definition.
        UniqueConstraint("definition_position", "file_id", "chunk_position"),
        CheckConstraint("position >= 0", name="position_not_negative"),
    )

    definition_position: Mapped[int] = mapped_column(Integer)
