"""Validation of the branch or commit that a user wants to index.

The text is untrusted input that is later passed to Git, so it is checked against Git's own naming
rules first.
"""

import re
from dataclasses import dataclass

MAX_REFERENCE_LENGTH = 255

COMMIT_PATTERN = re.compile(r"[0-9a-fA-F]{40}")
# Git does not allow these anywhere in a branch name. Some have a special meaning in Git commands.
FORBIDDEN_BRANCH_TEXT = ("..", "@{", " ", "~", "^", ":", "?", "*", "[", "\\")


class InvalidReferenceError(ValueError):
    """The text cannot be a branch name or commit SHA. The message can be shown to users."""


@dataclass(frozen=True, slots=True)
class RepositoryReference:
    """A validated branch or commit. Create it with :func:`parse_reference`.

    Without a branch and a commit, it means the default branch.
    """

    branch: str | None = None
    commit: str | None = None

    @property
    def remote_name(self) -> str:
        """The name to request from the remote repository. It never starts with a hyphen."""
        if self.commit is not None:
            return self.commit
        if self.branch is not None:
            return f"refs/heads/{self.branch}"
        return "HEAD"


def parse_reference(value: str | None) -> RepositoryReference:
    """Validate a branch name or full commit SHA. ``None`` selects the default branch.

    This checks the text only, so the branch or commit may not exist. Forty hexadecimal characters
    always mean a commit. A shortened SHA is treated as a branch name, because Git cannot fetch it.

    Raises:
        InvalidReferenceError: The text cannot be a branch name or commit SHA.
    """
    if value is None:
        return RepositoryReference()
    if len(value) > MAX_REFERENCE_LENGTH:
        raise InvalidReferenceError(
            f"The branch or commit is longer than the limit of {MAX_REFERENCE_LENGTH} characters."
        )
    value = value.strip()
    if not value:
        raise InvalidReferenceError("Enter a branch name or a full commit SHA.")
    if COMMIT_PATTERN.fullmatch(value):
        return RepositoryReference(commit=value.lower())
    if not _is_valid_branch(value):
        raise InvalidReferenceError("The branch name is not valid.")
    return RepositoryReference(branch=value)


def _is_valid_branch(name: str) -> bool:
    """Apply the rules of ``git check-ref-format --branch``, and reject invisible characters."""
    return (
        name.isprintable()
        and not name.startswith("-")
        and not name.endswith(".")
        and name != "HEAD"
        and not any(text in name for text in FORBIDDEN_BRANCH_TEXT)
        and all(
            part and not part.startswith(".") and not part.endswith(".lock")
            for part in name.split("/")
        )
    )
