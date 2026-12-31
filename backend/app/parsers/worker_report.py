"""What the parser process sends to the application.

It holds positions and kinds, but no names, no lines of symbols and no source text. The application
reads those from the original source itself, so the parser process cannot make them up. It can still
be wrong about what is at a position.
"""

import re

from pydantic import NonNegativeInt

from app.parsers.report import (
    MAX_NAME_CHARACTERS,
    DefinitionKind,
    Model,
    ModuleNameKind,
    ProblemReport,
)

# The first byte, and the first byte after the end.
type Span = tuple[NonNegativeInt, NonNegativeInt]

# Tree-sitter and Python know different Unicode versions, so other characters are not checked.
IDENTIFIER = r"[A-Za-z_\x80-\U0010ffff][0-9A-Za-z_\x80-\U0010ffff]*"
NAME = re.compile(rf"\*|{IDENTIFIER}(\.{IDENTIFIER})*")

MAX_BYTES_PER_CHARACTER = 4  # In UTF-8.


class FoundDefinition(Model):
    kind: DefinitionKind
    is_async: bool
    parent: NonNegativeInt | None
    range: Span
    signature: Span
    name: Span
    docstring: Span | None
    decorators: tuple[Span, ...]


class FoundImport(Model):
    parent: NonNegativeInt | None
    range: Span
    level: NonNegativeInt
    module: Span | None
    name: Span | None
    alias: Span | None


class FoundModuleName(Model):
    kind: ModuleNameKind
    conditional: bool
    range: Span
    name: Span


class WorkerReport(ProblemReport):
    definitions: tuple[FoundDefinition, ...]
    imports: tuple[FoundImport, ...]
    module_names: tuple[FoundModuleName, ...]


class NameTooLongError(Exception):
    """A name has more than ``MAX_NAME_CHARACTERS``."""


def read_name(source: bytes, span: Span) -> str | None:
    """Return the name at a position, or None if there is no name.

    Python allows spaces and continued lines around the dots of a module name. They are removed.

    Raises:
        NameTooLongError: The name is too long. Very long text is not decoded.
    """
    start, end = span
    if end - start > MAX_NAME_CHARACTERS * MAX_BYTES_PER_CHARACTER:
        raise NameTooLongError
    try:
        text = source[start:end].decode()
    except UnicodeDecodeError:
        return None
    name = ".".join(part.strip(" \t\f\r\n\\") for part in text.split("."))
    if len(name) > MAX_NAME_CHARACTERS:
        raise NameTooLongError
    return name if NAME.fullmatch(name) else None


def qualified_name_prefix(parent_kind: DefinitionKind) -> str:
    """Return what Python puts between the names of a definition and of one inside it."""
    return "." if parent_kind is DefinitionKind.CLASS else ".<locals>."
