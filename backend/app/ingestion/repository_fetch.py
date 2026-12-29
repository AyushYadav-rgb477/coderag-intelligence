"""Fetching of untrusted public repositories into bare storage.

A bare repository has no working tree. Git never writes the repository's files under their own
names, so hooks, filters and symbolic links in it have no effect. See ADR 0008.
"""

import hashlib
import logging
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import Settings
from app.ingestion.repository_reference import RepositoryReference
from app.ingestion.repository_url import RepositoryURL

logger = logging.getLogger(__name__)

# The fetched commit is stored under this name, separate from the names used by the repository.
FETCHED_REF = "refs/coderag/head"

BYTES_PER_MB = 1024 * 1024
POLL_SECONDS = 0.1
# Git's error output can contain text chosen by the server, so only a short part is logged.
MAX_LOGGED_ERROR_BYTES = 2000
# Git's messages for an unknown branch and an unknown commit. They are English because the
# environment sets LC_ALL.
UNKNOWN_REFERENCE_MESSAGES = ("couldn't find remote ref refs/heads/", "not our ref")

# Git gets only these variables. Everything else could change its behavior or hold a secret.
INHERITED_VARIABLES = (
    "PATH",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HTTPS_PROXY",
    "https_proxy",
    "NO_PROXY",
    "no_proxy",
)

if sys.platform == "win32":
    CREATION_FLAGS = subprocess.CREATE_NO_WINDOW
else:
    CREATION_FLAGS = 0


class RepositoryFetchError(Exception):
    """The repository could not be fetched. The message can be shown to users."""


class RepositoryFetchTimeoutError(RepositoryFetchError):
    """Fetching took longer than the time limit."""


class RepositoryTooLargeError(RepositoryFetchError):
    """The repository is larger than the size limit."""


class ReferenceNotFoundError(RepositoryFetchError):
    """The repository does not have the requested branch or commit."""


@dataclass(frozen=True, slots=True)
class FetchedRepository:
    """A bare repository and the full SHA of the commit that was fetched.

    Read files through ``commit_sha``, not through a branch name, because branches move.
    """

    path: Path
    commit_sha: str


@dataclass(frozen=True, slots=True)
class _CommandResult:
    returncode: int
    output: str
    error: str


def repository_path(repository: RepositoryURL, data_dir: Path) -> Path:
    """Return where a repository is stored.

    The folder name is a hash, because some valid repository names, such as ``aux``, cannot be
    used as folder names on Windows.
    """
    digest = hashlib.sha256(repository.url.encode()).hexdigest()
    return data_dir / "repositories" / f"{digest}.git"


def fetch_repository(
    repository: RepositoryURL, reference: RepositoryReference, settings: Settings
) -> FetchedRepository:
    """Fetch one commit into a bare repository and return its path and commit SHA.

    A branch means its latest commit at this moment. The commit is stored as
    ``FETCHED_REF``, without older history. A repository that was fetched before is replaced only
    after the new fetch succeeds.

    Raises:
        ReferenceNotFoundError: The branch or commit does not exist.
        RepositoryFetchError: The fetch failed or exceeded a limit. Partial files are removed.
    """
    destination = repository_path(repository, settings.data_dir)
    commit_sha = _fetch(
        repository.url,
        reference,
        destination,
        timeout_seconds=settings.fetch_timeout_seconds,
        max_bytes=settings.max_repository_mb * BYTES_PER_MB,
    )
    return FetchedRepository(path=destination, commit_sha=commit_sha)


def _fetch(
    source: str,
    reference: RepositoryReference,
    destination: Path,
    *,
    timeout_seconds: float,
    max_bytes: int,
    protocol: str = "https",
) -> str:
    """Fetch into a temporary folder, move the result to its destination and return the SHA.

    Only tests pass another protocol, so that they can use local repositories.
    """
    git = shutil.which("git")
    if git is None:
        raise RepositoryFetchError("Git is not installed or not on the PATH.")

    destination.parent.mkdir(parents=True, exist_ok=True)
    # Use the same parent folder, because a move within one disk is a single rename.
    work_dir = Path(tempfile.mkdtemp(prefix="fetch-", dir=destination.parent))
    try:
        bare = work_dir / "repository.git"
        environment = _git_environment(work_dir, protocol)
        deadline = time.monotonic() + timeout_seconds

        def run(*arguments: str) -> _CommandResult:
            return _run_limited([git, *arguments], environment, work_dir, deadline, max_bytes)

        result = run(
            "init",
            "--quiet",
            "--bare",
            # An empty template keeps Git from copying hooks into the new repository.
            "--template=",
            str(bare),
        )
        if result.returncode != 0:
            raise _fetch_error(result)

        result = run(
            f"--git-dir={bare}",
            *_config_options(),
            "fetch",
            "--quiet",
            "--depth=1",
            "--no-tags",
            "--no-recurse-submodules",
            "--no-write-fetch-head",
            "--",
            source,
            f"+{reference.remote_name}:{FETCHED_REF}",
        )
        if result.returncode != 0:
            raise _fetch_error(result)

        # A SHA can also name a file, a folder or a tag, so check that it is the commit itself.
        result = run(
            f"--git-dir={bare}", "rev-parse", "--verify", "--quiet", f"{FETCHED_REF}^{{commit}}"
        )
        commit_sha = result.output.strip()
        if result.returncode != 0 or reference.commit not in {None, commit_sha}:
            raise ReferenceNotFoundError("The SHA does not belong to a commit.")

        _replace_directory(bare, destination, work_dir / "previous.git")
        return commit_sha
    finally:
        _remove_directory(work_dir)


