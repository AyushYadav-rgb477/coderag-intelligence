"""What callers see of a parsed file: the parser interface and its plain-data report.

The syntax tree is not part of the report, because it exists only inside the parser process. The
models reject reports that contradict themselves, because that process handles untrusted input.
"""

from enum import StrEnum
from typing import Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, model_validator

# A hostile file can have many thousands of problems. Only the first ones are kept.
MAX_DIAGNOSTICS = 100


class ParserLanguage(StrEnum):
    """Languages that can be parsed. The values are those of ``detect_language``."""

    PYTHON = "python"


class ParseOutcome(StrEnum):
    COMPLETE = "complete"  # The whole file follows the grammar.
    PARTIAL = "partial"  # There is a syntax tree, but parts of it are errors.
    FAILED = "failed"  # There is no syntax tree.


class DiagnosticCode(StrEnum):
    """Stable codes. They may be stored later, so never rename or reuse one."""

    SYNTAX_ERROR = "syntax_error"
    MISSING_TOKEN = "missing_token"  # noqa: S105 - not a password
    TIMEOUT = "timeout"
    PARSER_CRASHED = "parser_crashed"
    INVALID_RESPONSE = "invalid_response"


# These concern the whole file. Its parser did not finish, so there is no position to report.
FILE_LEVEL_CODES = frozenset(
    {DiagnosticCode.TIMEOUT, DiagnosticCode.PARSER_CRASHED, DiagnosticCode.INVALID_RESPONSE}
)


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)


class SourceRange(_Model):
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


class Diagnostic(_Model):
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


class ParseReport(_Model):
    """The result of parsing one file.

    ``diagnostics`` holds the first ``MAX_DIAGNOSTICS`` problems in source order, and
    ``diagnostic_count`` is the number of all of them.
    """

    outcome: ParseOutcome
    diagnostics: tuple[Diagnostic, ...] = Field(max_length=MAX_DIAGNOSTICS)
    diagnostic_count: NonNegativeInt

    @classmethod
    def failed(cls, code: DiagnosticCode) -> Self:
        """Return the report of a file without a syntax tree."""
        return cls(
            outcome=ParseOutcome.FAILED,
            diagnostics=(Diagnostic(code=code, range=None),),
            diagnostic_count=1,
        )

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


class SourceParser(Protocol):
    """Parses files of every supported language."""

    def parse(self, source: bytes, language: ParserLanguage) -> ParseReport:
        """Parse the original bytes of one file. A problem with the file is never an exception."""
        ...
