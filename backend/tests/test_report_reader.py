"""Tests for the checks of a report from the parser process."""

import json
import traceback
from typing import Any

import pytest
from malformed_answers import DEFINITION, MALFORMED, REPORT, dumps
from pydantic import ValidationError

from app.parsers.protocol import MAX_RESPONSE_BYTES, InvalidMessageError
from app.parsers.report import (
    LIMIT_CODES,
    MAX_NAME_CHARACTERS,
    MAX_STATEMENT_STARTS,
    MAX_SYMBOLS,
    DiagnosticCode,
    ParseReport,
    ParserLanguage,
)
from app.parsers.report_reader import read_report
from app.parsers.syntax_tree import create_parser
from app.parsers.worker import answer
from app.parsers.worker_report import FoundDefinition

Range = tuple[int, int, int, int]

NO_SYMBOLS: dict[str, Any] = {
    "definitions": [],
    "imports": [],
    "module_names": [],
    "statement_starts": None,
}


def report_json(outcome: str, count: int, *ranges: Range, code: str = "syntax_error") -> bytes:
    names = ("start_byte", "end_byte", "start_line", "end_line")
    items = [{"code": code, "range": dict(zip(names, item, strict=True))} for item in ranges]
    problems = {"outcome": outcome, "diagnostics": items, "diagnostic_count": count}
    return json.dumps(problems | NO_SYMBOLS).encode()


FAILED = ParseReport.failed(DiagnosticCode.TIMEOUT).model_dump_json().encode()


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        pytest.param(b"", "EOF|not valid JSON", id="empty"),
        pytest.param(b"\xff\xff", "(?i)valid JSON", id="not utf-8"),
        pytest.param(b"[]", "valid dictionary|object", id="other json"),
        pytest.param(report_json("complete", 0)[:-1], "EOF|not valid JSON", id="cut"),
        pytest.param(
            report_json("complete", 0)[:-1] + b', "extra": 1}',
            "Extra inputs|wrong keys",
            id="unknown field",
        ),
        pytest.param(
            report_json("complete", 0).replace(b"0", b'"0"'), "valid integer", id="text as number"
        ),
        pytest.param(report_json("unknown", 0), "'complete', 'partial'", id="unknown outcome"),
        pytest.param(
            report_json("complete", 1, (0, 1, 1, 1)),
            "Exactly the complete",
            id="complete with errors",
        ),
        pytest.param(
            report_json("partial", 0), "Exactly the complete", id="partial without errors"
        ),
        pytest.param(
            report_json("partial", 2, (0, 1, 1, 1)), "does not match their count", id="wrong count"
        ),
        pytest.param(
            report_json("partial", 101, *[(0, 1, 1, 1)] * 101), "at most 100", id="too many"
        ),
        pytest.param(
            report_json("partial", 1, (2, 1, 1, 1)), "ends before it starts", id="ends before start"
        ),
        pytest.param(
            report_json("partial", 1, (0, 1, 2, 1)), "ends before it starts", id="line before start"
        ),
        pytest.param(report_json("partial", 1, (0, 1, 0, 1)), "greater than 0", id="line zero"),
        pytest.param(
            report_json("partial", 1, (-1, 1, 1, 1)), "greater than or equal to 0", id="negative"
        ),
        pytest.param(
            report_json("partial", 1, (0, 7, 1, 1)), "not inside the file", id="byte outside"
        ),
        pytest.param(
            report_json("partial", 1, (0, 6, 1, 3)), "do not match its bytes", id="line outside"
        ),
        pytest.param(FAILED, "Only the application", id="claims failure"),
        pytest.param(
            FAILED.replace(b"failed", b"partial"), "Only failed files", id="error without range"
        ),
        pytest.param(
            report_json("partial", 1, (0, 1, 1, 1)).replace(b"syntax_error", b"timeout"),
            "have no range",
            id="timeout with range",
        ),
    ],
)
def test_wrong_report_is_rejected(content: bytes, reason: str) -> None:
    with pytest.raises((ValidationError, InvalidMessageError), match=reason):
        read_report(content, b"x = )\n")


