"""Reading of source files from a fetched repository.

Files are read from Git objects and never written to disk, so a path is only a label and a link
is never followed. See ADR 0008.
"""

import hashlib
import os
import shutil
import subprocess
import threading
from collections.abc import Generator, Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import IO

from app.config import Settings
from app.ingestion.deadline import Deadline, IndexingTimeoutError
from app.ingestion.file_filter import SkipReason, content_skip_reason, path_skip_reason
from app.ingestion.languages import detect_language
from app.ingestion.repository_fetch import (
    BYTES_PER_MB,
    CREATION_FLAGS,
    FetchedRepository,
    git_environment,
    stop_process_tree,
)

READ_SIZE = 64 * 1024
# Git writes at most 99 bytes before a path: mode, type, a SHA-256 object name and a 64-bit size.
MAX_DETAILS_BYTES = 99
SYMBOLIC_LINK_MODE = b"120000"
SUBMODULE_MODE = b"160000"


class RepositoryReadError(Exception):
    """The files could not be read. The message can be shown to users."""


class RepositoryReadTimeoutError(IndexingTimeoutError, RepositoryReadError):
    """The time limit passed while files were read."""


class SourceLimitError(RepositoryReadError):
    """The repository has more files or more source than a limit allows."""


@dataclass(frozen=True, slots=True)
class IncludedFile:
    """A source file to index. The size and hashes describe the exact bytes in the commit.

    ``content`` are these bytes. Never collect the files of a commit, because all of them together
    can need much memory.
    """

    path: str
    path_sha256: str
    language: str
    size_bytes: int
    sha256: str
    line_count: int
    content: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class SkippedFile:
    """A file that is not indexed.

    Bytes in ``path`` that are not UTF-8 are shown as ``\\xNN``, so two paths can look the same.
    ``path_sha256`` is calculated from the original bytes and tells them apart.
    """

    path: str
    path_sha256: str
    reason: SkipReason


@dataclass(frozen=True, slots=True)
class _Entry:
    mode: bytes
    object_id: bytes
    size: int
    path: bytes


def read_files(
    repository: FetchedRepository, settings: Settings, deadline: Deadline
) -> Generator[IncludedFile | SkippedFile]:
    """Yield every file of the commit in the byte order of its path.

    Files are yielded one at a time, because a small hostile repository can list billions of
    paths. A limit can be exceeded after some files were yielded. Discard them in that case,
    because the repository is rejected as a whole. Close the generator to stop Git early.

    Reading stops at the deadline, which includes the time that the caller needs for each file.

    Raises:
        SourceLimitError: The files exceed a limit for their number or total size.
        RepositoryReadTimeoutError: Reading took too long.
        RepositoryReadError: Git failed or returned an invalid file list.
    """
    return _read_files(
        repository,
        excluded_files=settings.excluded_files,
        deadline=deadline,
        max_file_bytes=settings.max_file_mb * BYTES_PER_MB,
        max_files=settings.max_included_files,
        max_source_bytes=settings.max_source_mb * BYTES_PER_MB,
        max_skipped_files=settings.max_skipped_files,
    )


def _read_files(
    repository: FetchedRepository,
    *,
    excluded_files: Sequence[str],
    deadline: Deadline,
    max_file_bytes: int,
    max_files: int,
    max_source_bytes: int,
    max_skipped_files: int,
) -> Generator[IncludedFile | SkippedFile]:
    file_count = 0
    skipped_count = 0
    source_bytes = 0
    with _GitReader(repository, deadline) as git:
        # One path may be as long as one file. This bounds the memory for an unfinished path.
        for entry in git.entries(max_path_bytes=max_file_bytes):
            result = _read_entry(git, entry, excluded_files, max_file_bytes)
            if isinstance(result, IncludedFile):
                file_count += 1
                source_bytes += result.size_bytes
                if file_count > max_files:
                    raise SourceLimitError(
                        f"The repository has more than {max_files} source files."
                    )
                if source_bytes > max_source_bytes:
                    raise SourceLimitError(
                        "The repository's source files are larger than the total size limit."
                    )
            else:
                skipped_count += 1
                if skipped_count > max_skipped_files:
                    raise SourceLimitError(
                        f"The repository has more than {max_skipped_files} skipped files."
                    )
            yield result


def _read_entry(
    git: "_GitReader", entry: _Entry, excluded_files: Sequence[str], max_file_bytes: int
) -> IncludedFile | SkippedFile:
    path_sha256 = hashlib.sha256(entry.path).hexdigest()
    try:
        path = entry.path.decode("utf-8")
    except UnicodeDecodeError:
        path = entry.path.decode("utf-8", errors="backslashreplace")
        return SkippedFile(path, path_sha256, SkipReason.INVALID_PATH)

    if entry.mode == SYMBOLIC_LINK_MODE:
        return SkippedFile(path, path_sha256, SkipReason.SYMBOLIC_LINK)
    if entry.mode == SUBMODULE_MODE:
        return SkippedFile(path, path_sha256, SkipReason.SUBMODULE)
    if (reason := path_skip_reason(path, excluded_files)) is not None:
        return SkippedFile(path, path_sha256, reason)
    if entry.size > max_file_bytes:
        return SkippedFile(path, path_sha256, SkipReason.FILE_TOO_LARGE)

    content = git.content(entry)
    if (reason := content_skip_reason(content)) is not None:
        return SkippedFile(path, path_sha256, reason)
    return IncludedFile(
        path=path,
        path_sha256=path_sha256,
        language=detect_language(path),
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        line_count=_count_lines(content),
        content=content,
    )


