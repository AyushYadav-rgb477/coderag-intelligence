"""Tests for replacing stored repositories and for recovery after an interruption."""

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from app.ingestion import repository_storage
from app.ingestion.repository_fetch import remove_directory
from app.ingestion.repository_storage import RepositoryStorage, RepositoryStorageError
from app.ingestion.repository_url import parse_repository_url

OLD = "a" * 40
NEW = "b" * 40
REPOSITORY = parse_repository_url("https://github.com/owner/name")


class Interrupted(BaseException):
    """Stands for the end of the process. Cleanup code must not catch it."""


@pytest.fixture
def storage(tmp_path: Path) -> RepositoryStorage:
    storage = RepositoryStorage(REPOSITORY, tmp_path)
    storage.path.parent.mkdir()
    return storage


def fill(folder: Path, content: str) -> Path:
    folder.mkdir()
    (folder / "content").write_text(content, encoding="utf-8")
    return folder


def new_repository(storage: RepositoryStorage) -> Path:
    return fill(storage.path.parent / "new.git", NEW)


def stored(storage: RepositoryStorage) -> str | None:
    """The content of the stored repository, after checking that nothing else is left."""
    folder = storage.path.parent
    assert [path for path in folder.iterdir() if path != storage.path] == []
    return (storage.path / "content").read_text("utf-8") if storage.path.exists() else None


def crash_after(monkeypatch: pytest.MonkeyPatch, renames: int) -> None:
    """End the process after some folder moves. No cleanup code runs."""
    rename = Path.rename
    done = 0

    def limited(self: Path, target: Path) -> Path:
        nonlocal done
        if done == renames:
            raise Interrupted
        done += 1
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", limited)
    monkeypatch.setattr(RepositoryStorage, "undo", lambda _: None)


def test_first_repository_is_stored(storage: RepositoryStorage) -> None:
    storage.replace(new_repository(storage), NEW)
    assert storage.pending.exists()

    storage.finish()

    assert stored(storage) == NEW


def test_old_repository_is_kept_until_the_end(storage: RepositoryStorage) -> None:
    fill(storage.path, OLD)

    storage.replace(new_repository(storage), NEW)
    assert (storage.previous / "content").read_text("utf-8") == OLD
    pending = json.loads(storage.pending.read_text("utf-8"))
    assert pending == {"url": REPOSITORY.url, "commit_sha": NEW, "had_previous": True}

    storage.finish()
    assert stored(storage) == NEW


@pytest.mark.parametrize("old", [OLD, None])
def test_replacement_is_undone(old: str | None, storage: RepositoryStorage) -> None:
    if old:
        fill(storage.path, old)
    storage.replace(new_repository(storage), NEW)

    storage.undo()

    assert stored(storage) == old


@pytest.mark.parametrize("failing_rename", [0, 1])
def test_failed_replacement_restores_the_old_repository(
    failing_rename: int, storage: RepositoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(storage.path, OLD)
    new = new_repository(storage)
    rename = Path.rename
    calls = 0

    def fail_once(self: Path, target: Path) -> Path:
        nonlocal calls
        calls += 1
        if calls == failing_rename + 1:
            raise PermissionError("in use")
        return rename(self, target)

    monkeypatch.setattr(Path, "rename", fail_once)
    with pytest.raises(RepositoryStorageError, match="moved into place"):
        storage.replace(new, NEW)

    remove_directory(new)
    assert stored(storage) == OLD


# The number of finished moves when the process ends, and what must be stored after recovery if the
# database does not have the new commit, and if it has.
@pytest.mark.parametrize(
    ("had_previous", "renames", "without_commit", "with_commit"),
    [
        (True, 0, OLD, OLD),
        (True, 1, OLD, OLD),
        (True, 2, OLD, NEW),
        (False, 0, None, None),
        (False, 1, None, NEW),
    ],
)
@pytest.mark.parametrize("is_stored", [False, True])
def test_recovery_after_a_crash(
    had_previous: bool,
    renames: int,
    without_commit: str | None,
    with_commit: str | None,
    is_stored: bool,
    storage: RepositoryStorage,
) -> None:
    if had_previous:
        fill(storage.path, OLD)
    with storage.staging() as staging:
        new = fill(staging / "repository.git", NEW)
        with pytest.MonkeyPatch.context() as patch:
            crash_after(patch, renames)
            if renames < 1 + had_previous:
                with pytest.raises(Interrupted):
                    storage.replace(new, NEW)
            else:
                storage.replace(new, NEW)
        asked: list[str] = []

        def answer(commit_sha: str) -> bool:
            asked.append(commit_sha)
            return is_stored

        storage.recover(answer)
        assert asked == [NEW]
    assert stored(storage) == (with_commit if is_stored else without_commit)


@pytest.mark.parametrize("renames", [0, 1])
def test_undo_can_be_interrupted_and_repeated(renames: int, storage: RepositoryStorage) -> None:
    fill(storage.path, OLD)
    storage.replace(new_repository(storage), NEW)
    with pytest.MonkeyPatch.context() as patch:
        undo = storage.undo
        crash_after(patch, renames)
        with pytest.raises(Interrupted):
            undo()

    storage.recover(lambda _: False)

    assert stored(storage) == OLD


def test_failed_cleanup_is_repeated_by_the_next_recovery(
    storage: RepositoryStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    fill(storage.path, OLD)
    storage.replace(new_repository(storage), NEW)
    with monkeypatch.context() as patch:
        patch.setattr(repository_storage, "remove_directory", lambda _: None)
        with pytest.raises(RepositoryStorageError, match="could not be cleaned up"):
            storage.finish()
    assert (storage.path / "content").read_text("utf-8") == NEW
    assert storage.pending.exists()

    storage.recover(lambda _: True)

    assert stored(storage) == NEW


def test_recovery_removes_only_its_own_leftovers(
    storage: RepositoryStorage, tmp_path: Path
) -> None:
    other = RepositoryStorage(parse_repository_url("https://github.com/owner/other"), tmp_path)
    with other.staging() as others_folder:
        fill(storage.path, OLD)
        fill(storage.path.parent / f"{storage.path.stem[:32]}-1", "leftover")
        never: Callable[[str], bool] = lambda _: pytest.fail("There is nothing to settle.")  # noqa: E731

        storage.recover(never)

        assert others_folder.exists()
    assert stored(storage) == OLD


def test_damaged_pending_file_changes_nothing(storage: RepositoryStorage) -> None:
    fill(storage.path, OLD)
    storage.pending.write_text("{", encoding="utf-8")

    with pytest.raises(RepositoryStorageError, match="is damaged"):
        storage.recover(lambda _: True)

    assert (storage.path / "content").read_text("utf-8") == OLD
    assert storage.pending.exists()