@pytest.mark.parametrize(
    ("source", "position"),
    [
        pytest.param(b"x\ny", (0, 1, 1, 1), id="first line"),
        pytest.param(b"x\ny", (2, 3, 2, 2), id="last line without line break"),
        pytest.param(b"x = )\n", (0, 6, 1, 1), id="ends with the line break"),
        pytest.param(b"x\ny\n", (0, 4, 1, 2), id="whole file"),
        pytest.param(b"x\ny", (0, 3, 1, 2), id="several lines"),
        pytest.param(b"x\r\ny\r\n", (0, 2, 1, 1), id="crlf, up to the cr"),
        pytest.param(b"x\r\ny\r\n", (3, 6, 2, 2), id="crlf, with the line break"),
        pytest.param(b"x\ry", (2, 3, 1, 1), id="cr does not end a line"),
        pytest.param("ä\n名\n".encode(), (3, 6, 2, 2), id="unicode"),
        pytest.param(b"\xef\xbb\xbfx\ny", (3, 4, 1, 1), id="after a bom"),
        pytest.param(b"\xef\xbb\xbfx\ny", (5, 6, 2, 2), id="line after a bom"),
    ],
)
def test_position_must_match_the_lines_of_the_source(source: bytes, position: Range) -> None:
    start, end, first, last = position

    report = read_report(report_json("partial", 1, position), source)

    assert report.diagnostics[0].range is not None
    assert tuple(report.diagnostics[0].range.model_dump().values()) == position
    for wrong in ((start, end, first, last + 1), (start, end, first + 1, last + 1)):
        with pytest.raises(InvalidMessageError):
            read_report(report_json("partial", 1, wrong), source + b"\n\n")


@pytest.mark.parametrize(
    ("source", "offset", "line"),
    [
        pytest.param(b"", 0, 1, id="empty file"),
        pytest.param(b"x\ny", 1, 1, id="before the line break"),
        pytest.param(b"x\ny", 2, 2, id="after the line break"),
        pytest.param(b"x\ny", 3, 2, id="end without line break"),
        pytest.param(b"x\n", 2, 2, id="end after the line break"),
        pytest.param(b"x\r\n", 2, 1, id="inside crlf"),
        pytest.param(b"x\r\n", 3, 2, id="end after crlf"),
        pytest.param(b"\xef\xbb\xbf", 3, 1, id="end after a bom"),
    ],
)
def test_missing_token_has_an_empty_range_on_the_right_line(
    source: bytes, offset: int, line: int
) -> None:
    def read(position: Range) -> ParseReport:
        return read_report(report_json("partial", 1, position, code="missing_token"), source)

    assert read((offset, offset, line, line)).diagnostic_count == 1
    with pytest.raises(InvalidMessageError):
        read((offset, offset, line + 1, line + 1))
    with pytest.raises(InvalidMessageError):
        read((offset, offset, line, line + 1))


def test_missing_token_with_bytes_is_rejected() -> None:
    with pytest.raises(ValidationError):
        read_report(report_json("partial", 1, (0, 1, 1, 1), code="missing_token"), b"x\ny")


def test_one_wrong_position_among_many_is_found() -> None:
    source = b"x\n" * 100
    ranges = [(2 * index, 2 * index + 1, index + 1, index + 1) for index in range(100)]
    assert read_report(report_json("partial", 100, *ranges), source).diagnostic_count == 100

    for index in (0, 50, 99):
        wrong = ranges.copy()
        wrong[index] = (2 * index, 2 * index + 1, index + 2, index + 2)
        with pytest.raises(InvalidMessageError):
            read_report(report_json("partial", 100, *wrong), source)


def test_checking_positions_reads_the_source_only_once() -> None:
    scanned = 0

    class CountingBytes(bytes):
        def count(self, value: Any, start: Any = 0, end: Any = None, /) -> int:
            nonlocal scanned
            scanned += (len(self) if end is None else end) - start
            return super().count(value, start, end)

    source = CountingBytes(b"x\n" * 1000)
    last_lines = [(2 * line - 2, 2 * line - 1, line, line) for line in range(901, 1001)]

    read_report(report_json("partial", 100, *last_lines), source)

    assert 0 < scanned <= len(source)


# A correct report to change in one place. Every line break and position in it matters below.
SOURCE = b"""\
import a.b as c
from . import d, e
@first
@second
class A:
    "doc"
    def f(self): pass
    def g(self): pass
def h():
    import i
X = Y = 1
"""
PYTHON = ParserLanguage.PYTHON


