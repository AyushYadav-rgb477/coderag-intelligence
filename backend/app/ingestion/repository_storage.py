"""Safe replacement of stored repositories.

PostgreSQL cannot undo a change to a folder. A new repository is therefore moved into place just
before the database commit, and the old one is kept until the commit is known to have worked.

Every repository uses these names in ``data_dir/repositories``:

- ``<hash>.git``: the stored repository.
- ``<half hash>-*``: a repository that is being fetched, or a folder that is being deleted.
- ``<hash>.previous.git``: the old repository during a replacement.
- ``<hash>.pending.json``: a note that a replacement is not finished. It is written before the
  folders change and deleted last, so an interrupted replacement can always be settled later.
- ``<hash>.lock``: an empty file for :meth:`RepositoryStorage.lock`. It is never deleted.

Call the other methods only while holding this lock.
"""

import json
import logging
import os
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from app.database.ingestion import RepositoryBusyError
from app.ingestion.file_lock import FileLockedError, file_lock
from app.ingestion.repository_fetch import remove_directory, repository_path
from app.ingestion.repository_url import RepositoryURL

logger = logging.getLogger(__name__)


class RepositoryStorageError(Exception):
    """The stored repository could not be changed. The message can be shown to users."""


@dataclass(frozen=True, slots=True)
class _Pending:
    """The content of the pending file. It describes one attempt to replace the repository."""

    operation_id: str
    transaction_id: str
    url: str
    commit_sha: str
    had_previous: bool


class RepositoryStorage:
    """The folders of one repository, as seen by one ingestion."""

    def __init__(self, repository: RepositoryURL, data_dir: Path) -> None:
        self.path = repository_path(repository, data_dir)
        self.previous = self.path.with_name(f"{self.path.stem}.previous.git")
        self.pending = self.path.with_name(f"{self.path.stem}.pending.json")
        self.lock_file = self.path.with_name(f"{self.path.stem}.lock")
        self._url = repository.url
        self._operation_id = uuid.uuid4().hex
        # Shorter, because Git adds more folders inside, and Windows limits paths to 260 characters.
        self._staging_prefix = f"{self.path.stem[:32]}-"

    @contextmanager
    def lock(self) -> Iterator[None]:
        """Keep other processes away from the folders, without depending on the database.

        Always take this lock before the database lock, and hold it until the folders are final.

        Raises:
            RepositoryBusyError: Another ingestion holds the lock.
            RepositoryStorageError: The data folder cannot be used or does not support locks.
        """
        with ExitStack() as stack:
            # Only errors of taking the lock are translated, not errors of the work under it.
            try:
                self.lock_file.parent.mkdir(parents=True, exist_ok=True)
                stack.enter_context(file_lock(self.lock_file))
            except FileLockedError as error:
                raise RepositoryBusyError(
                    "This repository is already being ingested. Try again when that has finished."
                ) from error
            except OSError as error:
                raise RepositoryStorageError(
                    f"The lock file {self.lock_file} could not be used. Check that the data folder "
                    "is writable and on a local disk."
                ) from error
            yield

    def recover(self, was_committed: Callable[[str], bool | None]) -> None:
        """Clean up after an ingestion that was interrupted.

        ``was_committed`` tells whether the database transaction of that attempt was committed. The
        commit SHA cannot answer this, because an earlier ingestion may have stored the same commit.

        Raises:
            RepositoryStorageError: The result is not known. Nothing was changed.
        """
        pending = self._read_pending()
        if pending is not None:
            committed = was_committed(pending.transaction_id)
            if committed is None:
                raise RepositoryStorageError(
                    "The result of an interrupted ingestion cannot be determined, so both copies "
                    f"of the repository were kept. See the recovery steps for {self.pending.name} "
                    "in the README."
                )
            logger.warning(
                "%s an interrupted ingestion of %s at commit %s",
                "Finishing" if committed else "Undoing",
                self._url,
                pending.commit_sha,
            )
            self._settle(pending, keep_new=committed)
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

    def replace(self, new: Path, commit_sha: str, transaction_id: str) -> None:
        """Move a new repository into place and keep the old one until :meth:`finish`.

        ``transaction_id`` names the open transaction whose result decides which one stays.
        """
        if self.pending.exists():
            raise RepositoryStorageError("Another ingestion of this repository is not finished.")
        pending = _Pending(
            operation_id=self._operation_id,
            transaction_id=transaction_id,
            url=self._url,
            commit_sha=commit_sha,
            had_previous=self.path.exists(),
        )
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
        self._settle_own(keep_new=False)

    def finish(self) -> None:
        """Delete the old repository after the database confirmed the commit."""
        self._settle_own(keep_new=True)

    def _settle_own(self, keep_new: bool) -> None:
        """Settle the attempt of this object, and never one that another process started."""
        pending = self._read_pending()
        if pending is not None and pending.operation_id == self._operation_id:
            self._settle(pending, keep_new)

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
