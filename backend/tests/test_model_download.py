import hashlib
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from app.chunking.tokenizer import TOKENIZER_SHA256
from app.config import PROJECT_ROOT
from app.embeddings import __main__ as command_line
from app.embeddings.download import ModelDownloadError, download_model
from app.embeddings.model_files import (
    BGE_SMALL,
    ModelFile,
    ModelFilesError,
    PinnedModel,
    check_model,
)
from app.ingestion.file_lock import file_lock

CONTENTS = {
    "config.json": b"{}",
    "1_Pooling/config.json": b"pooling",
    "model.safetensors": b"weights" * 1000,
}
MODEL = PinnedModel(
    name="owner/tiny-model",
    revision="0123abcd",
    files=tuple(
        ModelFile(name, len(content), hashlib.sha256(content).hexdigest())
        for name, content in CONTENTS.items()
    ),
)


# These run in the process of the download, so they leave their traces in files.


def write(directory: Path, name: str, content: bytes) -> None:
    path = directory / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(content)


def fetch(model: PinnedModel, file: ModelFile, directory: Path) -> None:
    with (directory.parent / "fetched.txt").open("a") as log:
        log.write(file.name + "\n")
    write(directory, file.name, CONTENTS[file.name])
    # Like huggingface-hub, which keeps notes in the folder.
    (directory / ".cache" / "huggingface").mkdir(parents=True, exist_ok=True)
    write(directory, ".cache/note", b"note")


def fetch_and_crash_at_weights(model: PinnedModel, file: ModelFile, directory: Path) -> None:
    if file.name == "model.safetensors":
        write(directory, file.name, CONTENTS[file.name][:100])
        os._exit(1)
    fetch(model, file, directory)


def fetch_and_hang_at_weights(model: PinnedModel, file: ModelFile, directory: Path) -> None:
    if file.name == "model.safetensors":
        write(directory, file.name, CONTENTS[file.name][:100])
        write(directory.parent, "hanging", b"")
        time.sleep(60)
    fetch(model, file, directory)


def fetch_without_network(model: PinnedModel, file: ModelFile, directory: Path) -> None:
    raise ConnectionError("no network")


def fetch_wrong_content(model: PinnedModel, file: ModelFile, directory: Path) -> None:
    write(directory, file.name, b"x" * file.size)


def fetch_and_watch_cleanup(model: PinnedModel, file: ModelFile, directory: Path) -> None:
    """Add files that do not belong there, and fail if their names are collected before deletion."""
    fetch(model, file, directory)
    if file != model.files[-1]:
        return
    for number in range(3):
        write(directory, f"extra-{number}", b"")
        write(directory, f"extra-folder/extra-{number}", b"")
    scandir, listdir = os.scandir, os.listdir

    @contextmanager
    def watched(path: Path) -> Iterator[Iterator[os.DirEntry[str]]]:
        def one_by_one() -> Iterator[os.DirEntry[str]]:
            for entry in entries:
                yield entry
                if entry.name.startswith("extra") and entry.name in listdir(path):
                    raise AssertionError(f"{entry.name} was still there when the next was read")

        with scandir(path) as entries:
            yield one_by_one()

    patch.object(os, "scandir", watched).start()
    patch.object(os, "listdir", side_effect=AssertionError("read a whole folder at once")).start()


def fetched(data_dir: Path) -> list[str]:
    log = MODEL.directory(data_dir).parent / "fetched.txt"
    names = log.read_text().split() if log.exists() else []
    log.unlink(missing_ok=True)
    return names


def partial_directory(data_dir: Path) -> Path:
    return MODEL.directory(data_dir).with_name("0123abcd.partial")


@pytest.fixture
def complete(tmp_path: Path) -> Path:
    """The folder of a complete model, made without a download."""
    directory = MODEL.directory(tmp_path)
    directory.mkdir(parents=True)
    for name, content in CONTENTS.items():
        write(directory, name, content)
    return directory


def make_link(link: Path, target: Path) -> None:
    """Create a symbolic link, or a junction where Windows allows no symbolic links."""
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        if sys.platform != "win32" or not target.is_dir():
            pytest.skip("This account cannot create symbolic links to files.")
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def test_the_pinned_model_has_only_safe_files() -> None:
    files = {file.name: file for file in BGE_SMALL.files}

    assert files["tokenizer.json"].sha256 == TOKENIZER_SHA256
    assert {Path(name).suffix for name in files} == {".json", ".txt", ".safetensors"}
    assert sum(file.size for file in BGE_SMALL.files) == 134_411_157


