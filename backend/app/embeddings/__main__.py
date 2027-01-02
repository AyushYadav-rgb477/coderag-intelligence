"""Command line for the embedding model: ``uv run python -m app.embeddings download``."""

import argparse
import sys
from collections.abc import Sequence

from pydantic import ValidationError

from app.config import Settings
from app.embeddings.download import ModelDownloadError, download_model


def main(arguments: Sequence[str] | None = None) -> int:
    """Run one command and return the exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m app.embeddings", description="Manage the embedding model."
    )
    commands = parser.add_subparsers(required=True, metavar="command")
    commands.add_parser("download", help="download the model, or check and repair it")
    parser.parse_args(arguments)

    try:
        directory = download_model(Settings().data_dir)
    except ValidationError as error:
        names = ", ".join(str(item["loc"][0]) for item in error.errors())
        return _fail(f"These settings are not valid: {names}. See .env.example.")
    except ModelDownloadError as error:
        return _fail(str(error))
    print(f"The model is complete and checked: {directory}")
    return 0


def _fail(message: str) -> int:
    print(f"Error: {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
