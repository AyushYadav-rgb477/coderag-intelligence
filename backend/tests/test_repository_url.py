"""Tests for repository URL validation. None of them uses the network."""

import traceback

import pytest

from app.ingestion.repository_url import (
    MAX_URL_LENGTH,
    InvalidRepositoryURLError,
    parse_repository_url,
)


@pytest.mark.parametrize(
    "value",
    [
        "https://github.com/pallets/flask",
        "https://github.com/pallets/flask/",
        "https://github.com/pallets/flask.git",
        "https://github.com/pallets/flask.git/",
        "HTTPS://GitHub.com/Pallets/Flask.GIT",
        "  https://github.com/pallets/flask\n",
    ],
)
def test_equivalent_urls_are_normalized_to_one_form(value: str) -> None:
    repository = parse_repository_url(value)

    assert repository.owner == "pallets"
    assert repository.name == "flask"
    assert repository.url == "https://github.com/pallets/flask"


@pytest.mark.parametrize(
    ("owner", "name"),
    [
        ("a", "b"),
        ("a" * 39, "b" * 100),
        ("some-owner", ".github"),
        ("0owner", "-name_with.every-kind_"),
        ("owner", "name.github.io"),
    ],
)
def test_unusual_valid_names_are_accepted(owner: str, name: str) -> None:
    repository = parse_repository_url(f"https://github.com/{owner}/{name}")

    assert (repository.owner, repository.name) == (owner, name)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        # Empty, too long or unsafe text
        ("", "Enter a repository URL"),
        ("   ", "Enter a repository URL"),
        ("https://github.com/owner/" + "a" * MAX_URL_LENGTH, "longer than"),
        (" " * MAX_URL_LENGTH + "https://github.com/owner/name", "longer than"),
        ("https://github.com/owner/na me", "spaces, control"),
        ("https://github.com/owner/na\nme", "spaces, control"),
        ("https://git\thub.com/owner/name", "spaces, control"),
        ("https://github.com/owner/name\x00", "spaces, control"),
        ("https://g\u0456thub.com/owner/name", "non-ASCII"),  # Cyrillic letter that looks like i
        ("https://[github.com/owner/name", "malformed"),
        # Other schemes and local paths
        ("http://github.com/owner/name", "https://"),
        ("ssh://git@github.com/owner/name", "https://"),
        ("git@github.com:owner/name.git", "https://"),
        ("git://github.com/owner/name", "https://"),
        ("file:///etc/passwd", "https://"),
        ("ext::sh -c whoami", "spaces, control"),
        ("ext::whoami", "https://"),
        ("C:\\repositories\\name", "https://"),
        ("\\\\server\\share\\name", "https://"),
        ("../name", "https://"),
        ("--upload-pack=whoami", "https://"),
        ("//github.com/owner/name", "https://"),
        ("github.com/owner/name", "https://"),
        # Credentials
        ("https://user@github.com/owner/name", "user name, password"),
        ("https://user:password@github.com/owner/name", "user name, password"),
        ("https://github.com@evil.example/owner/name", "user name, password"),
        # Other hosts and ports
        ("https://gitlab.com/owner/name", "Only repositories on"),
        ("https://github.com.evil.example/owner/name", "Only repositories on"),
        ("https://evilgithub.com/owner/name", "Only repositories on"),
        ("https://www.github.com/owner/name", "Only repositories on"),
        ("https://github.com./owner/name", "Only repositories on"),
        ("https://github.com\\.evil.example/owner/name", "Only repositories on"),
        ("https://localhost/owner/name", "Only repositories on"),
        ("https://169.254.169.254/owner/name", "Only repositories on"),
        ("https://[::1]/owner/name", "Only repositories on"),
        ("https:///owner/name", "Only repositories on"),
        ("https://github.com:443/owner/name", "port"),
        ("https://github.com:/owner/name", "port"),
        # Query strings and fragments, including empty ones
        ("https://github.com/owner/name?tab=readme", "query string"),
        ("https://github.com/owner/name?", "query string"),
        ("https://github.com/owner/name#readme", "fragment"),
        ("https://github.com/owner/name#", "fragment"),
        # Wrong number of path segments
        ("https://github.com", "owner/repository"),
        ("https://github.com/owner", "owner/repository"),
        ("https://github.com/owner/", "owner/repository"),
        ("https://github.com/owner/name/tree/main", "owner/repository"),
        ("https://github.com/owner/name//", "owner/repository"),
        ("https://github.com//owner/name", "owner/repository"),
        ("https://github.com/owner/../name", "owner/repository"),
        # Names that GitHub does not allow or that are unsafe as paths
        ("https://github.com/-owner/name", "owner in the URL"),
        ("https://github.com/" + "a" * 40 + "/name", "owner in the URL"),
        ("https://github.com/own.er/name", "owner in the URL"),
        ("https://github.com/../name", "owner in the URL"),
        ("https://github.com//name", "owner in the URL"),
        ("https://github.com/owner/.", "name in the URL"),
        ("https://github.com/owner/..", "name in the URL"),
        ("https://github.com/owner/...", "name in the URL"),
        ("https://github.com/owner/.git", "name in the URL"),
        ("https://github.com/owner/...git", "name in the URL"),
        ("https://github.com/owner/name.git.git", "name in the URL"),
        ("https://github.com/owner/" + "a" * 101, "name in the URL"),
        ("https://github.com/owner/%2e%2e", "name in the URL"),
        ("https://github.com/owner/..\\name", "name in the URL"),
        ("https://github.com/owner/name;whoami", "name in the URL"),
    ],
)
def test_unsupported_urls_are_rejected(value: str, message: str) -> None:
    with pytest.raises(InvalidRepositoryURLError) as error:
        parse_repository_url(value)

    assert message in str(error.value)


@pytest.mark.parametrize(
    "value",
    [
        "https://s3cret@github.com/owner/name",
        "https://user:s3cret@github.com/owner/name",
        "http://user:s3cret@github.com/owner/name",
        "https://user:s3cret@[github.com/owner/name",
        "https://[s3cret]/owner/name",  # Python repeats the text in brackets in its error.
        "https://user:s3cret@github.com/owner/na me",
        "https://github.com/owner/name?token=s3cret",
        "https://github.com/s3cret/name/extra",
    ],
)
def test_errors_never_repeat_the_input(value: str) -> None:
    with pytest.raises(InvalidRepositoryURLError) as error:
        parse_repository_url(value)

    # Logging an exception prints its whole chain, not only the last message.
    logged = "".join(traceback.format_exception(error.value))
    assert "s3cret" not in logged
