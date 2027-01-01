"""The time limit for indexing one repository, from its first file to the commit."""

import time


class IndexingTimeoutError(Exception):
    """Indexing took longer than the time limit. The message can be shown to users."""

    def __init__(self) -> None:
        super().__init__(
            "Indexing the repository took longer than CODERAG_INDEX_TIMEOUT_SECONDS, and nothing "
            "was stored."
        )


class Deadline:
    """A point in time that all steps share, so that a slow step leaves less for the others.

    It is checked between steps and cannot interrupt one. See ADR 0018 for how long a step can take.
    """

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds

    def remaining(self) -> float:
        """Return the seconds that are left, or 0."""
        return max(0.0, self._end - time.monotonic())

    def check(self) -> None:
        """Raise ``IndexingTimeoutError`` if no time is left."""
        if self.remaining() == 0:
            raise IndexingTimeoutError
