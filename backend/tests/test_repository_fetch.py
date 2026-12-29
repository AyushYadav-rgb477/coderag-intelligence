"""Tests for repository fetching. They use local repositories and a local server only."""

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app.config import Settings
from app.ingestion import repository_fetch
from app.ingestion.repository_fetch import (
    FETCHED_REF,
    ReferenceNotFoundError,
    RepositoryFetchError,
    RepositoryFetchTimeoutError,
    RepositoryTooLargeError,
    _fetch,
    _git_environment,
    _run_limited,
    fetch_repository,
    repository_path,
)
from app.ingestion.repository_reference import RepositoryReference, parse_reference
from app.ingestion.repository_url import parse_repository_url

MB = 1024 * 1024
DEFAULT_BRANCH = parse_reference(None)


def git(directory: Path, *arguments: str) -> str:
    """Run Git for test setup, without the developer's own configuration."""
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
    result = subprocess.run(
        ["git", *identity, *arguments],
        cwd=directory,
        env=_git_environment(directory, "file"),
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


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """A local repository with two commits."""
    repository = tmp_path / "source"
    repository.mkdir()
    git(repository, "init", "--quiet", "--initial-branch=main")
    commit_file(repository, "first.py", b"first = 1\n")
    commit_file(repository, "second.py", b"second = 2\r\n")
    return repository


@pytest.fixture
def destination(tmp_path: Path) -> Path:
    return tmp_path / "storage" / "result.git"


def fetch_local(
    source: Path,
    destination: Path,
    reference: str | None = None,
    *,
    timeout_seconds: float = 60,
    max_bytes: int = 10 * MB,
) -> str:
    return _fetch(
        source.as_uri(),
        parse_reference(reference),
        destination,
        timeout_seconds=timeout_seconds,
        max_bytes=max_bytes,
        protocol="file",
    )


def stored_files(destination: Path) -> list[Path]:
    """Everything left in the storage folder."""
    return list(destination.parent.iterdir())


def test_latest_commit_is_fetched_into_a_bare_repository(source: Path, destination: Path) -> None:
    fetch_local(source, destination)

    assert git(destination, "rev-parse", FETCHED_REF) == git(source, "rev-parse", "HEAD")
    assert git(destination, "rev-parse", "--is-bare-repository") == "true"
    assert git(destination, "rev-list", "--count", FETCHED_REF) == "1"
    assert git(destination, "ls-tree", "--name-only", FETCHED_REF) == "first.py\nsecond.py"
    assert not list(destination.rglob("*.py"))
    assert stored_files(destination) == [destination]


def test_branch_is_fetched(source: Path, destination: Path) -> None:
    git(source, "switch", "--quiet", "--create", "feature/login")
    latest = commit_file(source, "login.py", b"login = 1\n")
    git(source, "switch", "--quiet", "main")

    commit_sha = fetch_local(source, destination, "feature/login")

    assert commit_sha == latest
    assert git(destination, "rev-parse", FETCHED_REF) == latest


def test_older_commit_is_fetched_by_sha(source: Path, destination: Path) -> None:
    older = git(source, "rev-parse", "HEAD~1")

    assert fetch_local(source, destination, older.upper()) == older
    assert git(destination, "ls-tree", "--name-only", older) == "first.py"


def test_recorded_commit_stays_the_same_when_the_branch_moves(
    source: Path, destination: Path
) -> None:
    recorded = fetch_local(source, destination, "main")
    commit_file(source, "third.py", b"third = 3\n")

    assert git(destination, "ls-tree", "--name-only", recorded) == "first.py\nsecond.py"


def test_branch_is_not_confused_with_a_tag(source: Path, destination: Path) -> None:
    git(source, "tag", "v1", "HEAD~1")
    with pytest.raises(ReferenceNotFoundError):
        fetch_local(source, destination, "v1")

    git(source, "branch", "v1", "HEAD")
    assert fetch_local(source, destination, "v1") == git(source, "rev-parse", "HEAD")


@pytest.mark.parametrize("reference", ["missing", "49943b5", "1" * 40])
def test_unknown_reference_gives_a_clear_error(
    reference: str, source: Path, destination: Path
) -> None:
    with pytest.raises(ReferenceNotFoundError, match="branch or commit was not found"):
        fetch_local(source, destination, reference)

    assert stored_files(destination) == []


@pytest.mark.parametrize("revision", ["HEAD:first.py", "HEAD^{tree}", "refs/tags/annotated"])
def test_sha_of_another_object_is_rejected(revision: str, source: Path, destination: Path) -> None:
    git(source, "tag", "--annotate", "--message", "Tag", "annotated")
    sha = git(source, "rev-parse", revision)

    with pytest.raises(RepositoryFetchError):
        fetch_local(source, destination, sha)

    assert stored_files(destination) == []


def test_default_branch_is_fetched(source: Path, destination: Path) -> None:
    default = git(source, "rev-parse", "HEAD")
    git(source, "switch", "--quiet", "--create", "other")
    commit_file(source, "other.py", b"other = 3\n")
    git(source, "switch", "--quiet", "main")

    fetch_local(source, destination)

    assert git(destination, "rev-parse", FETCHED_REF) == default


def test_second_fetch_replaces_the_first(source: Path, destination: Path) -> None:
    fetch_local(source, destination)
    latest = commit_file(source, "third.py", b"third = 3\n")

    fetch_local(source, destination)

    assert git(destination, "rev-parse", FETCHED_REF) == latest
    assert stored_files(destination) == [destination]


def test_failed_fetch_keeps_the_previous_repository(source: Path, destination: Path) -> None:
    fetch_local(source, destination)
    before = git(destination, "rev-parse", FETCHED_REF)

    with pytest.raises(RepositoryFetchError):
        fetch_local(source.with_name("missing"), destination)

    assert git(destination, "rev-parse", FETCHED_REF) == before
    assert stored_files(destination) == [destination]


def test_failed_move_restores_the_previous_repository(
    source: Path, destination: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch_local(source, destination)
    before = git(destination, "rev-parse", FETCHED_REF)
    rename = Path.rename

    def fail_for_new_repository(self: Path, target: Path) -> Path:
        if self.name == "repository.git":
            raise PermissionError("in use")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_for_new_repository)
    with pytest.raises(PermissionError):
        fetch_local(source, destination)

    assert git(destination, "rev-parse", FETCHED_REF) == before
    assert stored_files(destination) == [destination]


@pytest.mark.parametrize("kind", ["missing", "empty"])
def test_unavailable_repository_gives_a_clear_error(
    kind: str, tmp_path: Path, destination: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repository = tmp_path / kind
    if kind == "empty":
        repository.mkdir()
        git(repository, "init", "--quiet")

    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(RepositoryFetchError, match="public") as error,
    ):
        fetch_local(repository, destination)

    assert not isinstance(error.value, ReferenceNotFoundError)
    assert "Git exited with code" in caplog.text
    assert stored_files(destination) == []


def test_missing_git_gives_a_clear_error(
    source: Path, destination: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("shutil.which", lambda _: None)

    with pytest.raises(RepositoryFetchError, match="Git is not installed"):
        fetch_local(source, destination)


def test_only_https_is_allowed_by_default(source: Path, destination: Path) -> None:
    with pytest.raises(RepositoryFetchError):
        _fetch(source.as_uri(), DEFAULT_BRANCH, destination, timeout_seconds=60, max_bytes=10 * MB)

    assert stored_files(destination) == []


def test_user_configuration_and_hooks_are_ignored(
    source: Path, destination: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = tmp_path / "hook-ran"
    hooks = tmp_path / "template" / "hooks"
    hooks.mkdir(parents=True)
    # Git runs this hook whenever a fetch updates a reference.
    hook = hooks / "reference-transaction"
    hook.write_text(f'#!/bin/sh\necho ran > "{marker.as_posix()}"\n', encoding="utf-8", newline="")
    hook.chmod(0o755)
    configuration = tmp_path / "gitconfig"
    configuration.write_text(
        f"[core]\n\thooksPath = {hooks.as_posix()}\n"
        f"[init]\n\ttemplateDir = {hooks.parent.as_posix()}\n"
        f'[url "file:///wrong/"]\n\tinsteadOf = {source.as_uri()}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(configuration))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(configuration))
    monkeypatch.setenv("GIT_TEMPLATE_DIR", str(hooks.parent))

    fetch_local(source, destination)

    assert not marker.exists()
    assert not (destination / "hooks").exists()


def test_secrets_are_not_passed_to_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "s3cret")
    monkeypatch.setenv("GIT_ASKPASS", "s3cret")

    assert "s3cret" not in _git_environment(tmp_path, "https").values()


def test_too_large_repository_is_rejected_and_removed(source: Path, destination: Path) -> None:
    commit_file(source, "large.bin", os.urandom(MB))

    with pytest.raises(RepositoryTooLargeError):
        fetch_local(source, destination, max_bytes=MB // 2)

    assert stored_files(destination) == []


# Starts a child process, as Git does, that writes far more than the limit. It ends by itself after
# 64 MB, so a broken limit cannot fill the disk.
LONG_WRITER = """
import subprocess, sys
child = (
    "import time\\n"
    "with open('data.bin', 'ab', buffering=0) as file:\\n"
    "    for _ in range(1024):\\n"
    "        file.write(bytes(65536)); time.sleep(0.01)\\n"
)
subprocess.run([sys.executable, "-c", child])
"""


def test_size_limit_stops_a_running_process_and_its_children(tmp_path: Path) -> None:
    with pytest.raises(RepositoryTooLargeError):
        _run_limited(
            [sys.executable, "-c", LONG_WRITER],
            dict(os.environ),
            tmp_path,
            time.monotonic() + 30,
            MB,
        )

    size = (tmp_path / "data.bin").stat().st_size
    time.sleep(0.3)
    assert (tmp_path / "data.bin").stat().st_size == size


@pytest.fixture
def silent_server() -> Iterator[socket.socket]:
    """A server that accepts connections and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(20)
        yield server


def test_time_limit_stops_git_and_removes_files(
    silent_server: socket.socket, destination: Path
) -> None:
    port = silent_server.getsockname()[1]
    started = time.monotonic()

    with pytest.raises(RepositoryFetchTimeoutError):
        _fetch(
            f"http://127.0.0.1:{port}/owner/name",
            DEFAULT_BRANCH,
            destination,
            timeout_seconds=2,
            max_bytes=MB,
            protocol="http",
        )

    assert time.monotonic() - started < 15
    assert stored_files(destination) == []
    # The connection closes only when Git's download process has really stopped.
    connection, _ = silent_server.accept()
    with connection:
        connection.settimeout(5)
        try:
            while connection.recv(4096):
                pass
        except ConnectionResetError:
            pass


def test_redirects_are_not_followed(destination: Path) -> None:
    requested: list[str] = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requested.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/internal" + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            """Keep test output clean."""

    with HTTPServer(("127.0.0.1", 0), Redirect) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            with pytest.raises(RepositoryFetchError):
                _fetch(
                    f"http://127.0.0.1:{server.server_port}/owner/name",
                    DEFAULT_BRANCH,
                    destination,
                    timeout_seconds=30,
                    max_bytes=MB,
                    protocol="http",
                )
        finally:
            server.shutdown()
            thread.join()

    assert requested
    assert not [path for path in requested if path.startswith("/internal")]


def test_public_function_uses_the_validated_url_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[object, ...]] = []

    def record(
        source: str,
        reference: RepositoryReference,
        destination: Path,
        *,
        timeout_seconds: float,
        max_bytes: int,
    ) -> str:
        calls.append((source, reference, destination, timeout_seconds, max_bytes))
        return "a" * 40

    monkeypatch.setattr(repository_fetch, "_fetch", record)
    repository = parse_repository_url("https://github.com/Owner/Aux.git")
    settings = Settings(data_dir=tmp_path, fetch_timeout_seconds=7, max_repository_mb=3)

    reference = parse_reference("dev")

    fetched = fetch_repository(repository, reference, settings)

    path = fetched.path
    assert fetched.commit_sha == "a" * 40
    assert calls == [("https://github.com/owner/aux", reference, path, 7, 3 * MB)]
    assert path == repository_path(repository, settings.data_dir)
    assert path.parent == tmp_path / "repositories"
    assert "aux" not in path.name


def test_each_repository_has_its_own_path(tmp_path: Path) -> None:
    urls = ["https://github.com/a/b-c", "https://github.com/a-b/c", "https://github.com/a/b"]

    assert len({repository_path(parse_repository_url(url), tmp_path) for url in urls}) == 3