def test_git_ignores_model_files() -> None:
    names = [
        ".data/models/bge-small-en-v1.5/revision/config.json",
        "backend/model.safetensors",
    ]
    result = subprocess.run(
        ["git", "check-ignore", *names], cwd=PROJECT_ROOT, capture_output=True, text=True
    )
    assert result.stdout.split() == names


def test_download_publishes_a_checked_folder(tmp_path: Path) -> None:
    directory = download_model(tmp_path, MODEL, fetch)

    assert directory == tmp_path / "models" / "tiny-model" / "0123abcd"
    assert check_model(MODEL, tmp_path) == directory
    assert sorted(fetched(tmp_path)) == sorted(CONTENTS)
    assert not partial_directory(tmp_path).exists()


def test_a_complete_model_is_not_downloaded_again(tmp_path: Path, complete: Path) -> None:
    assert download_model(tmp_path, MODEL, fetch_without_network) == complete


def test_an_interrupted_download_continues_with_the_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ModelDownloadError, match="ended unexpectedly"):
        download_model(tmp_path, MODEL, fetch_and_crash_at_weights)
    with pytest.raises(ModelFilesError, match="not downloaded"):
        check_model(MODEL, tmp_path)
    assert (partial_directory(tmp_path) / "model.safetensors").stat().st_size == 100
    fetched(tmp_path)

    download_model(tmp_path, MODEL, fetch)

    assert fetched(tmp_path) == ["model.safetensors"]
    check_model(MODEL, tmp_path)


def test_the_time_limit_stops_a_running_download(tmp_path: Path) -> None:
    started = time.monotonic()
    with pytest.raises(ModelDownloadError, match="longer than 5 seconds"):
        download_model(tmp_path, MODEL, fetch_and_hang_at_weights, timeout_seconds=5)

    assert time.monotonic() - started < 30  # The download itself would take a minute.
    assert (MODEL.directory(tmp_path).parent / "hanging").exists()
    assert not MODEL.directory(tmp_path).exists()
    download_model(tmp_path, MODEL, fetch)  # The stopped process has released its lock.


def test_a_download_ends_with_the_process_that_started_it(tmp_path: Path) -> None:
    script = """
import sys
from pathlib import Path
from app.embeddings.download import download_model
from test_model_download import MODEL, fetch_and_hang_at_weights
if __name__ == "__main__":
    download_model(Path(sys.argv[1]), MODEL, fetch_and_hang_at_weights)
"""
    tests = Path(__file__).parent
    file = tmp_path / "start.py"
    file.write_text(script)
    with subprocess.Popen(
        # Without the launcher of a virtual environment, which would be the one that is killed.
        [getattr(sys, "_base_executable", sys.executable), str(file), str(tmp_path)],
        env=os.environ
        | {"PYTHONPATH": os.pathsep.join([str(tests), str(tests.parent), *sys.path])},
    ) as process:
        hanging = MODEL.directory(tmp_path).parent / "hanging"
        wait_for(hanging.exists)
        process.kill()

    def succeeds() -> bool:
        try:
            download_model(tmp_path, MODEL, fetch)
        except ModelDownloadError:
            return False
        return True

    wait_for(succeeds)


def wait_for(condition: Callable[[], bool]) -> None:
    end = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < end
        time.sleep(0.1)


def test_a_failed_download_gives_the_reason(tmp_path: Path) -> None:
    with pytest.raises(ModelDownloadError, match="ConnectionError: no network"):
        download_model(tmp_path, MODEL, fetch_without_network)
    assert not MODEL.directory(tmp_path).exists()


def test_downloaded_files_need_the_right_checksum(tmp_path: Path) -> None:
    with pytest.raises(ModelDownloadError, match="not have the expected SHA-256"):
        download_model(tmp_path, MODEL, fetch_wrong_content)
    assert not MODEL.directory(tmp_path).exists()


