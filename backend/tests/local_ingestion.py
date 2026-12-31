"""Ingest a local Git repository in place of the one on GitHub.

Tests also run this file as a separate process: ``python local_ingestion.py <repository> <url>``.
"""

import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

from app.config import Settings
from app.ingestion import pipeline
from app.ingestion.__main__ import main
from app.ingestion.repository_fetch import BYTES_PER_MB, FetchedRepository, _fetch
from app.ingestion.repository_reference import RepositoryReference
from app.ingestion.repository_url import RepositoryURL

FetchFunction = Callable[[RepositoryURL, RepositoryReference, Settings, Path], FetchedRepository]


def fetch_from(repository: Path) -> FetchFunction:
    """Return a replacement for ``fetch_repository`` that needs no network."""

    def fetch(
        _: RepositoryURL, reference: RepositoryReference, settings: Settings, destination: Path
    ) -> FetchedRepository:
        sha = _fetch(
            repository.as_uri(),
            reference,
            destination,
            timeout_seconds=settings.fetch_timeout_seconds,
            max_bytes=settings.max_repository_mb * BYTES_PER_MB,
            protocol="file",
        )
        return FetchedRepository(destination, sha)

    return fetch


if __name__ == "__main__":
    with patch.object(pipeline, "fetch_repository", fetch_from(Path(sys.argv[1]))):
        sys.exit(main(sys.argv[2:]))
