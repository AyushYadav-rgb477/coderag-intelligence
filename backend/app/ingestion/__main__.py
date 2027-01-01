"""Command line for ingestion: ``uv run python -m app.ingestion <url>``."""

import argparse
import logging
import sys
from collections.abc import Sequence

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.config import Settings
from app.database.engine import DatabaseConfigurationError, create_database_engine
from app.database.ingestion import RepositoryBusyError
from app.ingestion.deadline import IndexingTimeoutError
from app.ingestion.pipeline import (
    IngestionOutcomeUnknownError,
    IngestionResult,
    ingest_repository,
)
from app.ingestion.repository_fetch import RepositoryFetchError
from app.ingestion.repository_files import RepositoryReadError
from app.ingestion.repository_reference import InvalidReferenceError
from app.ingestion.repository_storage import RepositoryStorageError
from app.ingestion.repository_url import InvalidRepositoryURLError

FAILED = 1
OUTCOME_UNKNOWN = 3  # argparse uses 2 for wrong arguments.

# The messages of these errors are written for users.
USER_ERRORS = (
    DatabaseConfigurationError,
    IndexingTimeoutError,
    InvalidReferenceError,
    InvalidRepositoryURLError,
    RepositoryBusyError,
    RepositoryFetchError,
    RepositoryReadError,
    RepositoryStorageError,
)


def main(arguments: Sequence[str] | None = None) -> int:
    """Ingest one repository and return the exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m app.ingestion",
        description="Store the file metadata of one public GitHub repository.",
    )
    parser.add_argument("url", help="for example https://github.com/owner/repository")
    parser.add_argument("--ref", help="branch or full commit SHA (default: the default branch)")
    options = parser.parse_args(arguments)

    try:
        settings = Settings()
    except ValidationError as error:
        names = ", ".join(str(item["loc"][0]) for item in error.errors())
        return _fail(f"These settings are not valid: {names}. See .env.example.")
    logging.basicConfig(level=settings.log_level, format="%(levelname)s %(name)s: %(message)s")

    try:
        engine = create_database_engine(settings)
        try:
            result = ingest_repository(options.url, options.ref, settings, engine)
        finally:
            engine.dispose()
    except IngestionOutcomeUnknownError as error:
        return _fail(str(error), OUTCOME_UNKNOWN)
    except USER_ERRORS as error:
        return _fail(str(error))
    except SQLAlchemyError as error:
        logging.getLogger(__name__).debug("Database error", exc_info=True)
        return _fail(
            f"The database failed ({type(error).__name__}), and nothing was stored. Check that it "
            "is running and that 'uv run alembic upgrade head' was run."
        )
    _print_result(result)
    return 0


def _fail(message: str, code: int = FAILED) -> int:
    print(f"Error: {message}", file=sys.stderr)
    return code


def _print_result(result: IngestionResult) -> None:
    files = result.files
    print(f"Repository: {result.url}")
    print(f"Commit:     {result.commit_sha}")
    print(f"Included:   {files.included} files, {files.source_bytes} bytes")
    print(f"Skipped:    {files.skipped.total()} files")
    for reason, count in sorted(files.skipped.items()):
        print(f"  {reason.value}: {count}")
    print(f"Time:       {result.seconds:.1f} seconds")


if __name__ == "__main__":
    sys.exit(main())
