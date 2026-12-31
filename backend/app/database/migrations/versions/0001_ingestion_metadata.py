"""Create the repository, commit and file tables."""

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


# A migration describes the schema at one point in time. Write values out here and do not import
# them from the application, where they can change later.
def upgrade() -> None:
    op.create_table(
        "repositories",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repositories")),
        sa.UniqueConstraint("url", name=op.f("uq_repositories_url")),
        sa.CheckConstraint(
            r"""
            url ~ '^https://github\.com/[a-z0-9][a-z0-9-]{0,38}/[a-z0-9._-]{1,100}$'
            AND url !~ '(/\.+|\.git)$'
            """,
            name=op.f("ck_repositories_normalized_url"),
        ),
    )
    op.create_table(
        "commits",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("commit_sha", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_commits")),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_commits_repository_id_repositories"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "repository_id", "commit_sha", name=op.f("uq_commits_repository_id_commit_sha")
        ),
        sa.CheckConstraint(
            "commit_sha ~ '^[0-9a-f]{40}$'", name=op.f("ck_commits_full_commit_sha")
        ),
    )
    op.create_table(
        "files",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("commit_id", sa.BigInteger(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("path_hash", sa.LargeBinary(), nullable=False),
        sa.Column("skip_reason", sa.Text(), nullable=True),
        sa.Column("language", sa.Text(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("content_hash", sa.LargeBinary(), nullable=True),
        sa.Column("line_count", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_files")),
        sa.ForeignKeyConstraint(
            ["commit_id"],
            ["commits.id"],
            name=op.f("fk_files_commit_id_commits"),
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("commit_id", "path_hash", name=op.f("uq_files_commit_id_path_hash")),
        sa.CheckConstraint("path <> ''", name=op.f("ck_files_path_not_empty")),
        sa.CheckConstraint("octet_length(path_hash) = 32", name=op.f("ck_files_path_hash_length")),
        sa.CheckConstraint(
            "skip_reason IN ('invalid_path', 'symbolic_link', 'submodule', "
            "'excluded_by_configuration', 'dependency', 'build_output', 'generated', "
            "'file_too_large', 'lfs_pointer', 'binary', 'not_utf8')",
            name=op.f("ck_files_known_skip_reason"),
        ),
        sa.CheckConstraint("language <> ''", name=op.f("ck_files_language_not_empty")),
        sa.CheckConstraint("size_bytes >= 0", name=op.f("ck_files_size_not_negative")),
        sa.CheckConstraint(
            "octet_length(content_hash) = 32", name=op.f("ck_files_content_hash_length")
        ),
        sa.CheckConstraint("line_count >= 0", name=op.f("ck_files_line_count_not_negative")),
        sa.CheckConstraint(
            """
            (skip_reason IS NULL AND language IS NOT NULL AND size_bytes IS NOT NULL
                AND content_hash IS NOT NULL AND line_count IS NOT NULL)
            OR (skip_reason IS NOT NULL AND language IS NULL AND size_bytes IS NULL
                AND content_hash IS NULL AND line_count IS NULL)
            """,
            name=op.f("ck_files_included_or_skipped"),
        ),
    )


def downgrade() -> None:
    op.drop_table("files")
    op.drop_table("commits")
    op.drop_table("repositories")
