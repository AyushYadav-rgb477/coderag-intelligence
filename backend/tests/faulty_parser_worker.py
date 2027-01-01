"""The real parser process, with faults that tests choose through the source code.

Tests start this file instead of ``app.parsers.worker``. Its arguments are a file to lock while the
process lives, and the time limit.
"""

import ctypes
import json
import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from malformed_answers import MALFORMED
from tree_sitter import Parser

from app.ingestion.file_lock import file_lock
from app.parsers import worker
from app.parsers.protocol import HEADER, MARKER, MAX_RESPONSE_BYTES, Writer
from app.parsers.protocol import write_message as real_write_message
from app.parsers.report import ParserLanguage

real_answer = worker.answer
fault = b""

# Reports that follow the JSON format but cannot be about the file. Their first line is line 1.
IMPOSSIBLE_REPORTS = {
    b"wrong line": (b"syntax_error", 0, 1, 2, 2),
    b"wide missing token": (b"missing_token", 0, 1, 1, 1),
}

SMALL = 8 * 1024

WRONG_STATEMENTS = {
    b"wrong statements": b"[" + b",".join([b'"x"'] * 400_000) + b"]",
    b"too many statements": json.dumps(list(range(1, 50_002))).encode(),
}


def hang() -> None:
    """Block inside native code without releasing the GIL, so that no Python code can run."""
    if sys.platform == "win32":
        ctypes.PyDLL("kernel32").Sleep(60_000)
    else:
        ctypes.PyDLL(None).sleep(60)


def answer(parsers: Mapping[ParserLanguage, Parser], request: bytes) -> bytes:
    global fault
    fault = request.partition(b"\n")[2].removeprefix(b"# fault: ").partition(b"\n")[0]
    if fault == b"crash":
        ctypes.string_at(0)  # Reads address 0, a real native crash.
    if fault == b"hang":
        hang()
    if fault == b"exit":
        os._exit(0)
    if fault == b"exception":
        raise MemoryError
    if fault == b"print":
        print("noise", flush=True)
        os.write(1, b"noise")
    if fault == b"not json":
        return b"hello"
    if fault == b"own parent":
        report = real_answer(parsers, b"python\n#\ndef f(): pass")
        return report.replace(b'"parent":null', b'"parent":0')
    if fault == b"largest answer":
        return b" " * MAX_RESPONSE_BYTES
    if fault == b"answer over the limit":
        return b" " * (MAX_RESPONSE_BYTES + 1)
    if fault in WRONG_STATEMENTS:
        report = real_answer(parsers, b"python\npass")
        return report.replace(
            b'"statement_starts":[]', b'"statement_starts":' + WRONG_STATEMENTS[fault]
        )
    if (name := fault.decode()) in MALFORMED:
        return MALFORMED[name](SMALL)
    if fault in IMPOSSIBLE_REPORTS:
        return (
            b'{"outcome": "partial", "diagnostic_count": 1, "diagnostics": [{"code": "%b", '
            b'"range": {"start_byte": %d, "end_byte": %d, "start_line": %d, "end_line": %d}}], '
            b'"definitions": [], "imports": [], "module_names": [], "statement_starts": null}'
        ) % IMPOSSIBLE_REPORTS[fault]
    return real_answer(parsers, request)


def write_message(stream: Writer, number: int, content: bytes) -> None:
    good = HEADER.pack(MARKER, number, len(content)) + content
    data = {
        b"wrong number": HEADER.pack(MARKER, number + 1, len(content)) + content,
        b"wrong marker": HEADER.pack(b"XXXX", number, len(content)) + content,
        b"too large": HEADER.pack(MARKER, number, 2**32 - 1) + content,
        b"cut and exit": good[:-5],
        b"cut and hang": good[:-5],
        b"cut header": good[:7],
    }.get(fault)
    if data is None:
        real_write_message(stream, number, content)
    else:
        stream.write(memoryview(data))
    if fault in {b"cut and exit", b"cut header", b"answer and exit"}:
        os._exit(0)
    if fault in {b"cut and hang", b"answer and hang"}:
        time.sleep(60)


if __name__ == "__main__":
    vars(worker).update(answer=answer, write_message=write_message)
    with file_lock(Path(sys.argv.pop(1))):
        worker.main()
