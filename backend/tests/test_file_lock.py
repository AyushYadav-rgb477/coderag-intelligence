import errno
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.database.ingestion import RepositoryBusyError
from app.ingestion import file_lock as file_lock_module
from app.ingestion.file_lock import FileLockedError, file_lock
from app.ingestion.repository_storage import RepositoryStorage, RepositoryStorageError
from app.ingestion.repository_url import parse_repository_url

# Holds the lock and starts a program that lives longer than this process, like Git could.
HOLDER = """
import subprocess, sys, time
from pathlib import Path
from app.ingestion.file_lock import file_lock
with file_lock(Path(sys.argv[1])):
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(8)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print("locked", flush=True)
    time.sleep(60)
"""


def storage_for(url: str, data_dir: Path) -> RepositoryStorage:
    return RepositoryStorage(parse_repository_url(url), data_dir)


def test_lock_is_exclusive_and_the_file_stays(tmp_path: Path) -> None:
    path = tmp_path / "name.lock"

    for _ in range(2):
        with file_lock(path):
            for _ in range(2):
                with pytest.raises(FileLockedError), file_lock(path):
                    pass
        assert path.read_bytes() == b""


def test_lock_is_released_after_an_exception(tmp_path: Path) -> None:
    path = tmp_path / "name.lock"

    with pytest.raises(KeyboardInterrupt), file_lock(path):
        raise KeyboardInterrupt

    with file_lock(path):
        pass


def test_lock_ends_with_its_process(tmp_path: Path) -> None:
    path = tmp_path / "name.lock"
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(path)],
        env=os.environ | {"PYTHONPATH": str(Path(__file__).resolve().parents[1])},
        stdout=subprocess.PIPE,
        text=True,
    )
    with holder:
        try:
            assert holder.stdout is not None
            assert holder.stdout.readline() == "locked\n"
            with pytest.raises(FileLockedError), file_lock(path):
                pass
        finally:
            holder.kill()

    # Shorter than the life of the program that the holder started.
    deadline = time.monotonic() + 4
    while True:
        try:
            with file_lock(path):
                break
        except FileLockedError:
            assert time.monotonic() < deadline
            time.sleep(0.05)


def test_same_repository_shares_one_lock(tmp_path: Path) -> None:
    first = storage_for("https://github.com/Owner/Name.git", tmp_path)
    second = storage_for("https://github.com/owner/name", tmp_path)

    assert first.lock_file == second.lock_file
    assert first.lock_file.parent == first.path.parent
    with (
        first.lock(),
        pytest.raises(RepositoryBusyError, match="already being ingested"),
        second.lock(),
    ):
        pass
    with second.lock():
        pass


def test_different_repositories_have_separate_locks(tmp_path: Path) -> None:
    with (
        storage_for("https://github.com/owner/name", tmp_path).lock(),
        storage_for("https://github.com/owner/other", tmp_path).lock(),
    ):
        pass


def test_unusable_data_folder_is_reported(tmp_path: Path) -> None:
    (tmp_path / "data").write_bytes(b"")

    with (
        pytest.raises(RepositoryStorageError, match="could not be used"),
        storage_for("https://github.com/owner/name", tmp_path / "data").lock(),
    ):
        pass


def test_disk_without_locks_is_not_reported_as_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsupported(_: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(file_lock_module, "_lock", unsupported)

    with (
        pytest.raises(RepositoryStorageError, match="local disk"),
        storage_for("https://github.com/owner/name", tmp_path).lock(),
    ):
        pass


def test_error_under_the_lock_is_not_changed(tmp_path: Path) -> None:
    with (
        pytest.raises(PermissionError, match="other"),
        storage_for("https://github.com/owner/name", tmp_path).lock(),
    ):
        raise PermissionError("other")
