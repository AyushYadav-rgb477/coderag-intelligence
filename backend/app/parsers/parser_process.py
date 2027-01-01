"""Parsing in a separate process, so that untrusted code cannot take the application down.

Tree-sitter is native code. A crash in it ends its process, and a file can keep it busy for
minutes or need very much memory. Each must cost only the file that caused it. See ADR 0012, and ADR
0017 for the memory limit.
"""

import logging
import os
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import suppress
from pathlib import Path
from threading import Thread
from types import TracebackType
from typing import IO, Self

from pydantic import ValidationError

from app.parsers.memory_limit import MemoryLimitError, limit_memory, memory_limit_bytes
from app.parsers.protocol import (
    MAX_RESPONSE_BYTES,
    READY,
    InvalidMessageError,
    MessageTooLargeError,
    read_message,
    write_message,
)
from app.parsers.report import DiagnosticCode, ParseReport, ParserLanguage
from app.parsers.report_reader import read_report

logger = logging.getLogger(__name__)

BACKEND_ROOT = Path(__file__).resolve().parents[2]
WORKER = ("-m", "app.parsers.worker")

if sys.platform == "win32":
    CREATION_FLAGS = subprocess.CREATE_NO_WINDOW
else:
    CREATION_FLAGS = 0


class ParserProcessError(Exception):
    """The parser process cannot be started or stopped. This is not the fault of a file."""


class ParserProcess:
    """A ``SourceParser`` that keeps one parser process and replaces it when it fails.

    Use it as a context manager, or call ``close``, so that the process ends. Only one thread may
    use it at a time.

    The time limit applies separately to each step: starting the process, parsing one file
    including sending and receiving, and stopping the process.

    The memory limit applies to every process, also to one that replaces another. A process that
    reaches it crashes, so it cannot be told from another crash.

    Raises:
        ValueError: The memory limit is not possible.
    """

    def __init__(self, timeout_seconds: float, memory_limit_mb: int) -> None:
        self._timeout_seconds = timeout_seconds
        self._memory_limit_bytes = memory_limit_bytes(memory_limit_mb)
        self._process: subprocess.Popen[bytes] | None = None
        self._thread: Thread | None = None
        self._last_number = READY

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        error_type: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def parse(self, source: bytes, language: ParserLanguage) -> ParseReport:
        """Parse one file. If its parser hangs, crashes or answers wrongly, the report says so.

        A file above a limit fails too, but its parser works as intended and is kept.

        Raises:
            ParserProcessError: The parser process could not be started or stopped, or its memory
                could not be limited.
        """
        if self._process is not None and self._process.poll() is not None:
            # It ended while it had nothing to do, so this file is not the reason.
            logger.warning("The parser process ended between two files.")
            self.close()
        if self._process is None:
            self._start()

        self._last_number += 1
        number = self._last_number
        request = language.value.encode() + b"\n" + source

        def exchange(requests: IO[bytes], responses: IO[bytes]) -> tuple[int, bytes]:
            write_message(requests, number, request)
            return read_message(responses, MAX_RESPONSE_BYTES)

        try:
            answered, content = self._run(exchange)
            if answered != number:
                raise InvalidMessageError("The response belongs to another request.")
            report = read_report(content, source)
        except TimeoutError:
            code = DiagnosticCode.TIMEOUT
        except (EOFError, OSError):
            code = DiagnosticCode.PARSER_CRASHED
        except MessageTooLargeError:
            code = DiagnosticCode.RESPONSE_TOO_LARGE
        except (InvalidMessageError, ValidationError):
            code = DiagnosticCode.INVALID_RESPONSE
        except BaseException:
            # For example Ctrl+C. The response could still arrive and must not reach the next file.
            self.close()
            raise
        else:
            return report
        logger.warning("The parser process failed (%s) and is replaced.", code.value)
        self.close()
        return ParseReport.failed(code)

    def close(self) -> None:
        """Stop the parser process. It holds no data that would need an orderly end."""
        process, thread = self._process, self._thread
        self._process = self._thread = None
        if process is None:
            return
        # Windows can refuse this for a process that is already ending. The wait below then decides.
        with suppress(PermissionError):
            process.kill()
        try:
            process.wait(self._timeout_seconds)
        except subprocess.TimeoutExpired:
            raise ParserProcessError("The parser process could not be stopped.") from None
        if thread is not None:
            # The end of the process closed its side of the pipes, which ends a blocked read or
            # write. Closing them here before that would not be safe.
            thread.join(self._timeout_seconds)
            if thread.is_alive():
                raise ParserProcessError("The pipes of the parser process are still in use.")
        for stream in (process.stdin, process.stdout):
            assert stream is not None  # noqa: S101 - both are always pipes
            stream.close()

    def _start(self) -> None:
        # The process handles hostile input, so it does not get the variables of the application,
        # which can hold secrets.
        environment: dict[str, str] = {}
        executable = sys.executable
        if sys.platform == "win32":
            environment["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
            # In a virtual environment, python.exe starts the real Python as a second process, and
            # stopping the first might leave the second. So start the real one directly. The
            # variable makes it use the virtual environment. multiprocessing does the same.
            executable = sys._base_executable  # type: ignore[attr-defined]
            environment["__PYVENV_LAUNCHER__"] = sys.executable
        try:
            self._process = subprocess.Popen(  # noqa: S603 - a fixed command without a shell
                [executable, *WORKER, str(self._timeout_seconds)],
                bufsize=0,
                cwd=BACKEND_ROOT,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=CREATION_FLAGS,
            )
        except OSError as error:
            raise ParserProcessError("The parser process could not be started.") from error
        try:
            # Before the process gets source code, and even before it has loaded the parser.
            limit_memory(self._process, self._memory_limit_bytes)
            ready = self._run(lambda _, responses: read_message(responses, max_bytes=0))
            if ready != (READY, b""):
                raise InvalidMessageError("The first message is not the expected one.")
        except MemoryLimitError as error:
            self.close()
            raise ParserProcessError(
                "The memory of the parser process could not be limited, so it was stopped."
            ) from error
        except (EOFError, OSError, InvalidMessageError) as error:  # OSError includes TimeoutError
            self.close()
            raise ParserProcessError(
                "The parser process did not start correctly. Its memory limit may be too low. To "
                "see other reasons, run "
                f"'python -m app.parsers.worker {self._timeout_seconds}' in the backend folder."
            ) from error
        except BaseException:
            self.close()
            raise

    def _run[Result](self, action: Callable[[IO[bytes], IO[bytes]], Result]) -> Result:
        """Use the pipes in another thread, because reading or writing a pipe can block forever.

        Raises ``TimeoutError`` at the time limit. The thread then ends when ``close`` stops the
        process.
        """
        process = self._process
        assert process is not None  # noqa: S101 - callers have started it
        requests, responses = process.stdin, process.stdout
        assert requests is not None and responses is not None  # noqa: S101 - both are always pipes
        result: Future[Result] = Future()

        def run() -> None:
            try:
                result.set_result(action(requests, responses))
            except BaseException as error:  # Passed on to the waiting thread.
                result.set_exception(error)

        self._thread = Thread(target=run, name="parser-pipes", daemon=True)
        self._thread.start()
        return result.result(self._timeout_seconds)
