"""Tables for ingestion metadata.

Migrations create the tables. After a change here, add a migration; a test compares both.
"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Identity,
    LargeBinary,
    MetaData,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.ingestion.file_filter import SkipReason

SKIP_REASONS = ", ".join(f"'{reason.value}'" for reason in SkipReason)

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