def correct_report() -> dict[str, Any]:
    result = json.loads(answer({PYTHON: create_parser(PYTHON)}, b"python\n" + SOURCE))
    assert isinstance(result, dict)
    return result


def at(text: bytes) -> list[int]:
    start = SOURCE.index(text)
    return [start, start + len(text)]


def test_correct_symbols_are_accepted() -> None:
    report = read_report(json.dumps(correct_report()).encode(), SOURCE)

    assert [item.qualified_name for item in report.definitions] == ["A", "A.f", "A.g", "h"]
    assert [item.name or item.module for item in report.imports] == ["a.b", "d", "e", "i"]
    assert [item.name for item in report.module_names] == ["X", "Y"]


@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        ("definitions.1.parent", 1, "does not exist or comes later"),
        ("definitions.1.parent", 2, "does not exist or comes later"),
        ("definitions.1.parent", 99, "does not exist or comes later"),
        ("definitions.1.parent", -1, "greater than or equal to 0"),
        ("definitions.0.parent", 0, "does not exist or comes later"),
        ("definitions.3.parent", 0, "outside of its parent"),
        ("definitions.2.parent", 1, "outside of its parent"),
        ("definitions.1.parent", None, "directly inside a class are methods"),
        ("definitions.1.kind", "function", "directly inside a class are methods"),
        ("definitions.3.kind", "method", "directly inside a class are methods"),
        ("definitions.3.kind", "module", "Input should be"),
        ("definitions.0.is_async", True, "cannot be async"),
        ("definitions.0.range", [0, 10_000], "not start with its first part|inside the file"),
        ("definitions.3.range", at(b"def h"), "signature is outside"),
        ("definitions.0.signature", at(b'class A:\n    "doc"'), "docstring is outside"),
        ("definitions.0.signature", at(b"class "), "name is outside its signature"),
        ("definitions.1.signature", at(b"def g(self):"), "signature is outside"),
        ("definitions.0.name", at(b"first"), "name is outside its signature"),
        ("definitions.0.name", at(b"class A"), "no name"),
        ("definitions.0.name", at(b"A:"), "no name"),
        ("definitions.0.name", [at(b"A:")[0]] * 2, "name is outside its signature"),
        ("definitions.0.docstring", at(b"class"), "docstring is outside"),
        ("definitions.0.docstring", at(b"def h"), "docstring is outside"),
        ("definitions.0.docstring", [at(b'"doc"')[1], at(b'"doc"')[0]], "docstring is outside"),
        ("definitions.0.decorators", [], "not start with its first part"),
        ("definitions.0.decorators", [at(b"@second"), at(b"@first")], "first part"),
        ("definitions.0.decorators", [at(b"@first"), at(b"@first")], "not in order"),
        ("definitions.0.decorators", [at(b"@first"), at(b"class A")], "not in order"),
        ("definitions.0.decorators", [[at(b"@first")[0]] * 2, at(b"@second")], "empty"),
        ("definitions.1.range", at(b"def f(self): pass\n    def g"), "overlap"),
        ("imports.0.parent", 4, "does not exist or comes later"),
        ("imports.0.parent", 0, "outside of its parent"),
        ("imports.3.parent", 0, "outside of its parent"),
        ("imports.0.range", at(b"import a.b as c\nfrom ."), "not in source order"),
        ("imports.0.module", at(b"d, e"), "parts of an import"),
        ("imports.0.module", None, "no module"),
        ("imports.0.module", at(b"a.b as"), "no name"),
        ("imports.0.alias", at(b"a.b"), "parts of an import"),
        ("imports.1.level", 0, "no module"),
        ("imports.1.level", 10_000, "too many dots"),
        ("imports.1.name", None, "relative import has no name"),
        ("imports.2.level", 2, "do not belong together"),
        ("imports.2.module", at(b"import d"), "do not belong together|parts of an import"),
        ("imports.2.name", at(b"d"), "do not belong together|no name"),
        ("module_names.0.name", at(b"h()"), "name is outside its statement"),
        ("module_names.0.name", at(b"X ="), "no name"),
        ("module_names.1.range", at(b"= Y"), "not in source order"),
        ("statement_starts", [0], "new line"),
        ("statement_starts", [1], "new line"),
        ("statement_starts", [len(SOURCE)], "new line"),
        ("statement_starts", [-1], "greater than or equal to 0"),
        ("statement_starts", ["1"], "valid integer"),
        ("statement_starts", [True], "valid integer"),
        ("statement_starts", [SOURCE.index(b"\n") + 1] * 2, "not in source order"),
    ],
)
def test_wrong_symbols_are_rejected(path: str, value: Any, reason: str) -> None:
    report = correct_report()
    *parts, last = path.split(".")
    target: Any = report
    for part in parts:
        target = target[int(part) if part.isdecimal() else part]
    assert target[last] != value
    target[last] = value
    content = json.dumps(report).encode()

    with pytest.raises((ValidationError, InvalidMessageError), match=reason):
        read_report(content, SOURCE)


