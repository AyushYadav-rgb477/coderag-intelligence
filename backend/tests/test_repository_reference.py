"""Tests for branch and commit validation."""

import subprocess

import pytest

from app.ingestion.repository_reference import (
    MAX_REFERENCE_LENGTH,
    InvalidReferenceError,
    parse_reference,
)

SHA = "0123456789abcdef0123456789abcdef01234567"

VALID_BRANCHES = [
    "main",
    "feature/login",
    "release-1.0",
    "user@example",
    "@",
    "a",
    "#123",
    "fix_{x}",
    "\u0936\u093e\u0916\u093e",  # Git allows letters from any language.
    "49943b5",
    SHA + "0",
    "a" * MAX_REFERENCE_LENGTH,
]

# Git rejects each of these too, which one test below confirms.
INVALID_BRANCHES = [
    "--upload-pack=whoami",
    "-main",
    "HEAD",
    "a..b",
    "a@{1}",
    "a b",
    "a~1",
    "a^",
    "main:refs/heads/other",
    "a?",
    "*",
    "a[b",
    "a\\b",
    "a\nb",
    "a\x7f",
    "/main",
    "main/",
    "a//b",
    ".hidden",
    "a/.hidden",
    "main.lock",
    "a.lock/b",
    "main.",
]


def test_no_value_selects_the_default_branch() -> None:
    assert parse_reference(None).remote_name == "HEAD"


@pytest.mark.parametrize("value", [SHA, SHA.upper(), f" {SHA}\n"])
def test_full_sha_selects_a_commit(value: str) -> None:
    reference = parse_reference(value)

    assert reference.commit == SHA
    assert reference.branch is None
    assert reference.remote_name == SHA


@pytest.mark.parametrize("value", VALID_BRANCHES)
def test_other_valid_text_selects_a_branch(value: str) -> None:
    reference = parse_reference(value)

    assert reference.branch == value
    assert reference.commit is None
    assert reference.remote_name == f"refs/heads/{value}"


@pytest.mark.parametrize("value", INVALID_BRANCHES)
def test_invalid_branch_names_are_rejected(value: str) -> None:
    with pytest.raises(InvalidReferenceError, match="branch name is not valid"):
        parse_reference(value)


@pytest.mark.parametrize(
    "value",
    [
        "a\x00b",
        "a\u202eb",  # Reverses the text that follows, which can disguise a name.
        "a\ud800b",  # Cannot be encoded as UTF-8.
    ],
)
def test_unsafe_characters_are_rejected(value: str) -> None:
    with pytest.raises(InvalidReferenceError, match="branch name is not valid"):
        parse_reference(value)


@pytest.mark.parametrize("value", ["", "  \n"])
def test_empty_text_is_rejected(value: str) -> None:
    with pytest.raises(InvalidReferenceError, match="Enter a branch"):
        parse_reference(value)


@pytest.mark.parametrize("value", ["a" * (MAX_REFERENCE_LENGTH + 1), " " * 1000 + "main"])
def test_too_long_text_is_rejected(value: str) -> None:
    with pytest.raises(InvalidReferenceError, match="longer than"):
        parse_reference(value)


@pytest.mark.parametrize(
    ("name", "valid"),
    [(name, True) for name in VALID_BRANCHES] + [(name, False) for name in INVALID_BRANCHES],
)
def test_rules_agree_with_git(name: str, valid: bool) -> None:
    result = subprocess.run(
        ["git", "check-ref-format", "--branch", name], check=False, capture_output=True
    )

    assert (result.returncode == 0) is valid
