"""What callers see of a parsed file: the parser interface and its plain-data report.

Limits and the names of codes are here too. ``worker_report`` holds what the parser process sends.

The syntax tree is not part of the report, because it exists only inside the parser process. The
models reject reports that contradict themselves, because that process handles untrusted input.
"""

from enum import StrEnum
from typing import Annotated, Protocol, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    FailFast,
    Field,
    NonNegativeInt,
    PositiveInt,
    model_validator,
)

# A hostile file can have many thousands of problems. Only the first ones are kept.
MAX_DIAGNOSTICS = 100

# Every definition, decorator, imported name and module-level name of a file counts as one symbol.
MAX_SYMBOLS = 10_000

# For qualified names, and for the names of modules, imports and module-level symbols.
MAX_NAME_CHARACTERS = 1000


# Without this, the places of statements can be larger than a complete response of the parser.
MAX_STATEMENT_STARTS = 50_000

# In every list of an answer, reading stops at the first wrong entry. Otherwise a wrong answer would
# give an error for each one, and the errors need much more memory than the answer.
type StatementStarts = Annotated[
    tuple[NonNegativeInt, ...], Field(max_length=MAX_STATEMENT_STARTS), FailFast()
]


class ParserLanguage(StrEnum):
    """Languages that can be parsed. The values are those of ``detect_language``."""

    PYTHON = "python"


class ParseOutcome(StrEnum):
    COMPLETE = "complete"  # The whole file follows the grammar.
    PARTIAL = "partial"  # There is a syntax tree, but parts of it are errors.
    FAILED = "failed"  # There is no result, because parsing failed or a limit was exceeded.


class DiagnosticCode(StrEnum):
    """Stable codes. They may be stored later, so never rename or reuse one."""

    SYNTAX_ERROR = "syntax_error"
    MISSING_TOKEN = "missing_token"  # noqa: S105 - not a password
    TIMEOUT = "timeout"
    PARSER_CRASHED = "parser_crashed"
    INVALID_RESPONSE = "invalid_response"
    TOO_MANY_SYMBOLS = "too_many_symbols"
    NAME_TOO_LONG = "name_too_long"
    RESPONSE_TOO_LARGE = "response_too_large"


# The file exceeds a limit. Returning only a part of its symbols would hide that.
LIMIT_CODES = frozenset(
    {
        DiagnosticCode.TOO_MANY_SYMBOLS,
        DiagnosticCode.NAME_TOO_LONG,
        DiagnosticCode.RESPONSE_TOO_LARGE,
    }
)


# These concern the whole file, so there is no position to report.
FILE_LEVEL_CODES = LIMIT_CODES | {
    DiagnosticCode.TIMEOUT,
    DiagnosticCode.PARSER_CRASHED,
    DiagnosticCode.INVALID_RESPONSE,
}


class Model(BaseModel):
    # Errors do not show their input, because it could hold source text.
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, hide_input_in_errors=True)


class SourceRange(Model):
    """A part of the original source bytes.

    ``end_byte`` is the first byte after the range. Lines start at 1 and end with ``\\n``.
    ``end_line`` is the line of the last byte, or ``start_line`` if the range is empty. A
    missing token has an empty range at the place where it was expected. If the parser does not show
    where an error is, the range is the smallest part of the code that is known to contain it.
    """

    start_byte: NonNegativeInt
    end_byte: NonNegativeInt
    start_line: PositiveInt
    end_line: PositiveInt

    @model_validator(mode="after")
    def check_order(self) -> Self:
        if self.end_byte < self.start_byte or self.end_line < self.start_line:
            raise ValueError("The range ends before it starts.")
        return self


class Diagnostic(Model):
    """One problem. It never contains source text, which could hold a secret."""

    code: DiagnosticCode
    range: SourceRange | None

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if (self.range is None) != (self.code in FILE_LEVEL_CODES):
            raise ValueError("Only problems of the whole file have no range.")
        if (
            self.range is not None
            and self.code is DiagnosticCode.MISSING_TOKEN
            and self.range.start_byte != self.range.end_byte
        ):
            raise ValueError("A missing token has no bytes.")
        return self


