"""Tests for the parser process: normal use, crashes, hangs, wrong answers and cleanup."""

import io
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from malformed_answers import MALFORMED

from app.ingestion.file_lock import FileLockedError, file_lock
from app.parsers import parser_process
from app.parsers.memory_limit import DEFAULT_MEMORY_MB
from app.parsers.parser_process import ParserProcess, ParserProcessError
from app.parsers.protocol import HEADER, InvalidMessageError, read_message, write_message
from app.parsers.report import (
    MAX_SYMBOLS,
    DiagnosticCode,
    ParseOutcome,
    ParseReport,
    ParserLanguage,
    SourceParser,
)
from app.parsers.report_reader import read_report

PYTHON = ParserLanguage.PYTHON
FAULTY_WORKER = Path(__file__).with_name("faulty_parser_worker.py")
COMPLETE = ParseReport(
    outcome=ParseOutcome.COMPLETE, diagnostics=(), diagnostic_count=0, statement_starts=()
)

# The limit of tests that wait for it. It must be long enough to start Python on a busy computer,
# because it applies to the start too. Other tests use a longer one, which costs them no time.
TIMEOUT_SECONDS = 5
PATIENT_SECONDS = 20
# The parser process ends itself after twice the limit. Anything faster is the application's work.
WATCHDOG_SECONDS = 2 * TIMEOUT_SECONDS

# Starts a parser, gives it a file and waits forever. Its arguments are the lock file and the code.
APPLICATION = """
import sys, threading, time
from pathlib import Path
from app.parsers import parser_process
from app.parsers.memory_limit import DEFAULT_MEMORY_MB
from app.parsers.report import ParserLanguage
worker, lock, timeout, code = sys.argv[1:]
parser_process.WORKER = (worker, lock)
parser = parser_process.ParserProcess(float(timeout), 512)
parser.parse(b"", ParserLanguage.PYTHON)
if code:
    threading.Timer(1, print, ["ready"], {"flush": True}).start()
    parser.parse(code.encode(), ParserLanguage.PYTHON)
print("ready", flush=True)
time.sleep(60)
"""


@pytest.fixture(scope="module")
def parser() -> Iterator[ParserProcess]:
    """The real parser process, shared by the tests that do not break it."""
    with ParserProcess(PATIENT_SECONDS, DEFAULT_MEMORY_MB) as process:
        yield process


@pytest.fixture
def lock_path(tmp_path: Path) -> Path:
    """A file that the faulty parser process keeps locked while it lives."""
    return tmp_path / "process.lock"


@pytest.fixture
def faulty(monkeypatch: pytest.MonkeyPatch, lock_path: Path) -> Iterator[ParserProcess]:
    monkeypatch.setattr(parser_process, "WORKER", (str(FAULTY_WORKER), str(lock_path)))
    with ParserProcess(PATIENT_SECONDS, DEFAULT_MEMORY_MB) as process:
        yield process


@pytest.fixture
def impatient(faulty: ParserProcess) -> Iterator[ParserProcess]:
    """Like ``faulty``, for tests that reach the time limit."""
    with ParserProcess(TIMEOUT_SECONDS, DEFAULT_MEMORY_MB) as process:
        yield process


def running(process: ParserProcess) -> subprocess.Popen[bytes]:
    assert process._process is not None
    return process._process


def fails_with(process: ParserProcess, fault: str) -> DiagnosticCode:
    """Parse a file with a fault. Check its report, and that the next file is not affected."""
    assert process.parse(b"pass\n", PYTHON) == COMPLETE
    old = running(process)

    report = process.parse(f"# fault: {fault}\n".encode(), PYTHON)

    assert report.outcome is ParseOutcome.FAILED
    assert report.diagnostic_count == len(report.diagnostics) == 1
    assert report.diagnostics[0].range is None
    assert old.returncode is not None
    assert process.parse(b"pass\n", PYTHON) == COMPLETE
    assert running(process) is not old
    return report.diagnostics[0].code


def first_line(process: subprocess.Popen[str], seconds: float) -> str:
    """Wait for a line of output. After the time limit, stop the process and return no text."""
    assert process.stdout is not None
    timer = threading.Timer(seconds, process.kill)
    timer.start()
    try:
        return process.stdout.readline()
    finally:
        timer.cancel()


def is_locked(path: Path) -> bool:
    try:
        with file_lock(path):
            return False
    except FileLockedError:
        return True


