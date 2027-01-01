"""Tests for the memory limit of the parser process.

Most of them use a small limit, so that a small file reaches it quickly.
"""

import os
import subprocess
import sys
from collections.abc import Iterator
from typing import Any

import pytest

from app.parsers import memory_limit, parser_process
from app.parsers.memory_limit import (
    DEFAULT_MEMORY_MB,
    MAX_MEMORY_MB,
    MemoryLimitError,
    limit_memory,
    memory_limit_bytes,
)
from app.parsers.parser_process import ParserProcess, ParserProcessError
from app.parsers.protocol import write_message
from app.parsers.report import DiagnosticCode, ParseOutcome, ParseReport, ParserLanguage

type Worker = subprocess.Popen[bytes]

PYTHON = ParserLanguage.PYTHON
SECONDS = 20
MB = 1024 * 1024

# The parser needs about 30 MB without a file, and about 400 bytes for each byte of this file.
SMALL_LIMIT_MB = 64
NESTED = b"[" * 150_000 + b"]" * 150_000
CRASHED = ParseReport.failed(DiagnosticCode.PARSER_CRASHED)

# Limits the application itself before it uses the parser, as a system service could do. It prints
# the outcome of the nested file and then of a small one.
LIMITED_APPLICATION = """
import sys
from app.parsers import memory_limit
from app.parsers.parser_process import ParserProcess
from app.parsers.report import ParserLanguage

outer, inner = int(sys.argv[1]), int(sys.argv[2])
if sys.platform == "win32":
    import ctypes
    from types import SimpleNamespace
    memory_limit.kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    itself = SimpleNamespace(_handle=memory_limit.kernel32.GetCurrentProcess())
    memory_limit.limit_memory(itself, outer * 1024 * 1024)
else:
    import resource
    resource.setrlimit(resource.RLIMIT_DATA, (outer * 1024 * 1024,) * 2)
with ParserProcess(20, inner) as parser:
    for source in (b"[" * 150_000 + b"]" * 150_000, b"pass"):
        print(parser.parse(source, ParserLanguage.PYTHON).outcome.value, flush=True)
"""


@pytest.fixture
def limited() -> Iterator[ParserProcess]:
    with ParserProcess(SECONDS, SMALL_LIMIT_MB) as process:
        yield process


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[Worker]:
    """All parser processes that the test starts."""
    processes: list[Worker] = []
    real_popen = subprocess.Popen

    def popen(*arguments: Any, **options: Any) -> Worker:
        processes.append(real_popen(*arguments, **options))
        return processes[-1]

    monkeypatch.setattr(subprocess, "Popen", popen)
    return processes


def assert_setup_fails(started: list[Worker], message: str) -> None:
    """Without a confirmed limit there is no parser, and nothing of it is left."""
    started.clear()
    with ParserProcess(SECONDS, SMALL_LIMIT_MB) as parser:
        with pytest.raises(ParserProcessError, match="could not be limited") as error:
            parser.parse(b"pass", PYTHON)
        assert parser._process is None
        assert parser._thread is None

    assert isinstance(error.value.__cause__, MemoryLimitError)
    assert message in str(error.value.__cause__)
    (process,) = started
    assert process.returncode is not None
    assert process.stdin is not None and process.stdin.closed
    assert process.stdout is not None and process.stdout.closed


def test_limit_in_bytes() -> None:
    assert memory_limit_bytes(1) == 1_048_576
    assert memory_limit_bytes(DEFAULT_MEMORY_MB) == 536_870_912
    assert memory_limit_bytes(MAX_MEMORY_MB) <= sys.maxsize < (MAX_MEMORY_MB + 1) * MB


@pytest.mark.parametrize("megabytes", [0, -1, MAX_MEMORY_MB + 1, 2**64])
def test_impossible_limit_is_rejected(megabytes: int) -> None:
    """-1 would mean no limit on Linux."""
    with pytest.raises(ValueError, match="memory limit"):
        ParserProcess(SECONDS, megabytes)


def test_largest_possible_limit_is_accepted() -> None:
    with ParserProcess(SECONDS, MAX_MEMORY_MB) as parser:
        assert parser.parse(b"pass", PYTHON).outcome is ParseOutcome.COMPLETE


