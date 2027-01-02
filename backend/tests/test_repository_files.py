"""Tests for reading files from Git objects. They create local repositories only."""

import hashlib
import os
import subprocess
import time
from collections.abc import Generator
from itertools import islice
from pathlib import Path

import pytest

from app.config import SENSITIVE_FILES, Settings
from app.ingestion import repository_files
from app.ingestion.deadline import Deadline
from app.ingestion.file_filter import SkipReason
from app.ingestion.repository_fetch import FetchedRepository, git_environment
from app.ingestion.repository_files import (
    IncludedFile,
    RepositoryReadError,
    RepositoryReadTimeoutError,
    SkippedFile,
    SourceLimitError,
    _read_files,
    _split_records,
    read_files,
)

MB = 1024 * 1024
FILE = b"100644"
LINK = b"120000"
FOLDER = b"40000"
SUBMODULE = b"160000"
SOME_COMMIT = "1" * 40
LFS_POINTER = b"version https://git-lfs.github.com/spec/v1\noid sha256:12\nsize 3\n"


class Repository:
    """A bare repository whose trees are written directly, so they can also be invalid."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir()
        self.git("init", "--quiet", "--bare", "--template=")

    def git(self, *arguments: str, stdin: bytes = b"") -> str:
        identity = ["-c", "user.name=Test", "-c", "user.email=test@example.com"]
        result = subprocess.run(
            ["git", *identity, *arguments],
            cwd=self.path,
            env=git_environment(self.path, ""),
            input=stdin,
            check=True,
            capture_output=True,
        )
        return result.stdout.decode().strip()

    def blob(self, content: bytes) -> str:
        return self.git("hash-object", "-w", "--stdin", stdin=content)

    def tree(self, *entries: tuple[bytes, bytes, str]) -> str:
        data = b"".join(b"%s %s\0" % (m, name) + bytes.fromhex(sha) for m, name, sha in entries)
        return self.git("hash-object", "-t", "tree", "--literally", "-w", "--stdin", stdin=data)

    def commit(self, tree: str) -> FetchedRepository:
        return FetchedRepository(self.path, self.git("commit-tree", tree, "-m", "Test"))

    def commit_files(self, files: dict[bytes, bytes]) -> FetchedRepository:
        """Commit files in one folder."""
        entries = [(FILE, name, self.blob(content)) for name, content in sorted(files.items())]
        return self.commit(self.tree(*entries))


@pytest.fixture
def repository(tmp_path: Path) -> Repository:
    return Repository(tmp_path / "repository.git")


@pytest.fixture
def processes(monkeypatch: pytest.MonkeyPatch) -> list[subprocess.Popen[bytes]]:
    """The Git processes that the code under test starts."""
    started: list[subprocess.Popen[bytes]] = []
    start = repository_files._GitReader._start

    def record(
        self: repository_files._GitReader, git: str, *arguments: str
    ) -> subprocess.Popen[bytes]:
        process = start(self, git, *arguments)
        started.append(process)
        return process

    monkeypatch.setattr(repository_files._GitReader, "_start", record)
    return started


def read(
    repository: FetchedRepository, *, timeout_seconds: float = 60, max_file_bytes: int = MB
) -> Generator[IncludedFile | SkippedFile]:
    return _read_files(
        repository,
        excluded_files=SENSITIVE_FILES,
        deadline=Deadline(timeout_seconds),
        max_file_bytes=max_file_bytes,
        max_files=5000,
        max_source_bytes=50 * MB,
        max_skipped_files=50_000,
    )


def included(result: IncludedFile | SkippedFile) -> IncludedFile:
    assert isinstance(result, IncludedFile)
    return result


def skipped(path: str, reason: SkipReason, raw_path: bytes | None = None) -> SkippedFile:
    raw_path = path.encode() if raw_path is None else raw_path
    return SkippedFile(path, hashlib.sha256(raw_path).hexdigest(), reason)


def nested(repository: Repository, leaf: str, levels: int) -> str:
    """A tiny repository that lists ten times more paths with every level."""
    tree = leaf
    for _ in range(levels):
        tree = repository.tree(*((FOLDER, b"%d" % number, tree) for number in range(10)))
    return tree


def test_file_is_described_from_its_raw_bytes(repository: Repository) -> None:
    content = b"first = 1\r\nsecond = 2\r\n"

    results = list(
        read_files(repository.commit_files({b"main.py": content}), Settings(), Deadline(60))
    )

    assert results == [
        IncludedFile(
            "main.py",
            hashlib.sha256(b"main.py").hexdigest(),
            "python",
            23,
            hashlib.sha256(content).hexdigest(),
            2,
            content,
        )
    ]


@pytest.mark.parametrize(
    ("content", "lines"),
    [
        (b"", 0),
        (b"a", 1),
        (b"a\n", 1),
        (b"a\nb", 2),
        (b"a\r\nb\r\n", 2),
        (b"\n\n", 2),
        (b"a\rb", 1),
        ("a\u2028b\x0cc".encode(), 1),
    ],
)
def test_lines_are_counted_by_line_feed(content: bytes, lines: int, repository: Repository) -> None:
    [result] = read(repository.commit_files({b"a.txt": content}))

    assert included(result).line_count == lines
    assert included(result).size_bytes == len(content)
    assert included(result).sha256 == hashlib.sha256(content).hexdigest()


def test_repository_attributes_do_not_change_the_content(repository: Repository) -> None:
    files = {b".gitattributes": b"* text eol=crlf ident\n", b"a.py": b"# $Id$\n"}

    results = [included(result) for result in read(repository.commit_files(files))]

    assert results[1].sha256 == hashlib.sha256(b"# $Id$\n").hexdigest()


def test_files_are_in_byte_order_of_the_full_path(repository: Repository) -> None:
    blob = repository.blob(b"text\n")
    folder = repository.tree((FILE, b"z.py", blob))
    # Git sorts the folder "a" as "a/", which is after "a.py" and before "a0.py".
    names = [(FILE, b"B.py", blob), (FILE, b"a.py", blob), (FOLDER, b"a", folder)]
    commit = repository.commit(
        repository.tree(*names, (FILE, b"a0.py", blob), (FILE, "é.py".encode(), blob))
    )

    paths = [result.path for result in read(commit)]

    assert paths == ["B.py", "a.py", "a/z.py", "a0.py", "é.py"]
    assert paths == sorted(paths, key=str.encode)
    assert paths == [result.path for result in read(commit)]


def test_unusual_paths_are_kept(repository: Repository) -> None:
    names = [
        "line\nbreak.py",
        "tab\tname.py",
        'quote".py',
        "back\\slash.py",
        " space .py",
        "-option.py",
        "हिन्दी.py",
        "aux.py",
        "C:drive.py",
    ]

    results = list(read(repository.commit_files({name.encode(): b"x\n" for name in names})))

    assert {included(result).path for result in results} == set(names)


def test_path_hash_uses_the_original_bytes(repository: Repository) -> None:
    names = [b"\\xff.py", "é.py".encode(), "e\u0301.py".encode(), b"\xff.py"]

    results = list(read(repository.commit_files(dict.fromkeys(names, b"x"))))

    assert {result.path_sha256 for result in results} == {
        hashlib.sha256(name).hexdigest() for name in names
    }
    # The first and last names look the same after escaping.
    assert [result.path for result in results].count("\\xff.py") == 2


def test_every_skip_reason_is_recorded(repository: Repository) -> None:
    blob = repository.blob(b"text\n")
    folder = repository.tree((FILE, b"a.js", blob))
    commit = repository.commit(
        repository.tree(
            (FILE, b".env", blob),
            (FILE, b".env.example", blob),
            (FILE, b"big.txt", repository.blob(b"a" * 101)),
            (FILE, b"image.png", repository.blob(b"\x89PNG\0")),
            (FILE, b"latin.txt", repository.blob(b"caf\xe9")),
            (LINK, b"link.py", repository.blob(b"main.py")),
            (FILE, b"model.bin", repository.blob(LFS_POINTER)),
            (FOLDER, b"node_modules", folder),
            (FOLDER, b"public", repository.tree((FOLDER, b"dist", folder))),
            (SUBMODULE, b"sub", SOME_COMMIT),
            (FILE, b"uv.lock", blob),
            (FILE, b"\xff.py", blob),
        )
    )

    results = list(read(commit, max_file_bytes=100))

    assert included(results[1]).path == ".env.example"
    skipped_files = [result for result in results if isinstance(result, SkippedFile)]
    assert skipped_files == [
        skipped(".env", SkipReason.EXCLUDED_BY_CONFIGURATION),
        skipped("big.txt", SkipReason.FILE_TOO_LARGE),
        skipped("image.png", SkipReason.BINARY),
        skipped("latin.txt", SkipReason.NOT_UTF8),
        skipped("link.py", SkipReason.SYMBOLIC_LINK),
        skipped("model.bin", SkipReason.LFS_POINTER),
        skipped("node_modules/a.js", SkipReason.DEPENDENCY),
        skipped("public/dist/a.js", SkipReason.BUILD_OUTPUT),
        skipped("sub", SkipReason.SUBMODULE),
        skipped("uv.lock", SkipReason.GENERATED),
        skipped("\\xff.py", SkipReason.INVALID_PATH, b"\xff.py"),
    ]
    assert {result.reason for result in skipped_files} == set(SkipReason)


@pytest.mark.parametrize("target", ["../../secret.txt", "/etc/passwd", "{outside}"])
def test_link_outside_the_repository_is_not_followed(
    target: str, repository: Repository, tmp_path: Path
) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    link = repository.blob(target.format(outside=outside).encode())

    results = list(read(repository.commit(repository.tree((LINK, b"notes.txt", link)))))

    assert results == [skipped("notes.txt", SkipReason.SYMBOLIC_LINK)]


def test_path_that_leaves_the_repository_is_skipped(repository: Repository) -> None:
    folder = repository.tree((FILE, b"a.py", repository.blob(b"x")))

    results = list(read(repository.commit(repository.tree((FOLDER, b"..", folder)))))

    assert results == [skipped("../a.py", SkipReason.INVALID_PATH)]


@pytest.mark.parametrize("names", [(b"a.py", b"a.py"), (b"b.py", b"a.py")])
def test_repeated_or_unsorted_path_is_rejected(
    names: tuple[bytes, ...], repository: Repository
) -> None:
    blob = repository.blob(b"x")
    commit = repository.commit(repository.tree(*((FILE, name, blob) for name in names)))

    with pytest.raises(RepositoryReadError, match="invalid file list"):
        list(read(commit))


def test_empty_commit_has_no_files(repository: Repository) -> None:
    assert list(read(repository.commit(repository.tree()))) == []


def test_file_size_limit(repository: Repository) -> None:
    commit = repository.commit_files({b"a.txt": b"a" * MB, b"b.txt": b"b" * (MB + 1)})

    exact, larger = read_files(commit, Settings(max_file_mb=1), Deadline(60))

    assert included(exact).size_bytes == MB
    assert larger == skipped("b.txt", SkipReason.FILE_TOO_LARGE)


def test_file_count_limit_counts_only_included_files(repository: Repository) -> None:
    files = {b".env": b"", b"a.py": b"", b"b.py": b"", b"c.bin": b"\0", b"uv.lock": b""}
    commit = repository.commit_files(files)
    assert len(list(read_files(commit, Settings(max_included_files=2), Deadline(60)))) == 5

    commit = repository.commit_files(files | {b"d.py": b""})
    with pytest.raises(SourceLimitError, match="more than 2 source files"):
        list(read_files(commit, Settings(max_included_files=2), Deadline(60)))


def test_skipped_file_limit_counts_only_skipped_files(repository: Repository) -> None:
    files = {b"a.py": b"", b"b.bin": b"\0", b"c.py": b"", b"uv.lock": b""}
    commit = repository.commit_files(files)
    assert len(list(read_files(commit, Settings(max_skipped_files=2), Deadline(60)))) == 4

    commit = repository.commit_files(files | {b".env": b""})
    with pytest.raises(SourceLimitError, match="more than 2 skipped files"):
        list(read_files(commit, Settings(max_skipped_files=2), Deadline(60)))


def test_default_skipped_file_limit(repository: Repository) -> None:
    blob = repository.blob(b"target")
    entries = [(LINK, b"%05d" % number, blob) for number in range(50_001)]

    results = read_files(
        repository.commit(repository.tree(*entries[:-1])), Settings(), Deadline(60)
    )
    assert sum(1 for _ in results) == 50_000
    with pytest.raises(SourceLimitError, match="more than 50000 skipped files"):
        for _ in read_files(repository.commit(repository.tree(*entries)), Settings(), Deadline(60)):
            pass


def test_default_file_count_limit(repository: Repository) -> None:
    blob = repository.blob(b"x\n")
    entries = [(FILE, b"%04d.py" % number, blob) for number in range(5001)]

    assert len(
        list(
            read_files(
                repository.commit(repository.tree(*entries[:5000])), Settings(), Deadline(60)
            )
        )
    ) == (5000)
    with pytest.raises(SourceLimitError, match="more than 5000 source files"):
        list(read_files(repository.commit(repository.tree(*entries)), Settings(), Deadline(60)))


def test_total_size_limit_counts_only_included_files(repository: Repository) -> None:
    half = b"a" * (MB // 2)
    files = {b"a.txt": half, b"b.txt": half, b"c.bin": b"\0" * MB, b"uv.lock": half}
    commit = repository.commit_files(files)
    assert len(list(read_files(commit, Settings(max_source_mb=1), Deadline(60)))) == 4

    commit = repository.commit_files(files | {b"d.txt": b"a"})
    with pytest.raises(SourceLimitError, match="total size limit"):
        list(read_files(commit, Settings(max_source_mb=1), Deadline(60)))


def test_huge_file_list_is_read_lazily(
    repository: Repository, processes: list[subprocess.Popen[bytes]]
) -> None:
    links = repository.tree((LINK, b"link", repository.blob(b"target")))
    results = read(repository.commit(nested(repository, links, levels=12)))

    assert len(list(islice(results, 1000))) == 1000
    assert [process.poll() for process in processes] == [None, None]

    results.close()
    assert len(processes) == 2
    assert None not in [process.poll() for process in processes]


def test_time_limit_stops_git_while_it_sends_nothing(
    repository: Repository, processes: list[subprocess.Popen[bytes]]
) -> None:
    # Git visits a trillion empty folders without listing a single file.
    commit = repository.commit(nested(repository, repository.tree(), levels=12))
    started = time.monotonic()

    with pytest.raises(RepositoryReadTimeoutError):
        list(read(commit, timeout_seconds=1))

    assert time.monotonic() - started < 15
    assert len(processes) == 2
    assert None not in [process.poll() for process in processes]


def test_time_limit_includes_the_caller(repository: Repository) -> None:
    results = read(repository.commit_files({b"a.py": b"", b"b.py": b""}), timeout_seconds=1)
    next(results)
    time.sleep(1.5)

    with pytest.raises(RepositoryReadTimeoutError):
        next(results)


def test_time_before_the_first_file_counts_towards_the_deadline(repository: Repository) -> None:
    results = read_files(repository.commit_files({b"a.py": b""}), Settings(), Deadline(1))
    time.sleep(1.5)

    with pytest.raises(RepositoryReadTimeoutError):
        next(results)


def test_git_that_sends_nothing_stops_at_the_shared_deadline(repository: Repository) -> None:
    """Other steps use the deadline before the first file, such as deleting an old index."""
    commit = repository.commit(nested(repository, repository.tree(), levels=12))
    started = time.monotonic()
    results = read_files(commit, Settings(), Deadline(6))
    time.sleep(5)

    with pytest.raises(RepositoryReadTimeoutError):
        next(results)

    # A limit that starts again with the first file would end after 11 seconds.
    assert time.monotonic() - started < 10


@pytest.mark.parametrize("started_in_time", [0, 1])
def test_git_is_not_started_after_the_deadline(
    started_in_time: int,
    repository: Repository,
    processes: list[subprocess.Popen[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commit = repository.commit_files({b"a.py": b""})
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    results = read_files(commit, Settings(), Deadline(600))
    start = repository_files._GitReader._start

    def start_slowly(
        self: repository_files._GitReader, git: str, *arguments: str
    ) -> subprocess.Popen[bytes]:
        process = start(self, git, *arguments)
        clock[0] = 701.0
        return process

    monkeypatch.setattr(repository_files._GitReader, "_start", start_slowly)
    if started_in_time == 0:
        clock[0] = 701.0

    with pytest.raises(RepositoryReadTimeoutError):
        next(results)

    assert len(processes) == started_in_time
    assert None not in [process.poll() for process in processes]


@pytest.mark.parametrize(
    ("start", "message"), [(b"100644 blob 1 1\t", "too long"), (b"", "invalid file list")]
)
def test_unfinished_record_is_rejected_without_reading_all_of_it(
    start: bytes, message: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repository_files, "READ_SIZE", 10)
    output = tmp_path / "output"
    output.write_bytes(start + b"a" * 10_000)

    with output.open("rb") as stream:
        with pytest.raises(RepositoryReadError, match=message):
            list(_split_records(stream, 100))
        assert os.lseek(stream.fileno(), 0, os.SEEK_CUR) <= 130


@pytest.mark.parametrize("read_size", [1, 64, 64 * 1024])
def test_path_limit_does_not_depend_on_read_size(
    read_size: int, repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repository_files, "READ_SIZE", read_size)
    exact = repository.commit_files({b"a" * 100: b"x", b"b.py": b"x"})
    longer = repository.commit_files({b"a" * 101: b"x", b"b.py": b"x"})

    paths = [included(result).path for result in read(exact, max_file_bytes=100)]

    assert paths == ["a" * 100, "b.py"]
    with pytest.raises(RepositoryReadError, match="too long"):
        list(read(longer, max_file_bytes=100))


@pytest.mark.parametrize(("length", "accepted"), [(100, True), (101, False)])
def test_every_read_boundary_gives_the_same_records(
    length: int, accepted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The path contains a tab, which also separates the path from Git's details.
    details = b"100644 blob " + b"1" * 40 + b"       1\t"
    records = [details + b"a.py", details + b"b\t".ljust(length, b"c"), details + b"d.py"]
    output = tmp_path / "output"
    output.write_bytes(b"".join(record + b"\0" for record in records))
    expected = (records, False) if accepted else (records[:1], True)

    for read_size in range(1, output.stat().st_size + 1):
        monkeypatch.setattr(repository_files, "READ_SIZE", read_size)
        received = []
        rejected = False
        with output.open("rb") as stream:
            try:
                for record in _split_records(stream, 100):
                    received.append(record)
            except RepositoryReadError:
                rejected = True
        assert (received, rejected) == expected, f"read size {read_size}"


def test_missing_commit_gives_a_clear_error(repository: Repository) -> None:
    with pytest.raises(RepositoryReadError, match="could not list"):
        list(read(FetchedRepository(repository.path, SOME_COMMIT)))


def test_unreadable_file_gives_a_clear_error(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = repository.commit_files({b"a.py": b"text"})
    parse = repository_files._parse_entry

    def wrong_object(record: bytes) -> repository_files._Entry:
        entry = parse(record)
        return repository_files._Entry(entry.mode, b"1" * 40, entry.size, entry.path)

    monkeypatch.setattr(repository_files, "_parse_entry", wrong_object)
    with pytest.raises(RepositoryReadError, match="could not read"):
        list(read(commit))


def test_missing_git_gives_a_clear_error(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit = repository.commit_files({b"a.py": b""})
    monkeypatch.setattr("shutil.which", lambda _: None)

    with pytest.raises(RepositoryReadError, match="Git is not installed"):
        list(read(commit))
