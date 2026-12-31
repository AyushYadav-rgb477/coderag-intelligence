"""Safe replacement of stored repositories.

PostgreSQL cannot undo a change to a folder. A new repository is therefore moved into place just
before the database commit, and the old one is kept until the commit is known to have worked.

Every repository uses these names in ``data_dir/repositories``:

- ``<hash>.git``: the stored repository.
- ``<half hash>-*``: a repository that is being fetched, or a folder that is being deleted.
- ``<hash>.previous.git``: the old repository during a replacement.
- ``<hash>.pending.json``: a note that a replacement is not finished. It is written before the
  folders change and deleted last, so an interrupted replacement can always be settled later.

Only the process that holds the repository lock may use this module.
"""

import json
import logging
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from app.ingestion.repository_fetch import remove_directory, repository_path
from app.ingestion.repository_url import RepositoryURL

logger = logging.getLogger(__name__)


class RepositoryStorageError(Exception):
    """The stored repository could not be changed. The message can be shown to users."""


@dataclass(frozen=True, slots=True)
class _Pending:
    """The content of the pending file. The URL is only there for people who read it."""

    url: str
    commit_sha: str
    had_previous: bool


class RepositoryStorage:
    """The folders of one repository."""

    def __init__(self, repository: RepositoryURL, data_dir: Path) -> None:
        self.path = repository_path(repository, data_dir)
        self.previous = self.path.with_name(f"{self.path.stem}.previous.git")
        self.pending = self.path.with_name(f"{self.path.stem}.pending.json")
        self._url = repository.url
        # Shorter, because Git adds more folders inside, and Windows limits paths to 260 characters.
        self._staging_prefix = f"{self.path.stem[:32]}-"

    def recover(self, is_stored: Callable[[str], bool]) -> None:
        """Clean up after an ingestion that was interrupted.

        ``is_stored`` tells whether the database has a commit. The new repository is kept only if
        the database has its commit, so the stored repository always has metadata.
        """
        pending = self._read_pending()
        if pending is not None:
            keep = is_stored(pending.commit_sha)
            logger.warning(
                "Settling an interrupted ingestion of %s: %s commit %s",
                self._url,
                "keeping" if keep else "undoing",
                pending.commit_sha,
            )
            self._settle(pending, keep)
        for leftover in self.path.parent.glob(f"{self._staging_prefix}*"):
            remove_directory(leftover)

    @contextmanager
    def staging(self) -> Iterator[Path]:
        """Provide a temporary folder on the same disk, so that a move is a single rename."""
        folder = self._new_staging_folder()
        try:
            yield folder
        finally:
            remove_directory(folder)

    def replace(self, new: Path, commit_sha: str) -> None:
        """Move a new repository into place and keep the old one until :meth:`finish`."""
        pending = _Pending(self._url, commit_sha, had_previous=self.path.exists())
        try:
            self._write_pending(pending)
            if pending.had_previous:
                self.path.rename(self.previous)
            new.rename(self.path)
        except BaseException as error:
            self.undo()
            if isinstance(error, OSError):
                raise RepositoryStorageError(
                    "The new repository could not be moved into place. Close programs that use "
                    "the data folder and try again."
                ) from error
            raise

    def undo(self) -> None:
        """Bring the old repository back after the database confirmed that nothing was stored."""
        if (pending := self._read_pending()) is not None:
            self._settle(pending, keep_new=False)

    def finish(self) -> None:
        """Delete the old repository after the database confirmed the commit."""
        if (pending := self._read_pending()) is not None:
            self._settle(pending, keep_new=True)

    def _settle(self, pending: _Pending, keep_new: bool) -> None:
        """Finish or undo a replacement that stopped at any point. It can be repeated."""
        try:
            if not self.path.exists():
                # Stopped between the two moves, or before the first repository arrived.
                if self.previous.exists():
                    self.previous.rename(self.path)
            elif keep_new:
                self._delete(self.previous)
            elif self.previous.exists() or not pending.had_previous:
                # Move first. Deleting takes time and could leave half of the new repository.
                discarded = self._new_staging_folder()
                self.path.rename(discarded / "repository.git")
                if pending.had_previous:
                    self.previous.rename(self.path)
                remove_directory(discarded)
            # Otherwise the old repository was never moved.
            self.pending.unlink()
        except OSError as error:
            raise RepositoryStorageError(
                f"An interrupted ingestion could not be cleaned up. {self.pending.name} is kept in "
                f"{self.pending.parent}. Close programs that use this folder and ingest the "
                "repository again."
            ) from error

    def _delete(self, folder: Path) -> None:
        if folder.exists():
            remove_directory(folder)
        if folder.exists():
            raise OSError(f"Could not delete {folder}")

    def _new_staging_folder(self) -> Path:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=self._staging_prefix, dir=self.path.parent))

    def _read_pending(self) -> _Pending | None:
        try:
            return _Pending(**json.loads(self.pending.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (ValueError, TypeError) as error:
            raise RepositoryStorageError(
                f"{self.pending} is damaged. See the recovery steps in the README."
            ) from error

    def _write_pending(self, pending: _Pending) -> None:
        """Write the whole file or nothing, and make sure that it is on the disk."""
        temporary = self.pending.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(asdict(pending), file)
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(self.pending)
