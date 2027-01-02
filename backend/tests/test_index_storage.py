"""Tests for the symbols and chunks that an ingestion stores, and for when it stores nothing.

They use a local Git repository in place of GitHub, and a real PostgreSQL server. ``test_ingestion``
covers the locks, the folders and the stored files.
"""

import hashlib
import subprocess
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Self

import pytest
from chunk_helpers import chunker, parse
from git_helpers import git
from index_helpers import StoredFile, StoredIndex, contents, read_index
from ingestion_helpers import (
    URL,
    assert_unlocked,
    end_session,
    file_ids,
    file_versions,
    ids,
    lose_connection,
    other_engine,
    rows,
    stored_commit,
)
from local_ingestion import fetch_from
from sqlalchemy import Connection, Engine, event, func, select
from sqlalchemy.exc import OperationalError

from app.chunking.chunker import Chunker, TokenLimitError
from app.chunking.chunks import (
    CHUNKER_VERSION,
    ChunkKind,
    FileVersion,
    content_hash,
    embedding_text,
)
from app.chunking.limits import DEFAULT_TARGET_TOKENS
from app.chunking.splitter import SplitPlace
from app.config import Settings
from app.database.batches import BATCH_ROWS, BatchWriter
from app.database.ingestion import current_transaction_id, store_files
from app.database.models import FileChunk
from app.ingestion import pipeline
from app.ingestion.__main__ import FAILED, main
from app.ingestion.deadline import Deadline, IndexingTimeoutError
from app.ingestion.file_filter import SkipReason
from app.ingestion.file_processing import ProcessedFile
from app.ingestion.pipeline import IngestionResult
from app.ingestion.repository_files import IncludedFile, SkippedFile
from app.ingestion.repository_storage import RepositoryStorage
from app.ingestion.repository_url import parse_repository_url
from app.parsers.parser_process import ParserProcess, ParserProcessError
from app.parsers.report import (
    FILE_LEVEL_CODES,
    MAX_STATEMENT_STARTS,
    DiagnosticCode,
    ParseOutcome,
    ParseReport,
    ParserLanguage,
)

REPOSITORY = parse_repository_url(URL)
MODULE = b'''"""Module."""
import os.path as p, sys
from ..pkg import (a as b, c)
from . import *

LIMIT: int = 3
type Alias = int
if LIMIT:
    fallback = 1


@decorator
@other(1)
class Outer(Base):
    """Outer."""

    field = 1

    @property
    def value(self): return 1

    @value.setter
    def value(self, new):
        async def inner():
            import json
        return inner


async def run():
    """Run."""
    return 1
'''
FILES: dict[str, bytes] = {
    "src/module.py": MODULE,
    "src/windows.py": MODULE.replace(b"\n", b"\r\n"),
    "src/gr\u00f6\u00dfe.py": "text = 'gr\u00f6\u00dfe \U0001f600'\n".encode(),
    "src/broken.py": b"def good():\n    pass\n\ndef bad(:\n    pass\n",
    "src/long.py": b"def long():\n" + b"    call(first, second, third)\n" * 400,
    "src/empty.py": b"",
    "README.md": b"# Title\n\nSome text.\n" * 200,
    "blank.txt": b"\n  \n",
}

type Ingest = Callable[..., IngestionResult]


def commit_files(repository: Path, files: Mapping[str, bytes]) -> str:
    """Commit exactly these files."""
    git(repository, "rm", "-r", "--quiet", "--ignore-unmatch", ".")
    for name, content in files.items():
        (repository / name).parent.mkdir(parents=True, exist_ok=True)
        (repository / name).write_bytes(content)
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "--allow-empty", "--message", "Change files")
    return git(repository, "rev-parse", "HEAD")


def expected(
    commit_sha: str, files: Mapping[str, bytes], target: int = DEFAULT_TARGET_TOKENS
) -> StoredIndex:
    """What the parser and the chunker give for these files without any storage."""
    result = {}
    for path, source in files.items():
        report = parse(source) if path.endswith(".py") else None
        version = FileVersion(REPOSITORY, path, commit_sha)
        found = chunker(target).chunk_file(version, source, report)
        has_starts = None
        if report is not None:
            has_starts = report.statement_starts is not None
            report = report.model_copy(update={"statement_starts": None})
        result[path] = StoredFile(report, has_starts, found)
    return StoredIndex(commit_sha, CHUNKER_VERSION, target, result)


