"""Create the tables for the index of a repository: its symbols and chunks."""

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    # New foreign keys refer to these pairs of columns.
    op.create_unique_constraint(
        op.f("uq_commits_repository_id_id"), "commits", ["repository_id", "id"]
    )
    op.create_unique_constraint(op.f("uq_files_commit_id_id"), "files", ["commit_id", "id"])
    op.create_table(
        "repository_indexes",
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("commit_id", sa.BigInteger(), nullable=False),
        sa.Column("chunker_version", sa.Integer(), nullable=False),
        sa.Column("target_tokens", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "chunker_version > 0", name=op.f("ck_repository_indexes_chunker_version_positive")
        ),
        sa.CheckConstraint(
            "target_tokens > 0", name=op.f("ck_repository_indexes_target_tokens_positive")
        ),
        sa.ForeignKeyConstraint(
            ["repository_id", "commit_id"],
            ["commits.repository_id", "commits.id"],
            name=op.f("fk_repository_indexes_repository_id_commits"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_repository_indexes_repository_id_repositories"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("repository_id", name=op.f("pk_repository_indexes")),
        sa.UniqueConstraint("commit_id", name=op.f("uq_repository_indexes_commit_id")),
    )
    op.create_table(
        "indexed_files",
        sa.Column("file_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("commit_id", sa.BigInteger(), nullable=False),
        sa.Column("parse_outcome", sa.Text(), nullable=True),
        sa.Column("diagnostic_count", sa.BigInteger(), nullable=True),
        sa.Column("has_statement_starts", sa.Boolean(), nullable=True),
        sa.CheckConstraint(
            "(parse_outcome IS NULL) = (has_statement_starts IS NULL)"
            " AND (parse_outcome <> 'failed' OR NOT has_statement_starts)",
            name=op.f("ck_indexed_files_outcome_matches_statement_starts"),
        ),
        sa.CheckConstraint(
            """
            (parse_outcome IS NULL AND diagnostic_count IS NULL) OR (parse_outcome IS NOT
            NULL AND diagnostic_count IS NOT NULL AND diagnostic_count >= 0 AND
            (parse_outcome = 'complete') = (diagnostic_count = 0) AND (parse_outcome <>
            'failed' OR diagnostic_count = 1))
            """,
            name=op.f("ck_indexed_files_outcome_matches_diagnostics"),
        ),
        sa.CheckConstraint(
            "parse_outcome IN ('complete', 'partial', 'failed')",
            name=op.f("ck_indexed_files_known_parse_outcome"),
        ),
        sa.ForeignKeyConstraint(
            ["commit_id", "file_id"],
            ["files.commit_id", "files.id"],
            name=op.f("fk_indexed_files_commit_id_files"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["commit_id"],
            ["repository_indexes.commit_id"],
            name=op.f("fk_indexed_files_commit_id_repository_indexes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("file_id", name=op.f("pk_indexed_files")),
        sa.UniqueConstraint(
            "commit_id", "file_id", name=op.f("uq_indexed_files_commit_id_file_id")
        ),
    )
    op.create_table(
        "chunks",
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("qualified_name", sa.Text(), nullable=False),
        sa.Column("occurrence", sa.Integer(), nullable=False),
        sa.Column("part", sa.Integer(), nullable=False),
        sa.Column("split_place", sa.Text(), nullable=True),
        sa.Column("header_path", sa.Text(), nullable=False),
        sa.Column("header_symbol", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("identity", sa.LargeBinary(), nullable=False),
        sa.Column("content_hash", sa.LargeBinary(), nullable=False),
        sa.Column("embedding_input_hash", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint(
            "(qualified_name = '') = (kind IN ('module', 'text'))",
            name=op.f("ck_chunks_name_matches_kind"),
        ),
        sa.CheckConstraint("header_path <> ''", name=op.f("ck_chunks_header_path_not_empty")),
        sa.CheckConstraint(
            "kind IN ('function', 'method', 'class', 'module', 'text')",
            name=op.f("ck_chunks_known_kind"),
        ),
        sa.CheckConstraint(
            "split_place IN ('statement', 'line', 'inside_line')",
            name=op.f("ck_chunks_known_split_place"),
        ),
        sa.CheckConstraint(
            "(part = 1) = (split_place IS NULL)", name=op.f("ck_chunks_split_place_matches_part")
        ),
        sa.CheckConstraint("occurrence >= 1", name=op.f("ck_chunks_occurrence_positive")),
        sa.CheckConstraint(
            "octet_length(content_hash) = 32", name=op.f("ck_chunks_content_hash_length")
        ),
        sa.CheckConstraint(
            "octet_length(embedding_input_hash) = 32",
            name=op.f("ck_chunks_embedding_input_hash_length"),
        ),
        sa.CheckConstraint("octet_length(identity) = 32", name=op.f("ck_chunks_identity_length")),
        sa.CheckConstraint("part >= 1", name=op.f("ck_chunks_part_positive")),
        sa.CheckConstraint("position >= 0", name=op.f("ck_chunks_position_not_negative")),
        sa.CheckConstraint("token_count > 0", name=op.f("ck_chunks_token_count_positive")),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["indexed_files.file_id"],
            name=op.f("fk_chunks_file_id_indexed_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("file_id", "position", name=op.f("pk_chunks")),
        sa.UniqueConstraint("identity", "file_id", name=op.f("uq_chunks_identity_file_id")),
    )
    op.create_table(
        "definitions",
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("parent_position", sa.Integer(), nullable=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("is_async", sa.Boolean(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("qualified_name", sa.Text(), nullable=False),
        sa.Column("occurrence", sa.Integer(), nullable=False),
        sa.Column("signature_start_byte", sa.BigInteger(), nullable=False),
        sa.Column("signature_end_byte", sa.BigInteger(), nullable=False),
        sa.Column("signature_start_line", sa.BigInteger(), nullable=False),
        sa.Column("signature_end_line", sa.BigInteger(), nullable=False),
        sa.Column("docstring_start_byte", sa.BigInteger(), nullable=True),
        sa.Column("docstring_end_byte", sa.BigInteger(), nullable=True),
        sa.Column("docstring_start_line", sa.BigInteger(), nullable=True),
        sa.Column("docstring_end_line", sa.BigInteger(), nullable=True),
        sa.Column("start_byte", sa.BigInteger(), nullable=False),
        sa.Column("end_byte", sa.BigInteger(), nullable=False),
        sa.Column("start_line", sa.BigInteger(), nullable=False),
        sa.Column("end_line", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            """
            kind IN ('function', 'class', 'method', 'class_method', 'static_method',
            'property_getter', 'property_setter', 'property_deleter')
            """,
            name=op.f("ck_definitions_known_kind"),
        ),
        sa.CheckConstraint("name <> ''", name=op.f("ck_definitions_name_not_empty")),
        sa.CheckConstraint(
            "qualified_name <> ''", name=op.f("ck_definitions_qualified_name_not_empty")
        ),
        sa.CheckConstraint(
            "docstring_start_byte >= 0 AND docstring_end_byte >= docstring_start_byte",
            name=op.f("ck_definitions_docstring_bytes"),
        ),
        sa.CheckConstraint(
            "docstring_start_line >= 1 AND docstring_end_line >= docstring_start_line",
            name=op.f("ck_definitions_docstring_lines"),
        ),
        sa.CheckConstraint(
            """
            num_nulls(docstring_start_byte, docstring_end_byte, docstring_start_line,
            docstring_end_line) IN (0, 4)
            """,
            name=op.f("ck_definitions_complete_docstring"),
        ),
        sa.CheckConstraint("occurrence >= 1", name=op.f("ck_definitions_occurrence_positive")),
        sa.CheckConstraint(
            "parent_position < position", name=op.f("ck_definitions_parent_before_child")
        ),
        sa.CheckConstraint("position >= 0", name=op.f("ck_definitions_position_not_negative")),
        sa.CheckConstraint(
            "signature_start_byte >= 0 AND signature_end_byte >= signature_start_byte",
            name=op.f("ck_definitions_signature_bytes"),
        ),
        sa.CheckConstraint(
            "signature_start_line >= 1 AND signature_end_line >= signature_start_line",
            name=op.f("ck_definitions_signature_lines"),
        ),
        sa.CheckConstraint(
            "start_byte >= 0 AND end_byte >= start_byte", name=op.f("ck_definitions_range_bytes")
        ),
        sa.CheckConstraint(
            "start_line >= 1 AND end_line >= start_line", name=op.f("ck_definitions_range_lines")
        ),
        sa.ForeignKeyConstraint(
            ["file_id", "parent_position"],
            ["definitions.file_id", "definitions.position"],
            name=op.f("fk_definitions_file_id_definitions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["indexed_files.file_id"],
            name=op.f("fk_definitions_file_id_indexed_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("file_id", "position", name=op.f("pk_definitions")),
    )
    op.create_index(
        "ix_definitions_parent", "definitions", ["parent_position", "file_id"], unique=False
    )
    op.create_table(
        "diagnostics",
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("start_byte", sa.BigInteger(), nullable=True),
        sa.Column("end_byte", sa.BigInteger(), nullable=True),
        sa.Column("start_line", sa.BigInteger(), nullable=True),
        sa.Column("end_line", sa.BigInteger(), nullable=True),
        sa.CheckConstraint(
            """
            code IN ('syntax_error', 'missing_token', 'timeout', 'parser_crashed',
            'invalid_response', 'too_many_symbols', 'name_too_long', 'response_too_large')
            """,
            name=op.f("ck_diagnostics_known_code"),
        ),
        sa.CheckConstraint(
            "num_nulls(start_byte, end_byte, start_line, end_line) IN (0, 4)",
            name=op.f("ck_diagnostics_complete_range"),
        ),
        sa.CheckConstraint("position >= 0", name=op.f("ck_diagnostics_position_not_negative")),
        sa.CheckConstraint(
            "start_byte >= 0 AND end_byte >= start_byte", name=op.f("ck_diagnostics_range_bytes")
        ),
        sa.CheckConstraint(
            "start_line >= 1 AND end_line >= start_line", name=op.f("ck_diagnostics_range_lines")
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["indexed_files.file_id"],
            name=op.f("fk_diagnostics_file_id_indexed_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("file_id", "position", name=op.f("pk_diagnostics")),
    )
    op.create_table(
        "module_names",
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("conditional", sa.Boolean(), nullable=False),
        sa.Column("start_byte", sa.BigInteger(), nullable=False),
        sa.Column("end_byte", sa.BigInteger(), nullable=False),
        sa.Column("start_line", sa.BigInteger(), nullable=False),
        sa.Column("end_line", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('assignment', 'annotation', 'type_alias')",
            name=op.f("ck_module_names_known_kind"),
        ),
        sa.CheckConstraint("name <> ''", name=op.f("ck_module_names_name_not_empty")),
        sa.CheckConstraint("position >= 0", name=op.f("ck_module_names_position_not_negative")),
        sa.CheckConstraint(
            "start_byte >= 0 AND end_byte >= start_byte", name=op.f("ck_module_names_range_bytes")
        ),
        sa.CheckConstraint(
            "start_line >= 1 AND end_line >= start_line", name=op.f("ck_module_names_range_lines")
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["indexed_files.file_id"],
            name=op.f("fk_module_names_file_id_indexed_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("file_id", "position", name=op.f("pk_module_names")),
    )
    op.create_table(
        "chunk_definitions",
        sa.Column("file_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("chunk_position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("definition_position", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_chunk_definitions_position_not_negative")
        ),
        sa.ForeignKeyConstraint(
            ["file_id", "chunk_position"],
            ["chunks.file_id", "chunks.position"],
            name=op.f("fk_chunk_definitions_file_id_chunks"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["file_id", "definition_position"],
            ["definitions.file_id", "definitions.position"],
            name=op.f("fk_chunk_definitions_file_id_definitions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "file_id", "chunk_position", "position", name=op.f("pk_chunk_definitions")
        ),
        sa.UniqueConstraint(
            "definition_position",
            "file_id",
            "chunk_position",
            name=op.f("uq_chunk_definitions_definition_position_file_id_chunk_position"),
        ),
    )
    op.create_table(
        "chunk_spans",
        sa.Column("file_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("chunk_position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("start_byte", sa.BigInteger(), nullable=False),
        sa.Column("end_byte", sa.BigInteger(), nullable=False),
        sa.Column("start_line", sa.BigInteger(), nullable=False),
        sa.Column("end_line", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("position >= 0", name=op.f("ck_chunk_spans_position_not_negative")),
        sa.CheckConstraint(
            "start_byte >= 0 AND end_byte >= start_byte", name=op.f("ck_chunk_spans_range_bytes")
        ),
        sa.CheckConstraint(
            "start_line >= 1 AND end_line >= start_line", name=op.f("ck_chunk_spans_range_lines")
        ),
        sa.ForeignKeyConstraint(
            ["file_id", "chunk_position"],
            ["chunks.file_id", "chunks.position"],
            name=op.f("fk_chunk_spans_file_id_chunks"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "file_id", "chunk_position", "position", name=op.f("pk_chunk_spans")
        ),
    )
    op.create_table(
        "definition_decorators",
        sa.Column("file_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("definition_position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("start_byte", sa.BigInteger(), nullable=False),
        sa.Column("end_byte", sa.BigInteger(), nullable=False),
        sa.Column("start_line", sa.BigInteger(), nullable=False),
        sa.Column("end_line", sa.BigInteger(), nullable=False),
        sa.CheckConstraint(
            "position >= 0", name=op.f("ck_definition_decorators_position_not_negative")
        ),
        sa.CheckConstraint(
            "start_byte >= 0 AND end_byte >= start_byte",
            name=op.f("ck_definition_decorators_range_bytes"),
        ),
        sa.CheckConstraint(
            "start_line >= 1 AND end_line >= start_line",
            name=op.f("ck_definition_decorators_range_lines"),
        ),
        sa.ForeignKeyConstraint(
            ["file_id", "definition_position"],
            ["definitions.file_id", "definitions.position"],
            name=op.f("fk_definition_decorators_file_id_definitions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "file_id", "definition_position", "position", name=op.f("pk_definition_decorators")
        ),
    )
    op.create_table(
        "imports",
        sa.Column("file_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("parent_position", sa.Integer(), nullable=True),
        sa.Column("module", sa.Text(), nullable=True),
        sa.Column("level", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("alias", sa.Text(), nullable=True),
        sa.Column("start_byte", sa.BigInteger(), nullable=False),
        sa.Column("end_byte", sa.BigInteger(), nullable=False),
        sa.Column("start_line", sa.BigInteger(), nullable=False),
        sa.Column("end_line", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("level >= 0", name=op.f("ck_imports_level_not_negative")),
        sa.CheckConstraint("position >= 0", name=op.f("ck_imports_position_not_negative")),
        sa.CheckConstraint(
            "start_byte >= 0 AND end_byte >= start_byte", name=op.f("ck_imports_range_bytes")
        ),
        sa.CheckConstraint(
            "start_line >= 1 AND end_line >= start_line", name=op.f("ck_imports_range_lines")
        ),
        sa.ForeignKeyConstraint(
            ["file_id", "parent_position"],
            ["definitions.file_id", "definitions.position"],
            name=op.f("fk_imports_file_id_definitions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["file_id"],
            ["indexed_files.file_id"],
            name=op.f("fk_imports_file_id_indexed_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("file_id", "position", name=op.f("pk_imports")),
    )
    op.create_index("ix_imports_parent", "imports", ["parent_position", "file_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_imports_parent", table_name="imports")
    op.drop_table("imports")
    op.drop_table("definition_decorators")
    op.drop_table("chunk_spans")
    op.drop_table("chunk_definitions")
    op.drop_table("module_names")
    op.drop_table("diagnostics")
    op.drop_index("ix_definitions_parent", table_name="definitions")
    op.drop_table("definitions")
    op.drop_table("chunks")
    op.drop_table("indexed_files")
    op.drop_table("repository_indexes")
    op.drop_constraint(op.f("uq_files_commit_id_id"), "files", type_="unique")
    op.drop_constraint(op.f("uq_commits_repository_id_id"), "commits", type_="unique")
