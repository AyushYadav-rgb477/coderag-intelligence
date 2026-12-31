"""Language detection from file names and extensions.

The content is not inspected, so an extension that several languages share gets its most common
language. For example, ``.h`` is reported as C although C++ projects use it too.
"""

UNKNOWN_LANGUAGE = "unknown"

LANGUAGES_BY_NAME = {
    "cmakelists.txt": "cmake",
    "containerfile": "dockerfile",
    "dockerfile": "dockerfile",
    "gemfile": "ruby",
    "gnumakefile": "makefile",
    "jenkinsfile": "groovy",
    "makefile": "makefile",
    "rakefile": "ruby",
}

LANGUAGES_BY_EXTENSION = {
    "bash": "shell",
    "bat": "batch",
    "c": "c",
    "cc": "cpp",
    "cjs": "javascript",
    "cmake": "cmake",
    "cmd": "batch",
    "cpp": "cpp",
    "cs": "csharp",
    "css": "css",
    "cts": "typescript",
    "cxx": "cpp",
    "dart": "dart",
    "dockerfile": "dockerfile",
    "ex": "elixir",
    "exs": "elixir",
    "go": "go",
    "gradle": "groovy",
    "graphql": "graphql",
    "groovy": "groovy",
    "h": "c",
    "hh": "cpp",
    "hpp": "cpp",
    "hs": "haskell",
    "htm": "html",
    "html": "html",
    "hxx": "cpp",
    "ini": "ini",
    "ipynb": "jupyter",
    "java": "java",
    "js": "javascript",
    "json": "json",
    "jsx": "javascript",
    "kt": "kotlin",
    "kts": "kotlin",
    "less": "less",
    "lua": "lua",
    "markdown": "markdown",
    "md": "markdown",
    "mjs": "javascript",
    "mk": "makefile",
    "mts": "typescript",
    "php": "php",
    "pl": "perl",
    "pm": "perl",
    "proto": "protobuf",
    "ps1": "powershell",
    "psm1": "powershell",
    "py": "python",
    "pyi": "python",
    "r": "r",
    "rb": "ruby",
    "rs": "rust",
    "rst": "restructuredtext",
    "sass": "sass",
    "scala": "scala",
    "scss": "scss",
    "sh": "shell",
    "sql": "sql",
    "svelte": "svelte",
    "swift": "swift",
    "tf": "terraform",
    "toml": "toml",
    "ts": "typescript",
    "tsx": "typescript",
    "vue": "vue",
    "xml": "xml",
    "yaml": "yaml",
    "yml": "yaml",
    "zsh": "shell",
}


def detect_language(path: str) -> str:
    """Return the language of a repository path, or ``UNKNOWN_LANGUAGE``."""
    name = path.rpartition("/")[2].lower()
    if name in LANGUAGES_BY_NAME:
        return LANGUAGES_BY_NAME[name]
    stem, _, extension = name.rpartition(".")
    # Without a stem the name is a hidden file, such as ".sh", and not an extension.
    return LANGUAGES_BY_EXTENSION.get(extension, UNKNOWN_LANGUAGE) if stem else UNKNOWN_LANGUAGE