def state(engine: Engine) -> Any:
    return rows(engine), ids(engine), file_versions(engine), contents(engine)


def git_bytes(repository: Path, commit_sha: str, path: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repository), "cat-file", "blob", f"{commit_sha}:{path}"],
        check=True,
        capture_output=True,
    ).stdout


def test_everything_about_a_file_is_stored(ingest: Ingest, engine: Engine, source: Path) -> None:
    sha = commit_files(source, FILES)

    result = ingest()

    want = expected(sha, FILES)
    assert read_index(engine, REPOSITORY) == want
    reports = [file.report for file in want.files.values() if file.report is not None]
    summary = result.files
    assert summary.included == len(FILES)
    assert summary.outcomes == {ParseOutcome.COMPLETE: 5, ParseOutcome.PARTIAL: 1}
    assert summary.fallbacks == {}
    assert summary.diagnostics == sum(report.diagnostic_count for report in reports) > 0
    assert summary.definitions == sum(len(report.definitions) for report in reports)
    assert summary.imports == sum(len(report.imports) for report in reports)
    assert summary.module_names == sum(len(report.module_names) for report in reports)
    assert summary.chunks == sum(len(file.chunks) for file in want.files.values())


def test_chunks_lead_back_to_the_exact_source(
    ingest: Ingest, engine: Engine, source: Path, storage: RepositoryStorage
) -> None:
    sha = commit_files(source, FILES)
    ingest()

    index = read_index(engine, REPOSITORY)
    assert index is not None
    for path, file in index.files.items():
        # The bytes come from the repository that the ingestion keeps.
        content = git_bytes(storage.path, sha, path)
        assert content == FILES[path]
        covered = bytearray(content)
        for chunk in file.chunks:
            spans = [(span.start_byte, span.end_byte) for span in chunk.spans]
            assert content_hash(content, spans) == chunk.content_hash
            used = embedding_text(chunk, content)
            assert hashlib.sha256(used.encode()).hexdigest() == chunk.embedding_input_hash
            for start, end in spans:
                covered[start:end] = b" " * (end - start)
        # Only white space is in no chunk.
        assert covered.strip() == b""


def test_header_that_was_shortened_is_stored(ingest: Ingest, engine: Engine, source: Path) -> None:
    path = "/".join(["folder_name"] * 12) + "/x.py"
    sha = commit_files(source, {path: b"x = 1\n"})
    ingest(chunk_target_tokens=64)

    index = read_index(engine, REPOSITORY)
    assert index == expected(sha, {path: b"x = 1\n"}, 64)
    [chunk] = index.files[path].chunks
    assert chunk.has_short_header
    assert chunk.header.path != path


def test_same_commit_twice_gives_the_same_index(
    ingest: Ingest, engine: Engine, source: Path
) -> None:
    commit_files(source, FILES)
    first = ingest()
    before = state(engine)

    second = ingest()

    assert second.files == first.files
    assert state(engine) == before


def test_only_the_latest_indexed_commit_has_chunks(
    ingest: Ingest, engine: Engine, source: Path, storage: RepositoryStorage
) -> None:
    files_of_b = {"src/module.py": MODULE + b"\nnew = 1\n", "other.py": b"y = 2\n"}
    a = commit_files(source, FILES)
    ingest()
    files_before = {row for row in rows(engine) if row[1] == a}
    index_of_a = contents(engine)
    b = commit_files(source, files_of_b)

    ingest()

    assert read_index(engine, REPOSITORY) == expected(b, files_of_b)
    # The older commit keeps its files.
    assert {row for row in rows(engine) if row[1] == a} == files_before

    # The commit is older and has the lower ID, so neither can decide which one is indexed.
    ingest(a)
    assert read_index(engine, REPOSITORY) == expected(a, FILES)
    assert contents(engine) == index_of_a
    assert stored_commit(storage) == a