def test_modules_of_one_statement_must_not_overlap() -> None:
    """Otherwise a wrong report could make the application read the same text 10,000 times."""
    source = b"import a" + b" " * 100 + b".b, c\n"
    report = json.loads(answer({PYTHON: create_parser(PYTHON)}, b"python\n" + source))
    assert len(read_report(json.dumps(report).encode(), source).imports) == 2

    start, end = report["imports"][0]["module"]
    report["imports"][1]["module"] = [start, end - 1]
    with pytest.raises(InvalidMessageError, match="do not belong together"):
        read_report(json.dumps(report).encode(), source)


def test_simple_name_with_much_space_is_not_read() -> None:
    source = b"x" + b" " * 5000 + b"= 1\n"
    report = json.loads(answer({PYTHON: create_parser(PYTHON)}, b"python\n" + source))
    assert read_report(json.dumps(report).encode(), source).module_names[0].name == "x"

    report["module_names"][0]["name"] = [0, 5001]
    with pytest.raises(InvalidMessageError, match="too long"):
        read_report(json.dumps(report).encode(), source)


def test_module_level_name_inside_a_definition_is_rejected() -> None:
    report = correct_report()
    start = SOURCE.index(b"import i")
    span = [start, start + len(b"import i")]
    report["module_names"] = [
        report["module_names"][0] | {"range": span, "name": [span[1] - 1] * 2}
    ]
    report["module_names"][0]["name"][1] += 1

    with pytest.raises(InvalidMessageError, match="inside a definition"):
        read_report(json.dumps(report).encode(), SOURCE)


def test_wrong_position_with_valid_text_is_not_noticed() -> None:
    """A limit of these checks. Only a parser can know that this is a keyword and not a name."""
    report = correct_report()
    start = SOURCE.index(b"import d")
    report["imports"][1]["name"] = [start, start + len(b"import")]

    assert read_report(json.dumps(report).encode(), SOURCE).imports[1].name == "import"


def test_definitions_must_be_in_source_order() -> None:
    report = correct_report()
    report["definitions"][1:3] = reversed(report["definitions"][1:3])

    with pytest.raises(InvalidMessageError, match="source order"):
        read_report(json.dumps(report).encode(), SOURCE)


@pytest.mark.parametrize("code", sorted(LIMIT_CODES))
def test_failure_for_a_limit_is_accepted_without_symbols(code: DiagnosticCode) -> None:
    failure = ParseReport.failed(code)
    assert read_report(failure.model_dump_json().encode(), SOURCE) == failure

    report = failure.model_dump(mode="json") | {"imports": correct_report()["imports"]}
    with pytest.raises(InvalidMessageError, match="no symbols"):
        read_report(json.dumps(report).encode(), SOURCE)


def test_failed_file_has_no_statements() -> None:
    failure = ParseReport.failed(DiagnosticCode.TOO_MANY_SYMBOLS).model_dump(mode="json")

    with pytest.raises(InvalidMessageError, match="no statements"):
        read_report(json.dumps(failure | {"statement_starts": []}).encode(), SOURCE)


def test_limit_of_statements_is_checked_again() -> None:
    source = b"\n" * (MAX_STATEMENT_STARTS + 2)
    report = {"outcome": "complete", "diagnostics": [], "diagnostic_count": 0} | NO_SYMBOLS

    def read(count: int) -> ParseReport:
        starts = list(range(1, count + 1))
        return read_report(json.dumps(report | {"statement_starts": starts}).encode(), source)

    assert read(MAX_STATEMENT_STARTS).statement_starts is not None
    # The model itself rejects them, so they are never all copied for the checks that follow.
    with pytest.raises(ValidationError) as caught:
        read(MAX_STATEMENT_STARTS + 1)
    (error,) = caught.value.errors(include_input=False)
    assert (error["type"], error["loc"]) == ("too_long", ("statement_starts",))