def _fetch_error(result: _CommandResult) -> RepositoryFetchError:
    """Log a failed command and return an error that can be shown to users."""
    # %r keeps line breaks from the server from creating fake log lines.
    logger.warning("Git exited with code %s: %r", result.returncode, result.error)
    if any(message in result.error for message in UNKNOWN_REFERENCE_MESSAGES):
        return ReferenceNotFoundError(
            "The branch or commit was not found. Check the branch name, or use the full "
            "40-character commit SHA."
        )
    return RepositoryFetchError(
        "The repository could not be fetched. Check that it exists, is public and is not empty."
    )


def _config_options() -> list[str]:
    options = {
        "core.hooksPath": os.devnull,
        "credential.helper": "",
        "http.followRedirects": "false",
        # Store one pack file instead of many small files.
        "fetch.unpackLimit": "1",
        # Cleanup would continue in the background after the command ends.
        "gc.auto": "0",
        "maintenance.auto": "false",
    }
    return [part for name, value in options.items() for part in ("-c", f"{name}={value}")]


def _git_environment(home: Path, protocol: str) -> dict[str, str]:
    environment = {
        name: value for name in INHERITED_VARIABLES if (value := os.environ.get(name)) is not None
    }
    return environment | {
        # An empty home hides the user's Git configuration and saved passwords in .netrc.
        "HOME": str(home),
        "USERPROFILE": str(home),
        "XDG_CONFIG_HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ALLOW_PROTOCOL": protocol,
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    }


def _run_limited(
    command: Sequence[str],
    environment: dict[str, str],
    work_dir: Path,
    deadline: float,
    max_bytes: int,
) -> _CommandResult:
    """Run a command and stop it, with its child processes, when a limit is exceeded.

    Git has no option that limits the size of a fetch, so the folder is measured while the
    command runs. The size can pass the limit slightly before the command is stopped.
    """
    output_file = work_dir / "output.txt"
    error_file = work_dir / "errors.txt"
    # Write to files. A pipe that nobody reads would fill up and block Git.
    with output_file.open("wb") as output, error_file.open("wb") as errors:
        process = subprocess.Popen(  # noqa: S603 - a fixed command without a shell
            command,
            env=environment,
            cwd=work_dir,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=errors,
            # On Linux and macOS, a separate process group lets us stop Git with its children.
            start_new_session=True,
            creationflags=CREATION_FLAGS,
        )
        try:
            finished = False
            while not finished:
                try:
                    process.wait(timeout=POLL_SECONDS)
                    finished = True
                except subprocess.TimeoutExpired:
                    if time.monotonic() > deadline:
                        raise RepositoryFetchTimeoutError(
                            "Fetching the repository took longer than the time limit."
                        ) from None
                # Also check after the command ends, because it can finish between two checks.
                if _directory_size(work_dir) > max_bytes:
                    raise RepositoryTooLargeError("The repository is larger than the size limit.")
        finally:
            if process.poll() is None:
                _stop_process_tree(process)

    with error_file.open("rb") as errors:
        error = errors.read(MAX_LOGGED_ERROR_BYTES).decode("utf-8", errors="replace")
    return _CommandResult(process.returncode, output_file.read_text(encoding="utf-8"), error)


def _stop_process_tree(process: subprocess.Popen[bytes]) -> None:
    """Stop a process and its children. Git uses child processes to download data."""
    if sys.platform == "win32":
        taskkill = Path(os.environ["SYSTEMROOT"]) / "System32" / "taskkill.exe"
        subprocess.run(  # noqa: S603 - a fixed system program
            [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
            check=False,
            capture_output=True,
        )
        process.kill()  # Does nothing if taskkill has already stopped it.
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()


def _directory_size(directory: Path) -> int:
    """Return the total size of all files, ignoring files that disappear while measuring."""
    total = 0
    for folder, _, names in os.walk(directory):
        for name in names:
            try:
                total += os.stat(os.path.join(folder, name), follow_symlinks=False).st_size
            except FileNotFoundError:
                continue
    return total


def _replace_directory(new: Path, destination: Path, previous: Path) -> None:
    """Move a finished repository into place, keeping the old one if the move fails."""
    if not destination.exists():
        new.rename(destination)
        return
    destination.rename(previous)
    try:
        new.rename(destination)
    except OSError:
        previous.rename(destination)
        raise


def _remove_directory(directory: Path) -> None:
    """Delete a folder, including the read-only files that Git creates."""

    def make_writable_and_retry(function: Callable[..., Any], path: str, _: BaseException) -> None:
        # Windows refuses to delete read-only files. It can also hold a file for a moment after
        # the process that used it was stopped.
        for _attempt in range(20):
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
                function(path)
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(0.1)
        logger.warning("Could not delete the temporary path %s", path)

    shutil.rmtree(directory, onexc=make_writable_and_retry)