def test_files_at_the_limit_cost_only_themselves(
    limited: ParserProcess,
    started: list[Worker],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three in a row, so every new process must get the limit again."""
    limits: list[tuple[int, int]] = []

    def record(process: Worker, limit_bytes: int) -> None:
        limit_memory(process, limit_bytes)
        limits.append((process.pid, limit_bytes))

    monkeypatch.setattr(parser_process, "limit_memory", record)

    assert [limited.parse(NESTED, PYTHON) for _ in range(3)] == [CRASHED] * 3
    assert [process.returncode is not None for process in started] == [True] * 3

    for _ in range(2):
        assert limited.parse(b"pass", PYTHON).outcome is ParseOutcome.COMPLETE
    assert len(started) == 4
    assert limits == [(process.pid, SMALL_LIMIT_MB * MB) for process in started]


def test_application_is_not_limited(limited: ParserProcess) -> None:
    assert limited.parse(NESTED, PYTHON) == CRASHED
    assert limited.parse(b"pass", PYTHON).outcome is ParseOutcome.COMPLETE

    assert len(b"x" * (3 * SMALL_LIMIT_MB * MB)) == 3 * SMALL_LIMIT_MB * MB


@pytest.mark.parametrize(
    "source",
    [b"f(x)\n" * 200_000, b"[" * 2**19 + b"]" * 2**19, b"T = [" + b"1," * 500_000 + b"]"],
    ids=["short lines", "nested lists", "long list"],
)
def test_large_valid_files_fit_into_the_default_limit(source: bytes) -> None:
    with ParserProcess(SECONDS, DEFAULT_MEMORY_MB) as parser:
        assert parser.parse(source, PYTHON).outcome is ParseOutcome.COMPLETE


def test_too_low_limit_is_an_error_at_the_start() -> None:
    with (
        ParserProcess(SECONDS, 1) as parser,
        pytest.raises(ParserProcessError, match="memory limit may be too low"),
    ):
        parser.parse(b"pass", PYTHON)


@pytest.mark.parametrize(
    ("outer", "inner", "outcomes"),
    [(1024, SMALL_LIMIT_MB, ["failed", "complete"]),
     (96, DEFAULT_MEMORY_MB, ["failed", "complete"]),
     (1024, DEFAULT_MEMORY_MB, ["complete", "complete"])],
    ids=["ours is stricter", "the existing one is stricter", "both are high enough"],
)  # fmt: skip
def test_strictest_limit_counts_if_the_application_has_one(
    outer: int, inner: int, outcomes: list[str]
) -> None:
    """On Windows, the application runs inside another job object."""
    result = subprocess.run(
        [sys.executable, "-c", LIMITED_APPLICATION, str(outer), str(inner)],
        env=os.environ | {"PYTHONPATH": str(parser_process.BACKEND_ROOT)},
        capture_output=True,
        text=True,
        timeout=3 * SECONDS,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == outcomes


def test_failed_setup_leaves_nothing_behind(
    monkeypatch: pytest.MonkeyPatch, started: list[Worker]
) -> None:
    def refuse(process: Worker, limit_bytes: int) -> None:
        raise MemoryLimitError("refused")

    monkeypatch.setattr(parser_process, "limit_memory", refuse)
    assert_setup_fails(started, "refused")


def test_source_is_sent_only_after_the_limit_is_confirmed(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []

    def limit(process: Worker, limit_bytes: int) -> None:
        limit_memory(process, limit_bytes)
        events.append("limit")

    def write(*arguments: Any) -> None:
        events.append("source")
        write_message(*arguments)

    monkeypatch.setattr(parser_process, "limit_memory", limit)
    monkeypatch.setattr(parser_process, "write_message", write)
    with ParserProcess(SECONDS, SMALL_LIMIT_MB) as parser:
        parser.parse(b"pass", PYTHON)

    assert events == ["limit", "source"]


if sys.platform == "win32":

    @pytest.mark.parametrize(
        "function",
        ["CreateJobObjectW", "SetInformationJobObject", "AssignProcessToJobObject",
         "QueryInformationJobObject", "IsProcessInJob"],
    )  # fmt: skip
    def test_every_refusal_of_windows_is_an_error(
        monkeypatch: pytest.MonkeyPatch, started: list[Worker], function: str
    ) -> None:
        jobs: list[int] = []
        closed: list[int] = []
        create, close = memory_limit.kernel32.CreateJobObjectW, memory_limit.kernel32.CloseHandle

        def create_job(*arguments: Any) -> int:
            jobs.append(create(*arguments))
            return jobs[-1]

        def close_handle(handle: int) -> int:
            closed.append(handle)
            return int(close(handle))

        monkeypatch.setattr(memory_limit.kernel32, "CreateJobObjectW", create_job)
        monkeypatch.setattr(memory_limit.kernel32, "CloseHandle", close_handle)
        monkeypatch.setattr(memory_limit.kernel32, function, lambda *arguments: 0)

        assert_setup_fails(started, "refused")

        assert closed == jobs

    @pytest.mark.parametrize("function", ["QueryInformationJobObject", "IsProcessInJob"])
    def test_unconfirmed_limit_is_an_error_on_windows(
        monkeypatch: pytest.MonkeyPatch, started: list[Worker], function: str
    ) -> None:
        """The function reports success, but it does not say that the limit is in place."""
        monkeypatch.setattr(memory_limit.kernel32, function, lambda *arguments: 1)
        assert_setup_fails(started, "not confirm")

    def test_ended_process_cannot_be_limited() -> None:
        with subprocess.Popen([sys.executable, "-c", ""], stdout=subprocess.PIPE) as process:
            process.wait(SECONDS)
            with pytest.raises(MemoryLimitError, match="refused"):
                limit_memory(process, MB)

else:
    import resource

    UNLIMITED = resource.RLIM_INFINITY

    def test_soft_and_hard_limit_are_set(limited: ParserProcess) -> None:
        before = resource.getrlimit(resource.RLIMIT_DATA)
        limited.parse(b"pass", PYTHON)

        assert limited._process is not None
        limits = resource.prlimit(limited._process.pid, resource.RLIMIT_DATA)
        assert limits == (SMALL_LIMIT_MB * MB, SMALL_LIMIT_MB * MB)
        assert resource.getrlimit(resource.RLIMIT_DATA) == before

    @pytest.mark.parametrize(
        ("existing", "expected"),
        [
            ((UNLIMITED, UNLIMITED), (100 * MB, 100 * MB)),
            ((60 * MB, UNLIMITED), (60 * MB, 100 * MB)),
            ((60 * MB, 80 * MB), (60 * MB, 80 * MB)),
            ((60 * MB, 200 * MB), (60 * MB, 100 * MB)),
            ((200 * MB, 300 * MB), (100 * MB, 100 * MB)),
        ],
    )
    def test_stricter_limits_stay(existing: tuple[int, int], expected: tuple[int, int]) -> None:
        with subprocess.Popen(
            [sys.executable, "-c", "input()"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as process:
            resource.prlimit(process.pid, resource.RLIMIT_DATA, existing)

            limit_memory(process, 100 * MB)

            assert resource.prlimit(process.pid, resource.RLIMIT_DATA) == expected
            process.kill()

    def test_missing_resource_module_is_an_error(
        monkeypatch: pytest.MonkeyPatch, started: list[Worker]
    ) -> None:
        monkeypatch.setitem(sys.modules, "resource", None)
        assert_setup_fails(started, "no way")

    @pytest.mark.parametrize("name", ["prlimit", "RLIMIT_DATA"])
    def test_missing_function_is_an_error(
        monkeypatch: pytest.MonkeyPatch, started: list[Worker], name: str
    ) -> None:
        """For example on macOS, which has the module but not this function."""
        monkeypatch.delattr(resource, name)
        assert_setup_fails(started, "no way")

    @pytest.mark.parametrize("error", [PermissionError, ProcessLookupError, ValueError])
    def test_every_refusal_of_linux_is_an_error(
        monkeypatch: pytest.MonkeyPatch,
        started: list[Worker],
        error: type[Exception],
    ) -> None:
        def refuse(*arguments: Any) -> None:
            raise error

        monkeypatch.setattr(resource, "prlimit", refuse)
        assert_setup_fails(started, "refused")

    def test_unconfirmed_limit_is_an_error_on_linux(
        monkeypatch: pytest.MonkeyPatch, started: list[Worker]
    ) -> None:
        monkeypatch.setattr(resource, "prlimit", lambda *arguments: (UNLIMITED, UNLIMITED))
        assert_setup_fails(started, "not confirm")