def test_parses_files_in_one_process(parser: ParserProcess) -> None:
    source_parser: SourceParser = parser

    assert source_parser.parse(b"if x:\n    pass\n", PYTHON) == COMPLETE
    process = running(parser)
    report = source_parser.parse(b"x = 1\ny = ) 2\n", PYTHON)

    assert report.outcome is ParseOutcome.PARTIAL
    assert [(item.code, item.range and item.range.start_line) for item in report.diagnostics] == [
        (DiagnosticCode.SYNTAX_ERROR, 2)
    ]
    assert running(parser) is process


@pytest.mark.parametrize(
    ("source", "outcome"),
    [
        (b"", ParseOutcome.COMPLETE),
        (b"\n\r\n\x1a", ParseOutcome.PARTIAL),
        (b"\xef\xbb\xbfx = 1\r\n", ParseOutcome.COMPLETE),
        ("名前 = '🙂'\n".encode(), ParseOutcome.COMPLETE),
        (b"\xff\xfe\x00", ParseOutcome.PARTIAL),
        (b"CRP1" * 100, ParseOutcome.COMPLETE),
        (b"python\npython\n", ParseOutcome.COMPLETE),
        (b"pass  \n" * 140_000, ParseOutcome.COMPLETE),
        (b"[" * 1024 * 1024, ParseOutcome.PARTIAL),
    ],
    ids=["empty", "blank", "bom", "unicode", "binary", "marker", "language", "1 MB", "nested"],
)
def test_source_bytes_arrive_unchanged(
    parser: ParserProcess, source: bytes, outcome: ParseOutcome
) -> None:
    assert parser.parse(source, PYTHON).outcome is outcome


def test_source_is_not_executed(parser: ParserProcess, tmp_path: Path) -> None:
    path = tmp_path / "created"

    assert parser.parse(f"open({str(path)!r}, 'w')\n".encode(), PYTHON) == COMPLETE

    assert not path.exists()


def test_reports_contain_no_source(parser: ParserProcess) -> None:
    report = parser.parse(b"password = ) hunter2 $ hunter2\n", PYTHON)

    assert report.outcome is ParseOutcome.PARTIAL
    assert "hunter2" not in report.model_dump_json()