def test_identity_of_a_chunk_is_the_same_in_another_commit(
    ingest: Ingest, engine: Engine, source: Path
) -> None:
    def chunk() -> Any:
        columns = (FileChunk.file_id, FileChunk.identity, FileChunk.content_hash)
        with engine.connect() as connection:
            return connection.execute(select(*columns)).one()

    commit_files(source, {"a.py": b"def f(): return 1\n"})
    ingest()
    before = chunk()
    commit_files(source, {"a.py": b"def f(): return 2\n"})
    ingest()
    after = chunk()

    assert before.identity == after.identity
    assert before.content_hash != after.content_hash
    assert before.file_id != after.file_id


def test_two_repositories_have_their_own_index(
    ingest: Ingest, engine: Engine, source: Path, settings: Settings
) -> None:
    other = "https://github.com/owner/other"
    first = commit_files(source, {"a.py": b"x = 1\n"})
    ingest()
    second = commit_files(source, {"b.py": b"y = 1\n"})

    pipeline.ingest_repository(other, None, settings, engine)

    assert read_index(engine, REPOSITORY) == expected(first, {"a.py": b"x = 1\n"})
    index = read_index(engine, parse_repository_url(other))
    assert index is not None
    assert (index.commit_sha, set(index.files)) == (second, {"b.py"})


@pytest.mark.parametrize("files", [{}, {"image.png": b"\x89PNG\0"}], ids=["no files", "skipped"])
def test_empty_index_is_different_from_none(
    files: dict[str, bytes], ingest: Ingest, engine: Engine, source: Path
) -> None:
    assert read_index(engine, REPOSITORY) is None
    commit_files(source, FILES)
    ingest()
    sha = commit_files(source, files)

    result = ingest()

    assert read_index(engine, REPOSITORY) == StoredIndex(
        sha, CHUNKER_VERSION, DEFAULT_TARGET_TOKENS, {}
    )
    assert (result.files.included, result.files.chunks) == (0, 0)
    assert {name for name, found in contents(engine).items() if found} == {"repository_indexes"}


def test_changed_target_replaces_all_chunks(ingest: Ingest, engine: Engine, source: Path) -> None:
    sha = commit_files(source, FILES)
    large = ingest()
    files = file_ids(engine)

    small = ingest(chunk_target_tokens=64)

    assert small.files.chunks > large.files.chunks
    assert read_index(engine, REPOSITORY) == expected(sha, FILES, 64)
    assert file_ids(engine) == files

    ingest()
    assert read_index(engine, REPOSITORY) == expected(sha, FILES)


def test_file_that_becomes_skipped_loses_its_symbols_and_chunks(
    ingest: Ingest, engine: Engine, source: Path
) -> None:
    sha = commit_files(source, FILES)
    ingest()
    files = file_ids(engine)

    ingest(excluded_files=("src",))

    left = {path: content for path, content in FILES.items() if not path.startswith("src/")}
    assert read_index(engine, REPOSITORY) == expected(sha, left)
    assert file_ids(engine) == files


class FakeParser:
    """Takes the place of ``ParserProcess`` and answers every file the same way."""

    def __init__(self, answer: ParseReport | Exception, on_start: bool = False) -> None:
        self.answer = answer
        self.on_start = on_start

    def __call__(self, *_: object) -> Self:
        return self

    def __enter__(self) -> Self:
        if self.on_start and isinstance(self.answer, Exception):
            raise self.answer
        return self

    def __exit__(self, *_: object) -> None:
        pass

    def parse(self, source: bytes, language: ParserLanguage) -> ParseReport:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize("code", sorted(FILE_LEVEL_CODES))
