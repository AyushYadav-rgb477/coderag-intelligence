"""The parser process. ``ParserProcess`` starts it with ``python -m app.parsers.worker SECONDS``.

It reads source code from standard input and writes reports to standard output. It only parses the
code and never runs it.
"""

import faulthandler
import os
import sys
from collections.abc import Mapping

from tree_sitter import Parser

from app.parsers.protocol import READY, read_message, write_message
from app.parsers.report import ParserLanguage
from app.parsers.syntax_tree import build_report, create_parser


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
    next file, and a crash while releasing it counts for the file that caused it. Symbols and
    chunks must be extracted here too, because the tree cannot leave this process.
    """
    language, _, source = request.partition(b"\n")
    tree = parsers[ParserLanguage(language.decode())].parse(source)
    return build_report(tree).model_dump_json().encode()


if __name__ == "__main__":
    main()
