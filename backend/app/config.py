"""Application settings, loaded from environment variables."""

from pathlib import Path
from typing import Literal

from pydantic import Field, PositiveInt, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.chunking.limits import DEFAULT_TARGET_TOKENS, MAX_TOKENS, MIN_TARGET_TOKENS
from app.parsers.memory_limit import DEFAULT_MEMORY_MB, MAX_MEMORY_MB

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Files that often hold passwords or private keys. The last matching pattern decides.
SENSITIVE_FILES = (
    ".env",
    ".env.*",
    "*.env",
    "!.env.example",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    ".htpasswd",
)


class Settings(BaseSettings):
    """Typed settings with safe defaults for local development.

    Values come from environment variables first, then from the ``.env`` file in the project
    root. Every variable starts with ``CODERAG_``. Keep ``.env.example`` in step with this
    class; a test compares them.
    """

    model_config = SettingsConfigDict(
        env_prefix="CODERAG_",
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        # Treat "NAME=" as not set. An empty path would otherwise mean the project root.
        env_ignore_empty=True,
        # The same .env file may also hold variables for other tools, such as Docker Compose.
        extra="ignore",
        frozen=True,
        # Run validators on defaults too, so the default data_dir becomes absolute.
        validate_default=True,
    )

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    data_dir: Path = Path(".data")
    max_repository_mb: PositiveInt = 200
    fetch_timeout_seconds: PositiveInt = 120
    max_file_mb: PositiveInt = 1
    max_included_files: PositiveInt = 5000
    max_source_mb: PositiveInt = 50
    max_skipped_files: PositiveInt = 50_000
    index_timeout_seconds: PositiveInt = 600
    parse_timeout_seconds: PositiveInt = 10
    parser_memory_mb: int = Field(DEFAULT_MEMORY_MB, ge=1, le=MAX_MEMORY_MB)
    chunk_target_tokens: int = Field(DEFAULT_TARGET_TOKENS, ge=MIN_TARGET_TOKENS, le=MAX_TOKENS)
    excluded_files: tuple[str, ...] = SENSITIVE_FILES
    database_host: str = "127.0.0.1"
    # Not 5432, which another local PostgreSQL often uses already.
    database_port: PositiveInt = 5433
    database_name: str = "coderag"
    database_user: str = "coderag"
    # There is no default password. Only code that needs the database requires one.
    database_password: SecretStr | None = None
    database_connect_timeout_seconds: PositiveInt = 5
    # There is no host. The key is sent without encryption, so it must not leave this computer.
    qdrant_port: int = Field(6333, ge=1, le=65535)
    # As for the database, only code that needs Qdrant requires the key.
    qdrant_api_key: SecretStr | None = None
    qdrant_timeout_seconds: PositiveInt = 10

    @field_validator("data_dir", mode="after")
    @classmethod
    def resolve_data_dir(cls, value: Path) -> Path:
        """Resolve relative paths from the project root, not the current directory."""
        return (PROJECT_ROOT / value).resolve()

    @field_validator("excluded_files", mode="after")
    @classmethod
    def reject_patterns_that_never_match(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """Reject patterns such as ``secrets/``, which would silently exclude nothing."""
        for pattern in value:
            if "" in pattern.removeprefix("!").split("/"):
                raise ValueError(f"Pattern {pattern!r} is empty or has an empty path part.")
        return value