@pytest.mark.parametrize(
    ("starts", "place"),
    [
        pytest.param(["x"] * 100, (0,), id="100 texts"),
        pytest.param([-1] * 100, (0,), id="100 negative numbers"),
        pytest.param([None] * 340_000, (0,), id="nearly the largest answer"),
        pytest.param([1, 2, *["x"] * 100], (2,), id="after valid ones"),
        pytest.param([1] * MAX_STATEMENT_STARTS + ["x"], (MAX_STATEMENT_STARTS,), id="last"),
        pytest.param([[1]] * 100, (0,), id="lists"),
        pytest.param([1.5] * 100, (0,), id="fractions"),
        pytest.param("x" * 100, (), id="text"),
        pytest.param(1, (), id="number"),
    ],
)
def test_wrong_statements_give_one_error(starts: Any, place: tuple[int, ...]) -> None:
    """One error for each entry would let a wrong answer use much more memory than its own size."""
    report = correct_report() | {"statement_starts": starts}
    content = json.dumps(report).encode()
    assert len(content) <= MAX_RESPONSE_BYTES

    with pytest.raises(ValidationError) as caught:
        read_report(content, SOURCE)

    (error,) = caught.value.errors(include_input=False)
    assert error["loc"] == ("statement_starts", *place)


SMALL = 8 * 1024
FUNCTION = b"def f(): pass"


def rejection(content: bytes, source: bytes = FUNCTION) -> ValidationError | InvalidMessageError:
    """Read an answer that must be rejected and return the reason."""
    assert len(content) <= MAX_RESPONSE_BYTES
    with pytest.raises((ValidationError, InvalidMessageError)) as caught:
        read_report(content, source)
    assert isinstance(caught.value, ValidationError | InvalidMessageError)
    return caught.value


@pytest.mark.parametrize("size", [SMALL, MAX_RESPONSE_BYTES], ids=["small", "largest"])
@pytest.mark.parametrize("fault", MALFORMED)
def test_malformed_answer_gives_only_the_errors_of_one_entry(fault: str, size: int) -> None:
    """The number of errors decides how much memory a wrong answer needs, so it must not grow."""
    content = MALFORMED[fault](size)
    assert size - 250 <= len(content) <= size

    error = rejection(content)

    if isinstance(error, ValidationError):
        assert error.error_count() <= len(FoundDefinition.model_fields)


@pytest.mark.parametrize("field", ["range", "signature", "name", "docstring", "decorators"])
@pytest.mark.parametrize("position", [[-1, -1], ["x", "x"], [-1], []])
def test_wrong_position_gives_one_error(field: str, position: list[Any]) -> None:
    value = [position] if field == "decorators" else position

    error = rejection(dumps(REPORT | {"definitions": [DEFINITION | {field: value}]}))

    assert isinstance(error, ValidationError)
    assert error.error_count() == 1


@pytest.mark.parametrize("name", ["definitions", "imports", "module_names", "decorators"])
def test_too_many_entries_are_rejected_by_the_model(name: str) -> None:
    """They are then not all created before the limit for all symbols is checked."""
    span = [0, 13]
    entries: dict[str, Any] = {
        "definitions": DEFINITION,
        "imports": dict.fromkeys(("parent", "module", "name", "alias")) | {"range": span}
        | {"level": 0},
        "module_names": {"kind": "assignment", "conditional": False, "range": span, "name": span},
        "decorators": span,
    }  # fmt: skip
    many = [entries[name]] * (MAX_SYMBOLS + 1)
    changes = {name: many}
    if name == "decorators":
        changes = {"definitions": [DEFINITION | {"decorators": many}]}

    error = rejection(dumps(REPORT | changes))

    assert isinstance(error, ValidationError)
    (detail,) = error.errors(include_input=False)
    assert (detail["type"], detail["loc"][-1]) == ("too_long", name)


def test_nearly_the_largest_valid_answer_is_accepted() -> None:
    source = b"f()\n" * 40_000 + (FUNCTION + b"\n") * 9_900
    content = answer({PYTHON: create_parser(PYTHON)}, b"python\n" + source)
    assert 0.9 * MAX_RESPONSE_BYTES < len(content) <= MAX_RESPONSE_BYTES

    report = read_report(content, source)

    assert len(report.definitions) == 9_900
    assert report.statement_starts is not None
    assert len(report.statement_starts) == 40_000 + 9_900 - 1  # Not the start of the file.


