"""An exclusive lock on a file, held by the operating system.

The lock belongs to the open file, so the operating system releases it when the process ends, even
after a crash. The file itself means nothing and is never deleted: if one process deleted it while
another one opens it, both could hold a lock, each on its own file.

This is only reliable on a local disk. See ADR 0010.
"""

import errno
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

if sys.platform == "win32":
    import msvcrt

    BUSY_ERRORS = {errno.EACCES}

    def _lock(descriptor: int) -> None:
        # Locks the first byte. Windows allows this in an empty file.
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)

    def _unlock(descriptor: int) -> None:
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    BUSY_ERRORS = {errno.EACCES, errno.EAGAIN}

    def _lock(descriptor: int) -> None:
        # flock, because lockf locks are lost when the process closes any other handle of the file.
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(descriptor: int) -> None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)


class FileLockedError(Exception):
    """Another process, or another part of this one, holds the lock."""


@contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Hold the lock on a file, which is created if it does not exist. Never wait for it.

    Raises:
        FileLockedError: The lock is held already.
        OSError: The file cannot be opened, or its disk does not support locks.
    """
    # Python does not pass this file on to programs that it starts, so Git cannot keep the lock.
    # Nothing is written or read, so the position stays at the first byte.
    with path.open("ab", buffering=0) as file:
        file.seek(0)
        try:
            _lock(file.fileno())
        except OSError as error:
            if error.errno in BUSY_ERRORS:
                raise FileLockedError(path) from error
            raise
        try:
            yield
        finally:
            _unlock(file.fileno())
