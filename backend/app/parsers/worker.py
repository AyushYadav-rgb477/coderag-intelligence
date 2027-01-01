"""The parser process. ``ParserProcess`` starts it with ``python -m app.parsers.worker SECONDS``.

It reads source code from standard input and writes reports to standard output. It only parses the
code and never runs it.
"""

import faulthandler
import os
import sys
from collections.abc import Mapping

from tree_sitter import Parser

from app.parsers.protocol import MAX_RESPONSE_BYTES, READY, read_message, write_message
from app.parsers.report import Diagnostic, DiagnosticCode, ParseOutcome, ParserLanguage
from app.parsers.statements import find_statement_starts
from app.parsers.symbols import SymbolFinder, TooManySymbolsError
from app.parsers.syntax_tree import create_parser, find_problems
from app.parsers.worker_report import NameTooLongError, WorkerReport


def main() -> None:
    # The application enforces the time limit. This longer one only ends a hanging parser whose
    # application is gone. It runs in a native thread, so a parser that blocks Python cannot
    # stop it.
    abandoned_after = 2 * float(sys.argv[1])
    faulthandler.dump_traceback_later(abandoned_after, exit=True)

    # Keep the pipe for responses only. Anything else that gets printed goes nowhere.
    responses = os.fdopen(os.dup(1), "wb", buffering=0)
    with open(os.devnull, "wb") as nowhere:
        os.dup2(nowhere.fileno(), 1)

    parsers = {language: create_parser(language) for language in ParserLanguage}
    write_message(responses, READY, b"")
    while True:
        faulthandler.cancel_dump_traceback_later()
        try:
            number, request = read_message(sys.stdin.buffer)
        except EOFError:
            return  # The application closed the pipe or has ended.
        faulthandler.dump_traceback_later(abandoned_after, exit=True)
        write_message(responses, number, answer(parsers, request))


def answer(parsers: Mapping[ParserLanguage, Parser], request: bytes) -> bytes:
    """Parse one file and return its report as JSON.

    The syntax tree is released here, before the response is sent. Its memory is then free for the
    next file, and a crash while releasing it counts for the file that caused it. Everything that
    needs the tree must happen here, because it cannot leave this process.
    """
    language, _, source = request.partition(b"\n")
    tree = parsers[ParserLanguage(language.decode())].parse(source)
    problems = find_problems(tree)
    symbols = SymbolFinder(tree, source)
    try:
        symbols.run()
    except TooManySymbolsError:
        return _failed(DiagnosticCode.TOO_MANY_SYMBOLS)
    except NameTooLongError:
        return _failed(DiagnosticCode.NAME_TOO_LONG)
    report = WorkerReport(
        outcome=problems.outcome,
        diagnostics=problems.diagnostics,
        diagnostic_count=problems.diagnostic_count,
        definitions=tuple(symbols.definitions),
        imports=tuple(symbols.imports),
        module_names=tuple(symbols.module_names),
        statement_starts=find_statement_starts(tree, source),
    )
    response = report.model_dump_json().encode()
    if len(response) > MAX_RESPONSE_BYTES and report.statement_starts is not None:
        # They only make the splitting of large code better, so do not lose the symbols for them.
        report = report.model_copy(update={"statement_starts": None})
        response = report.model_dump_json().encode()
    if len(response) > MAX_RESPONSE_BYTES:
        return _failed(DiagnosticCode.RESPONSE_TOO_LARGE)
    return response


def _failed(code: DiagnosticCode) -> bytes:
    """Return the report of a file that exceeds a limit. It has no symbols, not only some."""
    report = WorkerReport(
        outcome=ParseOutcome.FAILED,
        diagnostics=(Diagnostic(code=code, range=None),),
        diagnostic_count=1,
        definitions=(),
        imports=(),
        module_names=(),
        statement_starts=None,
    )
    return report.model_dump_json().encode()


if __name__ == "__main__":
    main()