def test_file_that_cannot_be_parsed_is_stored_as_text(
    code: DiagnosticCode,
    ingest: Ingest,
    engine: Engine,
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = {"a.py": MODULE, "b.md": b"text\n"}
    sha = commit_files(source, files)
    report = ParseReport.failed(code)
    monkeypatch.setattr(pipeline, "ParserProcess", FakeParser(report))

    result = ingest()

    index = read_index(engine, REPOSITORY)
    assert index is not None
    version = FileVersion(REPOSITORY, "a.py", sha)
    fallback = chunker(DEFAULT_TARGET_TOKENS).chunk_file(version, MODULE, report)
    assert index.files["a.py"] == StoredFile(report, False, fallback)
    assert {chunk.kind for chunk in fallback} == {ChunkKind.TEXT}
    # Nothing else can be confused with it: another language has no outcome at all.
    assert index.files["b.md"].report is None
    assert result.files.outcomes == {ParseOutcome.FAILED: 1}
    assert result.files.fallbacks == {code: 1}


def test_missing_places_of_statements_are_stored(
    ingest: Ingest, engine: Engine, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without them, large code is split at lines. The chunks alone do not show that."""
    commit_files(source, {"a.py": b"x = 1\n"})
    report = parse(b"x = 1\n")
    assert report.statement_starts == ()
    stored = []
    for starts in ((), None):
        answer = report.model_copy(update={"statement_starts": starts})
        monkeypatch.setattr(pipeline, "ParserProcess", FakeParser(answer))
        ingest()
        stored.append(contents(engine)["indexed_files"])

    assert stored[0] != stored[1]


def test_file_with_too_many_statements_is_marked_and_split_at_lines(
    ingest: Ingest, engine: Engine, source: Path
) -> None:
    files = {
        "many.py": b"f()\n" * (MAX_STATEMENT_STARTS + 2),
        "few.py": b"f()\n" * 2000,
        "one.py": b"f()\n",
        "a.md": b"text\n",
    }
    sha = commit_files(source, files)

    result = ingest()

    index = read_index(engine, REPOSITORY)
    assert index == expected(sha, files)
    assert {path: file.has_statement_starts for path, file in index.files.items()} == {
        "many.py": False,
        "few.py": True,
        "one.py": True,
        "a.md": None,
    }
    places = {
        path: {chunk.split_place for chunk in index.files[path].chunks[1:]}
        for path in ("many.py", "few.py")
    }
    assert places == {"many.py": {SplitPlace.LINE}, "few.py": {SplitPlace.STATEMENT}}
    # The file is complete, so only this number tells that its chunks are of lower quality.
    assert result.files.outcomes == {ParseOutcome.COMPLETE: 3}
    assert result.files.line_splitting == 1


def start_error(monkeypatch: pytest.MonkeyPatch, _: Engine) -> type[Exception]:
    fake = FakeParser(ParserProcessError("The parser cannot be started."), on_start=True)
    monkeypatch.setattr(pipeline, "ParserProcess", fake)
    return ParserProcessError


def later_start_error(monkeypatch: pytest.MonkeyPatch, _: Engine) -> type[Exception]:
    """The process, or its memory limit, fails only when a file is parsed."""
    fake = FakeParser(ParserProcessError("The memory limit cannot be set."))
    monkeypatch.setattr(pipeline, "ParserProcess", fake)
    return ParserProcessError


def chunker_error(monkeypatch: pytest.MonkeyPatch, _: Engine) -> type[Exception]:
    original = Chunker.chunk_file

    def fail(self: Chunker, file: FileVersion, *arguments: Any) -> Any:
        if file.path == "z.py":
            raise TokenLimitError("A chunk is too large.")
        return original(self, file, *arguments)

    monkeypatch.setattr(Chunker, "chunk_file", fail)
    return TokenLimitError


def on_insert_of_chunks(engine: Engine, number: int, action: Callable[[Connection], None]) -> None:
    """Do something before the nth statement that inserts chunks."""
    seen: list[None] = []

    def watch(connection: Connection, _: Any, statement: str, *__: object) -> None:
        if statement.startswith("INSERT INTO chunks"):
            seen.append(None)
            if len(seen) == number:
                action(connection)

    event.listen(engine, "before_cursor_execute", watch)


def statement_error(_: pytest.MonkeyPatch, engine: Engine) -> type[Exception]:
    def fail(connection: Connection) -> None:
        connection.exec_driver_sql("SET LOCAL statement_timeout = 1")
        connection.exec_driver_sql("SELECT pg_sleep(1)")

    on_insert_of_chunks(engine, 3, fail)
    return OperationalError


def lost_connection(_: pytest.MonkeyPatch, engine: Engine) -> type[Exception]:
    on_insert_of_chunks(engine, 3, lambda connection: end_session(engine, connection))
    return OperationalError


def rejected_commit(monkeypatch: pytest.MonkeyPatch, engine: Engine) -> type[Exception]:
    monkeypatch.setattr(pipeline, "_commit", lose_connection(engine, stored=False))
    return OperationalError


@pytest.mark.parametrize("ingested_before", [False, True])
@pytest.mark.parametrize(
    "failure",
    [
        start_error,
        later_start_error,
        chunker_error,
        statement_error,
        lost_connection,
        rejected_commit,
    ],
)
def test_failure_keeps_the_index_of_the_commit_before(
    failure: Callable[[pytest.MonkeyPatch, Engine], type[Exception]],
    ingested_before: bool,
    ingest: Ingest,
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    b = None
    if ingested_before:
        commit_files(source, FILES)
        ingest()
        files_of_b = {"src/module.py": MODULE + b"\nnew = 1\n"}
        b = commit_files(source, files_of_b)
        ingest()
        assert read_index(engine, REPOSITORY) == expected(b, files_of_b)
    before = state(engine)
    # Enough rows for several batches before the failure.
    many = {f"{n}.py": b"def f():\n    pass\n" * 200 for n in range(6)}
    commit_files(source, many | {"z.py": b"x = 1\n"})

    with monkeypatch.context() as patch:
        error = failure(patch, engine)
        with pytest.raises(error):
            ingest()

    assert state(engine) == before
    assert stored_commit(storage) == b
    assert_unlocked(engine, storage)


def test_connection_lost_after_the_commit_is_a_success(
    ingest: Ingest, engine: Engine, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit_files(source, FILES)
    ingest()
    files = {"new.py": MODULE}
    sha = commit_files(source, files)
    monkeypatch.setattr(pipeline, "_commit", lose_connection(engine, stored=True))

    ingest()

    assert read_index(engine, REPOSITORY) == expected(sha, files)


def test_old_index_is_visible_until_the_commit(
    ingest: Ingest, engine: Engine, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = commit_files(source, FILES)
    ingest()
    b = commit_files(source, {"new.py": MODULE})
    seen: list[StoredIndex | None] = []

    def commit(connection: Connection) -> None:
        other = other_engine(engine)
        seen.append(read_index(other, REPOSITORY))
        connection.commit()
        seen.append(read_index(other, REPOSITORY))
        other.dispose()

    monkeypatch.setattr(pipeline, "_commit", commit)
    ingest()

    assert seen == [expected(a, FILES), expected(b, {"new.py": MODULE})]


class CountedDeadline(Deadline):
    """Passes after a number of checks instead of a time."""

    checks = 0
    allowed: int | None = None

    def check(self) -> None:
        type(self).checks += 1
        if type(self).checks == type(self).allowed:
            raise IndexingTimeoutError


def test_deadline_between_any_steps_changes_nothing(
    ingest: Ingest,
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old = commit_files(source, {"old.py": b"x = 1\n"})
    ingest()
    before = state(engine)
    commit_files(source, {"a.py": b"def f():\n    pass\n" * 400, "b.md": b"text\n"})
    monkeypatch.setattr(CountedDeadline, "checks", 0)
    monkeypatch.setattr(CountedDeadline, "allowed", None)
    monkeypatch.setattr(pipeline, "Deadline", CountedDeadline)

    # Count the checks of an ingestion that fails at the last moment.
    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "_commit", lose_connection(engine, stored=False))
        with pytest.raises(OperationalError):
            ingest()
    checks = CountedDeadline.checks
    # Two files with two checks each, two batches, the old index, the cleanup, before and after
    # the transaction ID is read, and after the folders are replaced.
    assert checks >= 11

    for number in range(1, checks + 1):
        monkeypatch.setattr(CountedDeadline, "checks", 0)
        monkeypatch.setattr(CountedDeadline, "allowed", number)
        with pytest.raises(IndexingTimeoutError):
            ingest()
        assert CountedDeadline.checks == number
        assert state(engine) == before
        assert stored_commit(storage) == old
    assert_unlocked(engine, storage)


def test_folders_are_not_replaced_after_the_deadline(
    ingest: Ingest,
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The time can pass while the database returns the ID of the transaction."""
    old = commit_files(source, {"old.py": b"x = 1\n"})
    ingest()
    before = state(engine)
    commit_files(source, {"new.py": b"y = 1\n"})
    monotonic = time.monotonic
    passed = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: monotonic() + passed[0])
    replace = RepositoryStorage.replace
    replaced: list[str] = []

    def slow_transaction_id(connection: Connection) -> str:
        transaction_id = current_transaction_id(connection)
        passed[0] = 601.0
        return transaction_id

    def record(self: RepositoryStorage, new: Path, commit_sha: str, transaction_id: str) -> None:
        replaced.append(commit_sha)
        replace(self, new, commit_sha, transaction_id)

    monkeypatch.setattr(pipeline, "current_transaction_id", slow_transaction_id)
    monkeypatch.setattr(RepositoryStorage, "replace", record)

    with pytest.raises(IndexingTimeoutError):
        ingest(index_timeout_seconds=600)

    assert passed == [601.0]
    assert replaced == []
    assert state(engine) == before
    assert stored_commit(storage) == old
    assert_unlocked(engine, storage)


@pytest.mark.parametrize("files", [1, 3])
def test_slow_chunking_ends_at_the_time_limit(
    files: int,
    ingest: Ingest,
    engine: Engine,
    source: Path,
    storage: RepositoryStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The step that is running finishes first. This also holds for the last file."""
    commit_files(source, {f"{number}.md": b"text\n" for number in range(files)})
    original = Chunker.chunk_file
    calls: list[None] = []

    def slow(self: Chunker, *arguments: Any) -> Any:
        calls.append(None)
        time.sleep(1.5)
        return original(self, *arguments)

    monkeypatch.setattr(Chunker, "chunk_file", slow)
    with pytest.raises(IndexingTimeoutError, match="CODERAG_INDEX_TIMEOUT_SECONDS"):
        ingest(index_timeout_seconds=1)

    assert len(calls) == 1
    assert rows(engine) == []
    assert stored_commit(storage) is None
    assert_unlocked(engine, storage)


def test_fetching_does_not_use_the_time_for_indexing(
    ingest: Ingest, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetch = fetch_from(source)

    def slow(*arguments: Any) -> Any:
        result = fetch(*arguments)
        time.sleep(2.5)
        return result

    monkeypatch.setattr(pipeline, "fetch_repository", slow)
    commit_files(source, {"a.md": b"text\n"})

    assert ingest(index_timeout_seconds=2).files.chunks == 1


def test_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    limit = Deadline(5)

    clock[0] = 104.5
    assert limit.remaining() == 0.5
    limit.check()
    for clock[0] in (105.0, 200.0):
        assert limit.remaining() == 0
        with pytest.raises(IndexingTimeoutError):
            limit.check()


class Recorder(Deadline):
    """Notes how many rows each batch wrote. Every batch checks the deadline first."""

    def __init__(self) -> None:
        super().__init__(60)
        self.batches: list[list[dict[str, Any]]] = [[]]

    def check(self) -> None:
        self.batches.append([])

    def watch(self, engine: Engine) -> None:
        def record(_: Any, __: Any, statement: str, values: Any, ___: Any, many: bool) -> None:
            if statement.startswith("INSERT INTO") and "seen_files" not in statement:
                self.batches[-1].extend(values if many else [values])

        event.listen(engine, "before_cursor_execute", record)


def processed(path: str, source: bytes) -> ProcessedFile:
    digest = hashlib.sha256(source).hexdigest()
    path_hash = hashlib.sha256(path.encode()).hexdigest()
    file = IncludedFile(path, path_hash, "python", len(source), digest, source.count(b"\n"), source)
    report = parse(source)
    version = FileVersion(REPOSITORY, path, "a" * 40)
    return ProcessedFile(
        file, report, chunker(DEFAULT_TARGET_TOKENS).chunk_file(version, source, report)
    )


def store(
    engine: Engine, files: list[ProcessedFile | SkippedFile], max_bytes: int
) -> list[list[dict[str, Any]]]:
    recorder = Recorder()
    recorder.watch(engine)
    with engine.connect() as connection:
        store_files(
            connection,
            URL,
            "a" * 40,
            files,
            max_batch_bytes=max_bytes,
            target_tokens=DEFAULT_TARGET_TOKENS,
            deadline=recorder,
        )
        connection.commit()
    # The first two entries are the repository and its index. The last one is the cleanup.
    return recorder.batches[2:-1]


@pytest.mark.parametrize("max_bytes", [2**20, 2000])
def test_rows_of_all_tables_share_the_limits_of_a_batch(max_bytes: int, engine: Engine) -> None:
    sources = {
        "large.py": b"def function():\n    import module\n" * 700,
        "small.py": b"x = 1\n",
    }
    skipped = SkippedFile("image.png", "0" * 64, SkipReason.BINARY)

    batches = store(engine, [skipped, *(processed(*item) for item in sources.items())], max_bytes)

    sizes = [
        sum(
            len(value.encode())
            for row in batch
            for name, value in row.items()
            if isinstance(value, str) and name not in ("kind", "language", "skip_reason", "code")
        )
        for batch in batches
    ]
    assert max(len(batch) for batch in batches) <= BATCH_ROWS
    assert max(sizes) <= max_bytes
    if max_bytes == 2**20:
        assert [len(batch) for batch in batches[:-1]] == [BATCH_ROWS] * (len(batches) - 1)
        assert len(batches) > 3
    else:
        assert max(len(batch) for batch in batches) < BATCH_ROWS
    index = read_index(engine, REPOSITORY)
    assert index == expected("a" * 40, sources)


def test_batch_of_the_last_row_belongs_to_the_right_file(engine: Engine) -> None:
    """Every possible place where a batch can end gives the same result."""
    sources = {"a.py": MODULE, "b.py": MODULE}
    files: list[ProcessedFile | SkippedFile] = [processed(*item) for item in sources.items()]
    for max_bytes in (1, 20, 50, 100, 300):
        batches = store(engine, files, max_bytes)
        assert len(batches) > 1
        assert read_index(engine, REPOSITORY) == expected("a" * 40, sources)


def test_writer_without_rows_writes_nothing(engine: Engine) -> None:
    with engine.connect() as connection:
        BatchWriter(connection, 0, 1, Deadline(0)).flush()


@pytest.fixture
def command_line(settings: Settings, engine: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.ingestion.__main__.Settings", lambda: settings)


@pytest.mark.usefixtures("command_line")
def test_command_reports_degraded_files(
    source: Path, engine: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        "good.py": b"import os\nx = 1\ndef f(): pass\n",
        "broken.py": b"def bad(:\n    pass\n",
        "large.py": b"x = 1\n" * 10_001,
        "many.py": b"f()\n" * (MAX_STATEMENT_STARTS + 2),
    }
    commit_files(source, files)

    assert main([URL]) == 0

    output = capsys.readouterr().out
    assert "Parsed:     4 files (2 complete, 1 partial, 1 failed)\n" in output
    assert "Symbols:    " in output
    assert " 1 imports, 1 module-level names\n" in output
    assert "Warning: 1 files have syntax errors" in output
    assert "Warning: 1 files have too many statements or symbols" in output
    assert "Warning: 1 files could not be parsed" in output
    assert "(too_many_symbols: 1)" in output
    with engine.connect() as connection:
        chunks = connection.execute(select(func.count()).select_from(FileChunk)).scalar_one()
    assert f"Chunks:     {chunks}\n" in output


@pytest.mark.usefixtures("command_line")
def test_command_has_no_warning_without_problems(
    source: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit_files(source, {"good.py": b"x = 1\n"})

    assert main([URL]) == 0

    output = capsys.readouterr().out
    assert "Problems:   0\n" in output
    assert "Warning" not in output


@pytest.mark.usefixtures("command_line")
@pytest.mark.parametrize(
    "error", [IndexingTimeoutError(), ParserProcessError("The parser cannot be started.")]
)
def test_command_explains_why_nothing_was_stored(
    error: Exception,
    source: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(pipeline, "ParserProcess", FakeParser(error))

    assert main([URL]) == FAILED

    assert str(error) in capsys.readouterr().err


def test_parser_process_is_stopped_before_the_commit(
    ingest: Ingest, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    close, commit = ParserProcess.close, pipeline._commit

    def closed(self: ParserProcess) -> None:
        events.append("close")
        close(self)

    def committed(connection: Connection) -> None:
        events.append("commit")
        commit(connection)

    monkeypatch.setattr(ParserProcess, "close", closed)
    monkeypatch.setattr(pipeline, "_commit", committed)
    ingest()

    assert events == ["close", "commit"]