WHOLE_REPORT = dumps(correct_report())
WITH_PROBLEM = report_json("partial", 1, (0, 1, 1, 1))


@pytest.mark.parametrize(
    ("content", "key", "repeated"),
    [
        *[(WHOLE_REPORT, f'"{name}":'.encode(), b"[]") for name in ("definitions", "imports")],
        (WHOLE_REPORT, b'"outcome":', b'"partial"'),
        (WHOLE_REPORT, b'"outcome":', b'"complete"'),
        (WHOLE_REPORT, b'"diagnostic_count":', b"0"),
        (WHOLE_REPORT, b'"statement_starts":', b"null"),
        (WHOLE_REPORT, b'"is_async":', b"false"),
        (WHOLE_REPORT, b'"decorators":', b"[]"),
        (WHOLE_REPORT, b'"level":', b"0"),
        (WHOLE_REPORT, b'"conditional":', b"true"),
        (WITH_PROBLEM, b'"code": ', b'"timeout"'),
        (WITH_PROBLEM, b'"end_line": ', b"1"),
    ],
)
def test_repeated_key_is_rejected(content: bytes, key: bytes, repeated: bytes) -> None:
    """JSON readers keep the last value, so another reader could understand the answer differently.

    The extra key is the first one here, so the value that counts is still the correct one.
    """
    assert read_report(content, SOURCE)

    error = rejection(content.replace(key, key + repeated + b"," + key, 1), SOURCE)

    assert "wrong keys" in str(error)


def test_repeated_key_is_found_when_it_is_written_differently() -> None:
    content = WHOLE_REPORT.replace(b'"outcome":', b'"\\u006futcome":"partial","outcome":')
    assert json.loads(content) == correct_report()

    assert "wrong keys" in str(rejection(content, SOURCE))


@pytest.mark.parametrize(
    "content",
    [
        pytest.param(dumps(REPORT | {"outcome": "hunter2"}), id="value"),
        pytest.param(dumps(REPORT | {"hunter2": 1}), id="key"),
        pytest.param(dumps(REPORT | {"statement_starts": ["hunter2"]}), id="entry"),
        pytest.param(dumps(REPORT | {"imports": {"hunter2": 1}}), id="object"),
        pytest.param(
            dumps(REPORT | {"definitions": [DEFINITION | {"kind": "hunter2"}]}), id="definition"
        ),
        pytest.param(
            dumps(REPORT | {"definitions": [DEFINITION | {"hunter2": 1}]}), id="key of definition"
        ),
        pytest.param(b'{"outcome":hunter2}', id="not json"),
        pytest.param(dumps(REPORT | {"outcome": "partial", "definitions": [DEFINITION]})
                     + b"hunter2", id="text after the answer"),
        pytest.param(dumps(REPORT | {"definitions": [DEFINITION | {"name": [0, 13]}]}),
                     id="source"),
    ],
)  # fmt: skip
def test_errors_contain_no_answer_and_no_source(content: bytes) -> None:
    error = rejection(content, b"def hunter2()")

    assert "hunter2" not in repr(error)
    assert "hunter2" not in "".join(traceback.format_exception(error))


def test_limits_are_checked_again() -> None:
    def content(source: bytes, count: int) -> bytes:
        name = {"kind": "assignment", "conditional": False, "range": [0, len(source)]}
        names = [name | {"name": [0, source.index(b" ")]}] * count
        report = {"outcome": "complete", "diagnostics": [], "diagnostic_count": 0}
        return json.dumps(report | NO_SYMBOLS | {"module_names": names}).encode()

    source = b"x = 1"
    assert len(read_report(content(source, MAX_SYMBOLS), source).module_names) == MAX_SYMBOLS
    report = json.loads(content(source, MAX_SYMBOLS)) | {"definitions": [DEFINITION]}
    with pytest.raises(InvalidMessageError, match="too many symbols"):
        read_report(json.dumps(report).encode(), source)

    source = b"x" * MAX_NAME_CHARACTERS + b" = 1"
    assert read_report(content(source, 1), source)
    with pytest.raises(InvalidMessageError, match="too long"):
        read_report(content(b"x" + source, 1), b"x" + source)