class DefinitionKind(StrEnum):
    """The kind of a definition, from the source alone.

    Method kinds need a class directly around them. They come from the names of the decorators, so a
    decorator with another name is not recognized, even if it has the same effect.
    """

    FUNCTION = "function"
    CLASS = "class"
    METHOD = "method"
    CLASS_METHOD = "class_method"
    STATIC_METHOD = "static_method"
    PROPERTY_GETTER = "property_getter"
    PROPERTY_SETTER = "property_setter"
    PROPERTY_DELETER = "property_deleter"


class ModuleNameKind(StrEnum):
    ASSIGNMENT = "assignment"  # X = 1 or X: int = 1
    ANNOTATION = "annotation"  # X: int, which gives no value
    TYPE_ALIAS = "type_alias"  # type X = int


class Definition(Model):
    """A function, method or class.

    ``parent`` is the position of the surrounding definition in ``ParseReport.definitions``.
    ``range`` starts with the first decorator and ends with the last line of the body, including
    comments that are indented like the body. ``signature`` goes from ``async``, ``def`` or
    ``class`` to the colon.
    """

    kind: DefinitionKind
    is_async: bool
    name: str
    qualified_name: str
    occurrence: PositiveInt
    parent: NonNegativeInt | None
    range: SourceRange
    signature: SourceRange
    docstring: SourceRange | None
    decorators: tuple[SourceRange, ...]


class ImportedName(Model):
    """One imported name. An import statement with several names gives several of these.

    - ``import a.b as c``: module ``a.b``, alias ``c``, no name
    - ``from a import b``: module ``a``, name ``b``
    - ``from .. import b``: level 2, name ``b``, no module
    - ``from .a import *``: level 1, module ``a``, name ``*``

    ``range`` is the whole statement, and ``parent`` is the definition that contains it.
    """

    module: str | None
    level: NonNegativeInt
    name: str | None
    alias: str | None
    parent: NonNegativeInt | None
    range: SourceRange


class ModuleName(Model):
    """A name that a statement outside all functions and classes gives a value or a type.

    ``conditional`` means that the statement is inside another one, such as ``if`` or ``try``.
    ``range`` is the whole statement.
    """

    name: str
    kind: ModuleNameKind
    conditional: bool
    range: SourceRange


class ProblemReport(Model):
    """The outcome of a file and its problems.

    ``diagnostics`` holds the first ``MAX_DIAGNOSTICS`` problems in source order, and
    ``diagnostic_count`` is the number of all of them.
    """

    outcome: ParseOutcome
    diagnostics: Annotated[tuple[Diagnostic, ...], Field(max_length=MAX_DIAGNOSTICS), FailFast()]
    diagnostic_count: NonNegativeInt

    @model_validator(mode="after")
    def check_consistency(self) -> Self:
        if len(self.diagnostics) != min(self.diagnostic_count, MAX_DIAGNOSTICS):
            raise ValueError("The number of diagnostics does not match their count.")
        if (self.outcome is ParseOutcome.COMPLETE) != (self.diagnostic_count == 0):
            raise ValueError("Exactly the complete files have no diagnostics.")
        file_level = [item.range is None for item in self.diagnostics]
        if self.outcome is ParseOutcome.FAILED:
            if file_level != [True]:
                raise ValueError("A failed file has one diagnostic for the whole file.")
        elif any(file_level):
            raise ValueError("Only failed files have a diagnostic for the whole file.")
        return self


class ParseReport(ProblemReport):
    """The result of parsing one file. Symbols are in source order.

    A partial file has the symbols of its usable parts. A failed file has none.

    ``statement_starts`` are the first bytes of lines where large code can be split, in order. See
    ``find_statement_starts``. It is None if they are not known, because the file failed, has more
    than ``MAX_STATEMENT_STARTS``, or they did not fit into the response of the parser process.
    """

    definitions: tuple[Definition, ...] = ()
    imports: tuple[ImportedName, ...] = ()
    module_names: tuple[ModuleName, ...] = ()
    statement_starts: StatementStarts | None = None

    @classmethod
    def failed(cls, code: DiagnosticCode) -> Self:
        """Return the report of a file without a result."""
        return cls(
            outcome=ParseOutcome.FAILED,
            diagnostics=(Diagnostic(code=code, range=None),),
            diagnostic_count=1,
        )


class SourceParser(Protocol):
    """Parses files of every supported language."""

    def parse(self, source: bytes, language: ParserLanguage) -> ParseReport:
        """Parse the original bytes of one file. A problem with the file is never an exception."""
        ...