def _count_lines(content: bytes) -> int:
    """Count lines by LF. Text after the last LF is one more line."""
    return content.count(b"\n") + (content != b"" and not content.endswith(b"\n"))


class _GitReader:
    """Two Git processes for one commit: one lists the files and one returns their content.

    Both are stopped when the deadline passes or the ``with`` block ends.
    """

    def __init__(self, repository: FetchedRepository, deadline: Deadline) -> None:
        self._repository = repository
        self._processes: list[subprocess.Popen[bytes]] = []
        self._expired = threading.Event()
        self._deadline = deadline
        self._timer: threading.Timer | None = None

    def __enter__(self) -> "_GitReader":
        git = shutil.which("git")
        if git is None:
            raise RepositoryReadError("Git is not installed or not on the PATH.")
        try:
            self._list = self._start(
                git, "ls-tree", "-r", "-z", "--long", "--full-tree", self._repository.commit_sha
            )
            self._contents = self._start(git, "cat-file", "--batch")
            # A read from a pipe has no timeout of its own. Stopping Git ends the read. Other steps
            # can use the deadline before this one starts, so ask only now how much time is left.
            self._timer = threading.Timer(self._deadline.remaining(), self._expire)
            self._timer.daemon = True
            self._timer.start()
        except BaseException:
            self._stop()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer.join()
        self._stop()

    def entries(self, max_path_bytes: int) -> Iterator[_Entry]:
        """Yield the files of the commit, checking that their order is strict."""
        previous = b""
        for record in _split_records(_stdout(self._list), max_path_bytes):
            self._check_time()
            entry = _parse_entry(record)
            # Git lists a valid tree in this order. A hostile tree can repeat a path.
            if entry.path <= previous:
                raise RepositoryReadError("The repository contains an invalid file list.")
            previous = entry.path
            yield entry
            self._check_time()
        returncode = self._list.wait()
        self._check_time()
        if returncode != 0:
            raise RepositoryReadError("Git could not list the files of the repository.")

    def content(self, entry: _Entry) -> bytes:
        """Return the bytes of one file. The caller checks its size first."""
        output = _stdout(self._contents)
        expected = b"%s blob %d\n" % (entry.object_id, entry.size)
        try:
            assert self._contents.stdin is not None  # noqa: S101 - opened as a pipe
            self._contents.stdin.write(entry.object_id + b"\n")
            self._contents.stdin.flush()
            header = output.readline(len(expected))
            content = output.read(entry.size + 1) if header == expected else b""
        except OSError:
            # Writing fails when Git has stopped.
            content = b""
        self._check_time()
        # Git adds one line feed after the content.
        if len(content) != entry.size + 1:
            raise RepositoryReadError("Git could not read a file of the repository.")
        return content[:-1]

    def _start(self, git: str, *arguments: str) -> subprocess.Popen[bytes]:
        self._check_time()
        path = self._repository.path
        process = subprocess.Popen(  # noqa: S603 - a fixed command without a shell
            [git, f"--git-dir={path}", *arguments],
            # No protocol is allowed, because reading needs no network.
            env=git_environment(path, protocol=""),
            cwd=path,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            creationflags=CREATION_FLAGS,
        )
        self._processes.append(process)
        return process

    def _check_time(self) -> None:
        if self._expired.is_set() or self._deadline.remaining() == 0:
            raise RepositoryReadTimeoutError

    def _expire(self) -> None:
        self._expired.set()
        self._kill()

    def _kill(self) -> None:
        for process in self._processes:
            if process.poll() is None:
                # The process can end by itself just before it is stopped.
                with suppress(ProcessLookupError):
                    stop_process_tree(process)

    def _stop(self) -> None:
        self._kill()
        for process in self._processes:
            for pipe in (process.stdin, process.stdout):
                if pipe is not None:
                    with suppress(OSError):
                        pipe.close()


def _stdout(process: subprocess.Popen[bytes]) -> IO[bytes]:
    assert process.stdout is not None  # noqa: S101 - opened as a pipe
    return process.stdout


def _split_records(stream: IO[bytes], max_path_bytes: int) -> Iterator[bytes]:
    """Split Git's output at NUL bytes without keeping all of it in memory.

    Finished and unfinished records get the same check, so the result does not depend on how the
    output is split into reads.
    """
    pending = b""
    # os.read returns what is available, while stream.read would wait for a full block.
    while chunk := os.read(stream.fileno(), READ_SIZE):
        *records, pending = (pending + chunk).split(b"\0")
        for record in records:
            _check_record_size(record, max_path_bytes)
            yield record
        _check_record_size(pending, max_path_bytes)
    # An unfinished record means that Git stopped early. Its exit code gives the reason.


def _check_record_size(record: bytes, max_path_bytes: int) -> None:
    """Check a record that may be unfinished. Only the bytes after the first tab are the path."""
    details, _, path = record.partition(b"\t")
    if len(path) > max_path_bytes:
        raise RepositoryReadError("The repository contains a path that is too long.")
    if len(details) > MAX_DETAILS_BYTES:
        raise RepositoryReadError("Git returned an invalid file list.")


def _parse_entry(record: bytes) -> _Entry:
    """Parse ``<mode> <type> <object> <size><TAB><path>``. Only submodules have no size."""
    details, _, path = record.partition(b"\t")
    mode, _, object_id, size = details.split()
    return _Entry(mode, object_id, 0 if size == b"-" else int(size), path)
