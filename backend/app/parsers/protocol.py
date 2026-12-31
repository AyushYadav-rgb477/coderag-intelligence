"""Messages between the application and its parser process.

A message is a fixed header, with a marker, the request number and the length of the content,
followed by the content. A request holds the language, a line break and the source bytes. A
response holds a report as JSON, never as pickle, because unpickling could run code.
"""

import struct
from typing import Protocol

HEADER = struct.Struct(">4sQI")
MARKER = b"CRP1"

# The parser process sends this number once, with no content, when it can accept requests.
READY = 0

# The limit for symbols keeps nearly every report below this. A larger one makes the file fail.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class InvalidMessageError(Exception):
    """The received bytes are not a message that is allowed here."""


class MessageTooLargeError(InvalidMessageError):
    """The announced content is larger than allowed."""


class Reader(Protocol):
    def read(self, size: int, /) -> bytes | None: ...


class Writer(Protocol):
    def write(self, data: memoryview, /) -> int | None: ...


def write_message(stream: Writer, number: int, content: bytes) -> None:
    """Write one complete message to an unbuffered stream, which may accept only a part."""
    remaining = memoryview(HEADER.pack(MARKER, number, len(content)) + content)
    while remaining:
        remaining = remaining[stream.write(remaining) or 0 :]


def read_message(stream: Reader, max_bytes: int | None = None) -> tuple[int, bytes]:
    """Read one complete message and return its number and content.

    Raises:
        EOFError: The other process closed the stream before the message was complete.
        MessageTooLargeError: The header announces more than ``max_bytes``. The content is not read.
        InvalidMessageError: The header is wrong.
    """
    marker, number, length = HEADER.unpack(_read_exactly(stream, HEADER.size))
    if marker != MARKER:
        raise InvalidMessageError("The message does not start with the marker.")
    if max_bytes is not None and length > max_bytes:
        raise MessageTooLargeError("The message is larger than allowed.")
    return number, _read_exactly(stream, length)


def _read_exactly(stream: Reader, size: int) -> bytes:
    parts: list[bytes] = []
    while size:
        part = stream.read(size)
        if not part:
            raise EOFError("The stream ended inside a message.")
        parts.append(part)
        size -= len(part)
    return b"".join(parts)