def test_the_library_gets_the_pinned_revision_and_fixed_limits() -> None:
    script = """
from pathlib import Path
import huggingface_hub
from app.embeddings.download import fetch_from_hub
from app.embeddings.model_files import BGE_SMALL
# The package reads its settings later than this, as in the real command.
def show(*arguments, **options):
    from huggingface_hub import constants
    print(*arguments, options["revision"], options["token"])
    print(constants.HF_HUB_DOWNLOAD_TIMEOUT, constants.HF_HUB_ETAG_TIMEOUT)
    print(constants.HF_HUB_DISABLE_XET, constants.HF_HUB_DISABLE_TELEMETRY)
huggingface_hub.hf_hub_download = show
fetch_from_hub(BGE_SMALL, BGE_SMALL.files[0], Path("unused"))
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=os.environ
        | {
            "PYTHONPATH": str(PROJECT_ROOT / "backend"),
            "HF_HUB_DOWNLOAD_TIMEOUT": "9999",
            "HF_HUB_DISABLE_XET": "0",
        },
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.splitlines() == [
        "BAAI/bge-small-en-v1.5 1_Pooling/config.json "
        "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a False",
        "10 10",
        "True True",
    ]


def test_two_downloads_cannot_run_together(tmp_path: Path) -> None:
    directory = MODEL.directory(tmp_path)
    directory.parent.mkdir(parents=True)
    with (
        file_lock(directory.with_name("0123abcd.lock")),
        pytest.raises(ModelDownloadError, match="Another process"),
    ):
        download_model(tmp_path, MODEL, fetch)


@pytest.mark.parametrize("name", CONTENTS)
def test_a_missing_file_is_found_and_repaired(tmp_path: Path, complete: Path, name: str) -> None:
    (complete / name).unlink()
    with pytest.raises(ModelFilesError, match="is missing"):
        check_model(MODEL, tmp_path)

    download_model(tmp_path, MODEL, fetch)

    assert fetched(tmp_path) == [name]


@pytest.mark.parametrize("change", ["same size", "shorter"])
def test_a_corrupted_file_is_found_and_repaired(
    tmp_path: Path, complete: Path, change: str
) -> None:
    content = CONTENTS["model.safetensors"]
    wrong = b"W" + content[1:] if change == "same size" else content[:-1]
    (complete / "model.safetensors").write_bytes(wrong)
    with pytest.raises(ModelFilesError, match=r"'model\.safetensors' has the wrong content"):
        check_model(MODEL, tmp_path)

    download_model(tmp_path, MODEL, fetch)

    assert fetched(tmp_path) == ["model.safetensors"]


@pytest.mark.parametrize("name", ["modeling_evil.py", "pytorch_model.bin", "1_Pooling/extra.json"])
def test_an_unexpected_file_is_rejected_and_removed(
    tmp_path: Path, complete: Path, name: str
) -> None:
    (complete / name).write_bytes(b"")
    with pytest.raises(ModelFilesError, match="does not belong to it"):
        check_model(MODEL, tmp_path)

    download_model(tmp_path, MODEL, fetch_without_network)

    check_model(MODEL, tmp_path)


def test_an_unexpected_folder_is_rejected(tmp_path: Path, complete: Path) -> None:
    (complete / "2_Dense").mkdir()
    with pytest.raises(ModelFilesError, match="the folder '2_Dense' does not belong to it"):
        check_model(MODEL, tmp_path)


def test_a_folder_in_place_of_a_file_is_rejected(tmp_path: Path, complete: Path) -> None:
    (complete / "config.json").unlink()
    (complete / "config.json").mkdir()
    with pytest.raises(ModelFilesError, match="does not belong to it"):
        check_model(MODEL, tmp_path)
    download_model(tmp_path, MODEL, fetch)


def test_a_linked_file_is_rejected_although_its_content_is_right(
    tmp_path: Path, complete: Path
) -> None:
    target = tmp_path / "weights"
    (complete / "model.safetensors").rename(target)
    make_link(complete / "model.safetensors", target)
    with pytest.raises(ModelFilesError, match="is a link"):
        check_model(MODEL, tmp_path)

    download_model(tmp_path, MODEL, fetch)

    assert target.read_bytes() == CONTENTS["model.safetensors"]


@pytest.mark.parametrize("place", ["inner", "model"])
def test_a_linked_folder_is_rejected_and_its_target_is_kept(
    tmp_path: Path, complete: Path, place: str
) -> None:
    linked = complete / "1_Pooling" if place == "inner" else complete
    target = tmp_path / "target"
    shutil.move(linked, target)
    make_link(linked, target)
    with pytest.raises(ModelFilesError, match="link"):
        check_model(MODEL, tmp_path)
    before = sorted(path.name for path in target.rglob("*"))

    download_model(tmp_path, MODEL, fetch)

    assert sorted(path.name for path in target.rglob("*")) == before
    check_model(MODEL, tmp_path)


def contents(directory: Path) -> dict[str, bytes | None]:
    """Everything in a folder, with ``None`` for folders."""
    return {
        str(path.relative_to(directory)): path.read_bytes() if path.is_file() else None
        for path in directory.rglob("*")
    }


@pytest.mark.parametrize("behind_link", ["nothing", "private file", "complete model"])
@pytest.mark.parametrize("level", ["models", "models/tiny-model"])
def test_a_link_above_the_model_is_rejected_and_its_target_is_kept(
    tmp_path: Path, level: str, behind_link: str
) -> None:
    data_dir, outside = tmp_path / "data", tmp_path / "outside"
    link = data_dir / level
    target = outside / MODEL.directory(data_dir).relative_to(link)
    outside.mkdir()
    if behind_link == "private file":
        target.mkdir(parents=True)
        write(target, "private.txt", b"private")
    elif behind_link == "complete model":
        target.mkdir(parents=True)
        for name, content in CONTENTS.items():
            write(target, name, content)
    link.parent.mkdir(parents=True)
    make_link(link, outside)
    before = contents(outside)

    with pytest.raises(ModelDownloadError, match=f"'{link.name}' is a link"):
        download_model(data_dir, MODEL, fetch)
    with pytest.raises(ModelFilesError, match=f"'{link.name}' is a link"):
        check_model(MODEL, data_dir)

    assert contents(outside) == before  # Also without a lock file or new folders.


def test_a_linked_lock_file_is_rejected(tmp_path: Path) -> None:
    directory = MODEL.directory(tmp_path)
    directory.parent.mkdir(parents=True)
    target = tmp_path / "outside"
    make_link(directory.with_name("0123abcd.lock"), target)

    with pytest.raises(ModelDownloadError, match=r"'0123abcd\.lock' is a link"):
        download_model(tmp_path, MODEL, fetch)

    assert not target.exists()


def test_a_linked_folder_of_a_partial_download_is_replaced(tmp_path: Path) -> None:
    partial = partial_directory(tmp_path)
    partial.parent.mkdir(parents=True)
    target = tmp_path / "outside"
    target.mkdir()
    write(target, "private.txt", b"private")
    make_link(partial, target)

    download_model(tmp_path, MODEL, fetch)

    assert contents(target) == {"private.txt": b"private"}
    check_model(MODEL, tmp_path)


def test_deleting_an_unexpected_folder_keeps_what_its_links_point_to(
    tmp_path: Path, complete: Path
) -> None:
    target = tmp_path / "outside"
    target.mkdir()
    write(target, "private.txt", b"private")
    inner = complete / "extra" / "one" / "two"
    inner.mkdir(parents=True)
    write(inner, "file", b"")
    make_link(inner / "link", target)

    download_model(tmp_path, MODEL, fetch_without_network)

    assert contents(target) == {"private.txt": b"private"}
    check_model(MODEL, tmp_path)


def test_cleanup_reads_and_deletes_one_entry_at_a_time(tmp_path: Path) -> None:
    download_model(tmp_path, MODEL, fetch_and_watch_cleanup)

    check_model(MODEL, tmp_path)


def test_command_reports_success_and_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CODERAG_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(command_line, "download_model", lambda data_dir: data_dir / "models")
    assert command_line.main(["download"]) == 0
    assert str(tmp_path / "models") in capsys.readouterr().out

    def fail(data_dir: Path) -> Path:
        raise ModelDownloadError("no network")

    monkeypatch.setattr(command_line, "download_model", fail)
    assert command_line.main(["download"]) == 1
    assert "Error: no network" in capsys.readouterr().err

    monkeypatch.setenv("CODERAG_MAX_FILE_MB", "0")
    assert command_line.main(["download"]) == 1
    assert "max_file_mb" in capsys.readouterr().err
