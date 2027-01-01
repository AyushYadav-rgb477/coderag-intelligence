"""The text that the embedding model sees instead of the source bytes."""

from array import array

NO_CUT = -1


def source_text(content: bytes) -> str:
    """Return source bytes as text.

    CRLF becomes LF, so a different line ending alone needs no new embedding. Bytes that are not
    UTF-8 become text such as ``\\xff``, because comments and strings can contain them.
    """
    return content.replace(b"\r\n", b"\n").decode(errors="backslashreplace")


def byte_positions(line: bytes) -> "array[int]":
    """Return the byte position of each character in ``source_text(line)``, without a line ending.

    It is ``NO_CUT`` inside the text of an invalid byte, where the line cannot be split.
    """
    positions = array("q")
    position = 0
    # Here, each invalid byte becomes one character, which cannot be encoded on its own.
    for character in line.decode(errors="surrogateescape"):
        positions.append(position)
        if "\udc80" <= character <= "\udcff":
            positions.extend((NO_CUT, NO_CUT, NO_CUT))  # The rest of "\xff".
            position += 1
        else:
            position += len(character.encode())
    return positions
