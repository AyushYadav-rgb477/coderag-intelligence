"""Git commands for test setup."""

import subprocess
from pathlib import Path

from app.ingestion.repository_fetch import git_environment


def git(directory: Path, *arguments: str) -> str:
    """Run Git for test setup, without the developer's own configuration."""
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
    result = subprocess.run(
        ["git", *identity, *arguments],
        cwd=directory,
        env=git_environment(directory, "file"),
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def commit_file(repository: Path, name: str, content: bytes) -> str:
    (repository / name).write_bytes(content)
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--message", f"Add {name}")
    return git(repository, "rev-parse", "HEAD")
