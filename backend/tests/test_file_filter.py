"""Tests for the path and content rules and for language detection."""

import pytest

from app.config import SENSITIVE_FILES
from app.ingestion.file_filter import SkipReason, content_skip_reason, path_skip_reason
from app.ingestion.languages import detect_language

LFS_POINTER = (
    b"version https://git-lfs.github.com/spec/v1\n"
    b"oid sha256:4d7a214614ab2935c943f9e0ff69d22eadbb8f32b1258daaa5e2ca24d17e2393\n"
    b"size 12345\n"
)


def test_reason_codes_are_stable() -> None:
    """The codes are stored, so changing one would break existing records."""
    assert {reason.value for reason in SkipReason} == {
        "invalid_path",
        "symbolic_link",
        "submodule",
        "excluded_by_configuration",
        "dependency",
        "build_output",
        "generated",
        "file_too_large",
        "lfs_pointer",
        "binary",
        "not_utf8",
    }


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("../outside.py", SkipReason.INVALID_PATH),
        ("src/../../outside.py", SkipReason.INVALID_PATH),
        ("./main.py", SkipReason.INVALID_PATH),
        ("/etc/passwd", SkipReason.INVALID_PATH),
        ("src//main.py", SkipReason.INVALID_PATH),
        ("node_modules/react/index.js", SkipReason.DEPENDENCY),
        ("frontend/node_modules/react/index.js", SkipReason.DEPENDENCY),
        ("vendor/library/a.go", SkipReason.DEPENDENCY),
        ("dist/app.js", SkipReason.BUILD_OUTPUT),
        ("backend/build/main.py", SkipReason.BUILD_OUTPUT),
        ("package-lock.json", SkipReason.GENERATED),
        ("backend/Cargo.lock", SkipReason.GENERATED),
        ("static/jquery.min.js", SkipReason.GENERATED),
        ("api/user_pb2.py", SkipReason.GENERATED),
    ],
)
def test_path_is_skipped(path: str, reason: SkipReason) -> None:
    assert path_skip_reason(path, SENSITIVE_FILES) is reason


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/guide.rst",
        "pyproject.toml",
        ".github/workflows/ci.yml",
        "LICENSE",
        "src/build.py",
        "build",
        "src/rebuild/main.py",
        "src/..hidden.py",
        "src/admin.js",
        "src/key.py",
        "src/environment.py",
    ],
)
def test_ordinary_file_is_not_skipped(path: str) -> None:
    assert path_skip_reason(path, SENSITIVE_FILES) is None


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".ENV",
        "backend/.env",
        ".env.local",
        ".env.production",
        "config/prod.env",
        "certificates/server.pem",
        "server.KEY",
        "home/.ssh/id_rsa",
        "id_ed25519",
        ".npmrc",
        ".env.example/server.key",
    ],
)
def test_sensitive_file_is_skipped_by_default(path: str) -> None:
    assert path_skip_reason(path, SENSITIVE_FILES) is SkipReason.EXCLUDED_BY_CONFIGURATION


@pytest.mark.parametrize("path", [".env.example", "backend/.env.example"])
def test_env_example_is_included(path: str) -> None:
    assert path_skip_reason(path, SENSITIVE_FILES) is None


@pytest.mark.parametrize(
    ("path", "patterns", "excluded"),
    [
        (".env", (), False),
        ("tests/data/a.json", ("tests/data/*",), True),
        ("tests/data/deep/a.json", ("tests/data/*",), True),
        ("other/tests/data/a.json", ("tests/data/*",), False),
        ("private/notes.md", ("private",), True),
        ("notes.md", ("*.md", "!notes.md"), False),
        ("notes.md", ("!notes.md", "*.md"), True),
    ],
)
def test_configured_patterns(path: str, patterns: tuple[str, ...], excluded: bool) -> None:
    expected = SkipReason.EXCLUDED_BY_CONFIGURATION if excluded else None
    assert path_skip_reason(path, patterns) is expected


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (LFS_POINTER, SkipReason.LFS_POINTER),
        (LFS_POINTER.ljust(1023, b"\n"), SkipReason.LFS_POINTER),
        (LFS_POINTER.ljust(1024, b"\n"), None),
        (b"See " + LFS_POINTER, None),
        (b"\x89PNG\r\n\x1a\n\0\0", SkipReason.BINARY),
        ("text".encode("utf-16"), SkipReason.BINARY),
        (b"a" * 10_000 + b"\0", SkipReason.BINARY),
        ("café".encode("latin-1"), SkipReason.NOT_UTF8),
        (b"", None),
        ("नमस्ते".encode(), None),
        (b"\xef\xbb\xbfprint()\r\n", None),
    ],
)
def test_content(content: bytes, reason: SkipReason | None) -> None:
    assert content_skip_reason(content) is reason


@pytest.mark.parametrize(
    ("path", "language"),
    [
        ("src/main.py", "python"),
        ("src/App.TSX", "typescript"),
        ("types/index.d.ts", "typescript"),
        ("Dockerfile", "dockerfile"),
        ("deploy/Makefile", "makefile"),
        ("CMakeLists.txt", "cmake"),
        ("README.md", "markdown"),
        ("ci.yml", "yaml"),
        ("LICENSE", "unknown"),
        ("notes.txt", "unknown"),
        ("model.xyz", "unknown"),
        ("python/py", "unknown"),
        ("folder.py/data", "unknown"),
        (".py", "unknown"),
        ("name.", "unknown"),
    ],
)
def test_language(path: str, language: str) -> None:
    assert detect_language(path) == language
