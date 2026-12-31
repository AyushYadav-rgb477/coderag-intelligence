"""Rules that decide which repository files are skipped, and why.

The rules look only at a path or at bytes in memory. They never open a file.
"""

from collections.abc import Sequence
from enum import StrEnum
from fnmatch import fnmatchcase


class SkipReason(StrEnum):
    """Why a file was skipped. The values are stored, so never change or reuse one."""

    INVALID_PATH = "invalid_path"
    SYMBOLIC_LINK = "symbolic_link"
    SUBMODULE = "submodule"
    EXCLUDED_BY_CONFIGURATION = "excluded_by_configuration"
    DEPENDENCY = "dependency"
    BUILD_OUTPUT = "build_output"
    GENERATED = "generated"
    FILE_TOO_LARGE = "file_too_large"
    LFS_POINTER = "lfs_pointer"
    BINARY = "binary"
    NOT_UTF8 = "not_utf8"


DEPENDENCY_FOLDERS = frozenset(
    {
        ".venv",
        "bower_components",
        "node_modules",
        "site-packages",
        "third_party",
        "vendor",
        "venv",
    }
)
BUILD_FOLDERS = frozenset(
    {".gradle", ".next", ".nuxt", ".svelte-kit", "__pycache__", "build", "dist", "target"}
)
GENERATED_NAMES = frozenset(
    {
        "bun.lock",
        "cargo.lock",
        "composer.lock",
        "gemfile.lock",
        "go.sum",
        "npm-shrinkwrap.json",
        "package-lock.json",
        "pipfile.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "uv.lock",
        "yarn.lock",
    }
)
GENERATED_SUFFIXES = (
    ".css.map",
    ".js.map",
    ".min.css",
    ".min.js",
    ".pb.go",
    "_pb2.py",
    "_pb2.pyi",
    "_pb2_grpc.py",
)

# The Git LFS specification says that a pointer starts with this line and is smaller than this.
LFS_FIRST_LINE = b"version https://git-lfs.github.com/spec/v1\n"
LFS_POINTER_SIZE = 1024


def path_skip_reason(path: str, excluded_files: Sequence[str]) -> SkipReason | None:
    """Return why a path is skipped, or ``None`` if the content must decide."""
    parts = path.split("/")
    # Git does not normally store such paths, but a hostile repository can.
    if any(part in {"", ".", ".."} for part in parts):
        return SkipReason.INVALID_PATH
    if _matches(path, excluded_files):
        return SkipReason.EXCLUDED_BY_CONFIGURATION

    folders, name = parts[:-1], parts[-1].lower()
    if not DEPENDENCY_FOLDERS.isdisjoint(folders):
        return SkipReason.DEPENDENCY
    if not BUILD_FOLDERS.isdisjoint(folders):
        return SkipReason.BUILD_OUTPUT
    if name in GENERATED_NAMES or name.endswith(GENERATED_SUFFIXES):
        return SkipReason.GENERATED
    return None


def content_skip_reason(content: bytes) -> SkipReason | None:
    """Return why a file with this content is skipped, or ``None`` if it is included."""
    if len(content) < LFS_POINTER_SIZE and content.startswith(LFS_FIRST_LINE):
        return SkipReason.LFS_POINTER
    if b"\0" in content:
        return SkipReason.BINARY
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return SkipReason.NOT_UTF8
    return None


def _matches(path: str, patterns: Sequence[str]) -> bool:
    """Apply the patterns in order. The last one that matches decides, as in ``.gitignore``.

    Letter case is ignored. A pattern without a slash is compared with the file name and every
    folder name. A pattern with a slash is compared with the whole path, and its ``*`` also
    matches slashes. A pattern that starts with ``!`` includes the file again.
    """
    path = path.lower()
    names = path.split("/")
    matched = False
    for pattern in patterns:
        glob = pattern.removeprefix("!").lower()
        candidates = [path] if "/" in glob else names
        if any(fnmatchcase(candidate, glob) for candidate in candidates):
            matched = not pattern.startswith("!")
    return matched
