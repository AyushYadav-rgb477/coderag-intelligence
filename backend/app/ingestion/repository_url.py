"""Validation of repository URLs given by users.

The URL is untrusted input. Only one form is accepted, ``https://github.com/owner/repository``,
so a URL cannot make the server reach another host or read local files.
"""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

GITHUB_HOST = "github.com"
MAX_URL_LENGTH = 200

# Both patterns run on lowercase text. An owner starts with a letter or digit, so it can never be
# mistaken for a command-line option.
OWNER_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,38}")
NAME_PATTERN = re.compile(r"[a-z0-9._-]{1,100}")


class InvalidRepositoryURLError(ValueError):
    """The URL is not a supported repository URL.

    Messages can be shown to users. They never repeat the input, which may contain a password
    or an access token.
    """


@dataclass(frozen=True, slots=True)
class RepositoryURL:
    """A validated GitHub repository. Create it with :func:`parse_repository_url`.

    GitHub ignores letter case in both names. They are stored in lowercase, so one repository
    always has one URL.
    """

    owner: str
    name: str

    @property
    def url(self) -> str:
        """The normalized URL, built from the validated parts and not from the user's text."""
        return f"https://{GITHUB_HOST}/{self.owner}/{self.name}"


def parse_repository_url(value: str) -> RepositoryURL:
    """Validate a repository URL and return its parts.

    This checks the text only. It does not contact GitHub, so the repository may not exist.

    Raises:
        InvalidRepositoryURLError: The URL does not have the supported form.
    """
    # Limit the raw input first, so that surrounding spaces count too.
    if len(value) > MAX_URL_LENGTH:
        raise InvalidRepositoryURLError(
            f"The URL is longer than the limit of {MAX_URL_LENGTH} characters."
        )
    value = value.strip()
    if not value:
        raise InvalidRepositoryURLError("Enter a repository URL.")
    # urlsplit silently removes tabs and newlines, so check the text before parsing it.
    if any(not "!" <= character <= "~" for character in value):
        raise InvalidRepositoryURLError(
            "The URL contains spaces, control characters or non-ASCII characters."
        )

    try:
        parts = urlsplit(value)
    except ValueError:
        # The original message can contain part of the URL, so do not keep it.
        raise InvalidRepositoryURLError("The URL is malformed.") from None

    if parts.scheme != "https":
        raise InvalidRepositoryURLError("The URL must start with https://.")
    if "@" in parts.netloc:
        raise InvalidRepositoryURLError("The URL must not contain a user name, password or token.")
    # Compare the whole network location, so that ports are rejected too.
    if parts.netloc.lower() != GITHUB_HOST:
        raise InvalidRepositoryURLError(
            f"Only repositories on {GITHUB_HOST} are supported, without a port number."
        )
    # Check the text, because urlsplit does not report an empty query or fragment.
    if "?" in value or "#" in value:
        raise InvalidRepositoryURLError("The URL must not contain a query string or fragment.")

    segments = parts.path.lower().removeprefix("/").removesuffix("/").split("/")
    if len(segments) != 2:
        raise InvalidRepositoryURLError(
            f"The URL must have the form https://{GITHUB_HOST}/owner/repository."
        )

    owner, name = segments[0], segments[1].removesuffix(".git")
    if not OWNER_PATTERN.fullmatch(owner):
        raise InvalidRepositoryURLError("The repository owner in the URL is not valid.")
    # The database constraint "normalized_url" has the same rules. Change both together.
    if not NAME_PATTERN.fullmatch(name) or not name.strip(".") or name.endswith(".git"):
        raise InvalidRepositoryURLError("The repository name in the URL is not valid.")
    return RepositoryURL(owner=owner, name=name)