def test_difficult_files_do_not_affect_the_next_one(parser: ParserProcess) -> None:
    size = 256 * 1024
    difficult = [b"[" * (size // 2) + b"]" * (size // 2), b"f'{" * (size // 3), b"pass\n" * size]
    parser.parse(b"", PYTHON)
    process = running(parser)

    for source in difficult * 3:
        assert parser.parse(source[:size], PYTHON).outcome is not ParseOutcome.FAILED
        assert parser.parse(b"pass\n", PYTHON) == COMPLETE

    assert running(parser) is process


@pytest.mark.parametrize("fault", ["crash", "exit", "exception", "cut and exit", "cut header"])
def test_crash_costs_only_one_file(faulty: ParserProcess, fault: str) -> None:
    assert fails_with(faulty, fault) is DiagnosticCode.PARSER_CRASHED


@pytest.mark.parametrize("fault", ["hang", "cut and hang"])
def test_application_stops_a_hanging_parser(impatient: ParserProcess, fault: str) -> None:
    impatient.parse(b"", PYTHON)

    started = time.monotonic()
    report = impatient.parse(f"# fault: {fault}\n".encode(), PYTHON)
    seconds = time.monotonic() - started

    assert report == ParseReport.failed(DiagnosticCode.TIMEOUT)
    assert TIMEOUT_SECONDS <= seconds < WATCHDOG_SECONDS - 1
    assert impatient.parse(b"pass\n", PYTHON) == COMPLETE


def test_parser_that_stops_reading_is_stopped(impatient: ParserProcess) -> None:
    """The source is larger than the buffer of a pipe, so sending it blocks."""
    assert impatient.parse(b"# fault: answer and hang\n", PYTHON) == COMPLETE

    started = time.monotonic()
    report = impatient.parse(b"pass  \n" * 140_000, PYTHON)

    assert report == ParseReport.failed(DiagnosticCode.TIMEOUT)
    assert time.monotonic() - started < WATCHDOG_SECONDS - 1
    assert impatient.parse(b"pass\n", PYTHON) == COMPLETE


@pytest.mark.parametrize(
    "fault",
    [
        "wrong number",
        "wrong marker",
        "not json",
        "largest answer",
        "own parent",
        "wrong line",
        "wide missing token",
        "wrong statements",
        "too many statements",
    ],
)
def test_wrong_answer_costs_only_one_file(faulty: ParserProcess, fault: str) -> None:
    assert fails_with(faulty, fault) is DiagnosticCode.INVALID_RESPONSE


def test_malformed_answers_in_a_row_cost_only_their_files(
    faulty: ParserProcess, caplog: pytest.LogCaptureFixture
) -> None:
    started = []
    for fault in MALFORMED:
        faulty.parse(b"", PYTHON)
        started.append(running(faulty))
        source = f"# fault: {fault}\npassword = 'hunter2'\n".encode()
        assert faulty.parse(source, PYTHON) == ParseReport.failed(DiagnosticCode.INVALID_RESPONSE)
        assert started[-1].returncode is not None

    assert faulty.parse(b"pass\n", PYTHON) == COMPLETE
    assert running(faulty) not in started
    message = "The parser process failed (invalid_response) and is replaced."
    assert [record.getMessage() for record in caplog.records] == [message] * len(MALFORMED)


def test_parser_recovers_after_malformed_answers_without_a_good_one_between(
    faulty: ParserProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each new process then gets the next malformed answer as its first one."""
    started: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def popen(*arguments: Any, **options: Any) -> subprocess.Popen[bytes]:
        started.append(real_popen(*arguments, **options))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", popen)

    for fault in ("empty definitions", "repeated key", "unknown keys"):
        report = faulty.parse(f"# fault: {fault}\n".encode(), PYTHON)
        assert report == ParseReport.failed(DiagnosticCode.INVALID_RESPONSE)

    assert faulty.parse(b"pass\n", PYTHON) == COMPLETE
    assert running(faulty) is started[-1]
    assert [process.returncode is not None for process in started] == [True, True, True, False]


@pytest.mark.parametrize("fault", ["too large", "answer over the limit"])
def test_answer_over_the_limit_is_not_read(faulty: ParserProcess, fault: str) -> None:
    assert fails_with(faulty, fault) is DiagnosticCode.RESPONSE_TOO_LARGE


def test_file_over_a_limit_fails_without_a_new_process(parser: ParserProcess) -> None:
    assert len(parser.parse(b"a = 1\n" * MAX_SYMBOLS, PYTHON).module_names) == MAX_SYMBOLS
    process = running(parser)

    report = parser.parse(b"a = 1\n" * (MAX_SYMBOLS + 1), PYTHON)

    assert report == ParseReport.failed(DiagnosticCode.TOO_MANY_SYMBOLS)
    assert parser.parse(b"", PYTHON) == COMPLETE
    assert running(parser) is process


def test_symbols_arrive_from_the_process(parser: ParserProcess) -> None:
    source = "import os\nclass Größe:\r\n    def f(self): pass\r\n".encode()

    report = parser.parse(source, PYTHON)

    assert [item.qualified_name for item in report.definitions] == ["Größe", "Größe.f"]
    assert [item.range.start_line for item in report.definitions] == [2, 3]
    assert [item.module for item in report.imports] == ["os"]
    assert report.statement_starts == (source.index(b"class"),)


def test_printed_text_does_not_disturb_the_answers(faulty: ParserProcess) -> None:
    assert faulty.parse(b"# fault: print\n", PYTHON) == COMPLETE
    process = running(faulty)
    assert faulty.parse(b"pass\n", PYTHON) == COMPLETE
    assert running(faulty) is process


def test_process_that_ends_between_files_is_not_the_next_files_fault(faulty: ParserProcess) -> None:
    assert faulty.parse(b"# fault: answer and exit\n", PYTHON) == COMPLETE
    running(faulty).wait(PATIENT_SECONDS)

    assert faulty.parse(b"pass\n", PYTHON) == COMPLETE


def test_refused_stop_of_an_ending_process_is_not_an_error(
    faulty: ParserProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows can refuse to stop a process that is already ending."""

    def refuse(process: subprocess.Popen[bytes]) -> None:
        raise PermissionError

    faulty.parse(b"", PYTHON)
    monkeypatch.setattr(subprocess.Popen, "kill", refuse)

    report = faulty.parse(b"# fault: exit\n", PYTHON)

    assert report == ParseReport.failed(DiagnosticCode.PARSER_CRASHED)
    monkeypatch.undo()  # Closing the fixture must be able to stop its process.


def test_interrupted_file_does_not_affect_the_next_one(
    faulty: ParserProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    faulty.parse(b"", PYTHON)
    process = running(faulty)

    def interrupt(*arguments: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(parser_process, "read_report", interrupt)
    with pytest.raises(KeyboardInterrupt):
        faulty.parse(b"", PYTHON)
    assert process.returncode is not None

    monkeypatch.setattr(parser_process, "read_report", read_report)
    assert faulty.parse(b"pass\n", PYTHON) == COMPLETE


@pytest.mark.parametrize(
    "code",
    [
        "import time; time.sleep(60)",
        "raise SystemExit(1)",
        "print('x' * 100, flush=True); import time; time.sleep(60)",
        "import os; os.close(1); import time; time.sleep(60)",
    ],
    ids=["hangs", "ends", "prints", "closes its output"],
)
def test_failed_start_is_an_error(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    monkeypatch.setattr(parser_process, "WORKER", ("-c", code))
    started: list[subprocess.Popen[bytes]] = []
    real_popen = subprocess.Popen

    def popen(*arguments: Any, **options: Any) -> subprocess.Popen[bytes]:
        started.append(real_popen(*arguments, **options))
        return started[-1]

    monkeypatch.setattr(subprocess, "Popen", popen)
    begin = time.monotonic()
    with (
        ParserProcess(2, DEFAULT_MEMORY_MB) as process,
        pytest.raises(ParserProcessError, match="did not start"),
    ):
        process.parse(b"", PYTHON)

    assert time.monotonic() - begin < 4
    assert [item.poll() is not None for item in started] == [True]


def test_missing_program_is_an_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "executable", str(tmp_path / "missing"))
    monkeypatch.setattr(sys, "_base_executable", str(tmp_path / "missing"))

    with (
        ParserProcess(2, DEFAULT_MEMORY_MB) as process,
        pytest.raises(ParserProcessError, match="could not be"),
    ):
        process.parse(b"", PYTHON)


def test_process_gets_no_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "environment"
    code = f"import os; open({str(path)!r}, 'w', encoding='utf-8').write(str(dict(os.environ)))"
    monkeypatch.setenv("CODERAG_DATABASE_PASSWORD", "hunter2")
    monkeypatch.setattr(parser_process, "WORKER", ("-c", code))

    with (
        ParserProcess(PATIENT_SECONDS, DEFAULT_MEMORY_MB) as process,
        pytest.raises(ParserProcessError),
    ):
        process.parse(b"", PYTHON)

    environment = path.read_text(encoding="utf-8")
    assert "hunter2" not in environment
    assert "CODERAG" not in environment


def test_close_ends_the_process(faulty: ParserProcess, lock_path: Path) -> None:
    faulty.close()  # Nothing was started yet.
    faulty.parse(b"", PYTHON)
    assert is_locked(lock_path)

    faulty.close()
    faulty.close()

    assert not is_locked(lock_path)


@pytest.mark.parametrize("fault", ["", "# fault: hang\n"], ids=["idle", "hanging"])
def test_parser_ends_when_the_application_is_killed(lock_path: Path, fault: str) -> None:
    application = subprocess.Popen(
        [sys.executable, "-c", APPLICATION, str(FAULTY_WORKER), str(lock_path),
         str(TIMEOUT_SECONDS), fault],
        env=os.environ | {"PYTHONPATH": str(parser_process.BACKEND_ROOT)},
        stdout=subprocess.PIPE,
        text=True,
    )  # fmt: skip
    with application:
        try:
            assert first_line(application, 2 * WATCHDOG_SECONDS) == "ready\n"
            assert is_locked(lock_path)
        finally:
            application.kill()

    deadline = time.monotonic() + WATCHDOG_SECONDS + 2
    while is_locked(lock_path):
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_waiting_for_a_line_is_bounded() -> None:
    silent = [sys.executable, "-c", "import time; time.sleep(60)"]
    begin = time.monotonic()

    with subprocess.Popen(silent, stdout=subprocess.PIPE, text=True) as process:
        assert first_line(process, 0.5) == ""

    assert time.monotonic() - begin < 10


class SlowStream(io.BytesIO):
    """Accepts and returns one byte at a time, as a pipe is allowed to do."""

    def read(self, size: int | None = -1, /) -> bytes:
        return super().read(min(size or 0, 1))

    def write(self, data: Any, /) -> int:
        return super().write(bytes(data[:1]))


def test_message_survives_partial_reads_and_writes() -> None:
    stream = SlowStream()
    write_message(stream, 2**64 - 1, b"content")
    write_message(stream, 7, b"")
    stream.seek(0)

    assert read_message(stream) == (2**64 - 1, b"content")
    assert read_message(stream) == (7, b"")
    with pytest.raises(EOFError):
        read_message(stream)


def test_every_incomplete_message_is_noticed() -> None:
    stream = io.BytesIO()
    write_message(stream, 1, b"content")
    message = stream.getvalue()

    for size in range(len(message)):
        with pytest.raises(EOFError):
            read_message(io.BytesIO(message[:size]))


def test_message_limit_is_checked_before_reading_the_content() -> None:
    stream = io.BytesIO()
    write_message(stream, 1, b"x" * 11)
    stream.seek(0)

    with pytest.raises(InvalidMessageError, match="larger"):
        read_message(stream, max_bytes=10)
    assert stream.tell() == HEADER.size
