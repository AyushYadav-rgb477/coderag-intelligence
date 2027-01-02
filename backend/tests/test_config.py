"""Tests for application settings."""

import os
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import PROJECT_ROOT, Settings
from app.parsers.memory_limit import MAX_MEMORY_MB

ENV_EXAMPLE = PROJECT_ROOT / ".env.example"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own variables and .env file from changing test results."""
    for name in list(os.environ):
        if name.upper().startswith("CODERAG_"):
            monkeypatch.delenv(name)
    monkeypatch.setitem(Settings.model_config, "env_file", None)


def test_defaults_need_no_configuration() -> None:
    settings = Settings()

    assert settings.log_level == "INFO"
    assert settings.data_dir == PROJECT_ROOT / ".data"


def test_environment_overrides_env_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("CODERAG_LOG_LEVEL=ERROR\nOTHER_TOOL_SETTING=x\n", encoding="utf-8")
    monkeypatch.setitem(Settings.model_config, "env_file", env_file)
    assert Settings().log_level == "ERROR"

    monkeypatch.setenv("CODERAG_LOG_LEVEL", "DEBUG")
    assert Settings().log_level == "DEBUG"


def test_invalid_value_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODERAG_LOG_LEVEL", "LOUD")

    with pytest.raises(ValidationError, match="log_level"):
        Settings()


@pytest.mark.parametrize(
    "name",
    [
        "CODERAG_MAX_REPOSITORY_MB",
        "CODERAG_FETCH_TIMEOUT_SECONDS",
        "CODERAG_MAX_FILE_MB",
        "CODERAG_MAX_INCLUDED_FILES",
        "CODERAG_MAX_SOURCE_MB",
        "CODERAG_MAX_SKIPPED_FILES",
        "CODERAG_INDEX_TIMEOUT_SECONDS",
        "CODERAG_PARSE_TIMEOUT_SECONDS",
        "CODERAG_PARSER_MEMORY_MB",
        "CODERAG_QDRANT_PORT",
        "CODERAG_QDRANT_TIMEOUT_SECONDS",
    ],
)
@pytest.mark.parametrize("value", ["0", "-1", "many"])
def test_limits_must_be_positive_numbers(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValidationError):
        Settings()


def test_default_source_limits() -> None:
    settings = Settings()

    assert settings.max_file_mb == 1
    assert settings.max_included_files == 5000
    assert settings.max_source_mb == 50
    assert settings.max_skipped_files == 50_000


def test_default_time_limits() -> None:
    settings = Settings()

    assert settings.fetch_timeout_seconds == 120
    assert settings.index_timeout_seconds == 600
    assert settings.parse_timeout_seconds == 10


def test_default_settings_of_qdrant() -> None:
    settings = Settings()

    assert settings.qdrant_port == 6333
    assert settings.qdrant_api_key is None
    assert settings.qdrant_timeout_seconds == 10


@pytest.mark.parametrize("value", [1, 65535])
def test_port_of_qdrant(monkeypatch: pytest.MonkeyPatch, value: int) -> None:
    monkeypatch.setenv("CODERAG_QDRANT_PORT", str(value))

    assert Settings().qdrant_port == value


@pytest.mark.parametrize("value", ["-1", "0", "65536", "99999", "6333.5"])
def test_port_of_qdrant_that_does_not_exist(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CODERAG_QDRANT_PORT", value)

    with pytest.raises(ValidationError, match="qdrant_port"):
        Settings()


def test_memory_of_the_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().parser_memory_mb == 512
    for value in (1, MAX_MEMORY_MB):
        monkeypatch.setenv("CODERAG_PARSER_MEMORY_MB", str(value))
        assert Settings().parser_memory_mb == value


@pytest.mark.parametrize("value", [str(MAX_MEMORY_MB + 1), str(2**64), "9" * 5000, "0.5", "inf"])
def test_memory_that_could_overflow_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("CODERAG_PARSER_MEMORY_MB", value)

    with pytest.raises(ValidationError, match="parser_memory_mb"):
        Settings()


def test_target_of_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    assert Settings().chunk_target_tokens == 384
    for value in (64, 512):
        monkeypatch.setenv("CODERAG_CHUNK_TARGET_TOKENS", str(value))
        assert Settings().chunk_target_tokens == value


@pytest.mark.parametrize("value", ["63", "513", "0", "-1", "many", "384.5"])
def test_target_outside_the_model_limit_is_rejected(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("CODERAG_CHUNK_TARGET_TOKENS", value)

    with pytest.raises(ValidationError, match="chunk_target_tokens"):
        Settings()


def test_excluded_files_are_a_json_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODERAG_EXCLUDED_FILES", '["*.secret", "!a.secret"]')
    assert Settings().excluded_files == ("*.secret", "!a.secret")

    monkeypatch.setenv("CODERAG_EXCLUDED_FILES", "[]")
    assert Settings().excluded_files == ()


@pytest.mark.parametrize("pattern", ["", "!", "secrets/", "/.env", "a//b"])
def test_pattern_that_never_matches_is_rejected(pattern: str) -> None:
    with pytest.raises(ValidationError, match="empty"):
        Settings(excluded_files=(pattern,))


def test_relative_data_dir_ignores_current_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODERAG_DATA_DIR", "storage")

    assert Settings().data_dir == PROJECT_ROOT / "storage"


def test_absolute_data_dir_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODERAG_DATA_DIR", str(tmp_path))

    assert Settings().data_dir == tmp_path.resolve()


def test_empty_value_uses_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODERAG_DATA_DIR", "")

    assert Settings().data_dir == PROJECT_ROOT / ".data"


def test_env_example_matches_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    documented = {line.split("=", 1)[0] for line in lines if line and not line.startswith("#")}
    expected = {f"CODERAG_{name.upper()}" for name in Settings.model_fields}
    assert documented == expected

    defaults = Settings()
    monkeypatch.setitem(Settings.model_config, "env_file", ENV_EXAMPLE)
    assert Settings() == defaults
