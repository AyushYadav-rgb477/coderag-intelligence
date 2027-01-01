"""Line numbers for byte positions of a source file."""

from collections.abc import Iterable

from app.parsers.report import SourceRange


class SourceLines:
    """Line numbers for a known set of ranges. The source is read at most once for all of them.

    A line break belongs to the line that it ends. The end of the file is a valid position. All
    ranges must be inside the file.
    """

    def __init__(self, source: bytes, spans: Iterable[tuple[int, int]]) -> None:
        offsets: set[int] = set()
        for span in spans:
            offsets.update((span[0], self._last_byte(span)))
        self._lines: dict[int, int] = {}
        line = 1
        position = 0
        for offset in sorted(offsets):
            line += source.count(b"\n", position, offset)
            position = offset
            self._lines[offset] = line

    @staticmethod
    def _last_byte(span: tuple[int, int]) -> int:
        """An empty range has no last byte, so its end is on the line where it starts."""
        return max(span[0], span[1] - 1)

    def range(self, span: tuple[int, int]) -> SourceRange:
        return SourceRange(
            start_byte=span[0],
            end_byte=span[1],
            start_line=self._lines[span[0]],
            end_line=self._lines[self._last_byte(span)],
        )
