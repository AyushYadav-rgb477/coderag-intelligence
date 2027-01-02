"""The files of the embedding model: which ones it needs, where they are, and how they are checked.

A model file decides what the application calculates, and some kinds of files can run code. So only
the files listed here are accepted, with exactly these contents. See ADR 0019.
"""

import hashlib
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from app.chunking.tokenizer import TOKENIZER_SHA256
from app.embeddings.model import EmbeddingError

DOWNLOAD_COMMAND = "uv run python -m app.embeddings download"


class ModelFilesError(EmbeddingError):
    """The files of the model cannot be used. The message can be shown to users."""


@dataclass(frozen=True, slots=True)
class ModelFile:
    """One file, named by its path in the model's folder with forward slashes."""

    name: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class PinnedModel:
    """One exact version of a model on Hugging Face."""

    name: str
    revision: str
    files: tuple[ModelFile, ...]

    def directory(self, data_dir: Path) -> Path:
        """Return the folder of the complete model. It may not exist."""
        return data_dir / "models" / self.name.split("/")[-1] / self.revision


# Hugging Face publishes the SHA-256 of the weights. The others were calculated from files whose Git
# blob IDs are the published ones of this revision.
BGE_SMALL = PinnedModel(
    name="BAAI/bge-small-en-v1.5",
    revision="5c38ec7c405ec4b44b94cc5a9bb96e735b38267a",
    files=(
        ModelFile(
            "1_Pooling/config.json",
            190,
            "d1caf60c96f5fba2157c0c26b76d80818fad6cf0b8eb5e73ec372ff9818eba5c",
        ),
        ModelFile(
            "config.json",
            743,
            "094f8e891b932f2000c92cfc663bac4c62069f5d8af5b5278c4306aef3084750",
        ),
        ModelFile(
            "config_sentence_transformers.json",
            124,
            "940d5f50db195fa6e5e6a4f122c095f77880de259d74b14a65779ed48bdd7c56",
        ),
        ModelFile(
            "model.safetensors",
            133_466_304,
            "3c9f31665447c8911517620762200d2245a2518d6e7208acc78cd9db317e21ad",
        ),
        ModelFile(
            "modules.json",
            349,
            "84e40c8e006c9b1d6c122e02cba9b02458120b5fb0c87b746c41e0207cf642cf",
        ),
        ModelFile(
            "sentence_bert_config.json",
            52,
            "84e39fda68ccbff05bfa723ae9c0e70e23e2ec373b76e0f8c6e71af72a693cbf",
        ),
        ModelFile(
            "special_tokens_map.json",
            125,
            "b6d346be366a7d1d48332dbc9fdf3bf8960b5d879522b7799ddba59e76237ee3",
        ),
        ModelFile("tokenizer.json", 711_396, TOKENIZER_SHA256),
        ModelFile(
            "tokenizer_config.json",
            366,
            "9261e7d79b44c8195c1cada2b453e55b00aeb81e907a6664974b4d7776172ab3",
        ),
        ModelFile(
            "vocab.txt",
            231_508,
            "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3",
        ),
    ),
)


def check_model(model: PinnedModel, data_dir: Path) -> Path:
    """Return the folder of a model after checking every file in it.

    Raises:
        ModelFilesError: The model is missing, its folder is not exactly as expected, or a link
            leads to it.
    """
    directory = model.directory(data_dir)
    try:
        reject_links(data_dir, directory.parent)
        if not os.path.lexists(directory):
            raise ModelFilesError(
                f"The model {model.name} is not downloaded. Run '{DOWNLOAD_COMMAND}' first."
            )
        check_files(directory, model.files)
    except OSError as error:
        raise ModelFilesError(
            f"The files of the model {model.name} could not be read ({type(error).__name__})."
        ) from error
    return directory


def reject_links(data_dir: Path, path: Path) -> None:
    """Check that nothing between the data directory and a path, which is included, is a link.

    Files behind a link are outside the data directory and belong to someone else. The data
    directory itself may be a link, because the user chose it. Parts that do not exist are fine.

    Raises:
        ModelFilesError: There is a link.
    """
    part = data_dir
    for name in path.relative_to(data_dir).parts:
        part /= name
        if is_link(part):
            raise ModelFilesError(
                f"{name!r} is a link, so the model would be outside the data directory. Remove the "
                f"link and run '{DOWNLOAD_COMMAND}'."
            )


def check_files(directory: Path, files: tuple[ModelFile, ...]) -> None:
    """Check that a folder has exactly these files, with the right contents and without links.

    Raises:
        ModelFilesError: Something is missing, different or unexpected.
        OSError: A file could not be read.
    """
    if is_link(directory) or not directory.is_dir():
        raise _damaged("its folder is a link or no folder")
    expected = {file.name: file for file in files}
    folders = folder_names(files)
    found = set()
    for name, entry in _entries(directory):
        if is_link(Path(entry.path)):
            raise _damaged(f"{name!r} is a link")
        if entry.is_dir(follow_symlinks=False):
            if name not in folders:
                raise _damaged(f"the folder {name!r} does not belong to it")
        elif name not in expected:
            raise _damaged(f"{name!r} does not belong to it")
        else:
            found.add(name)
    for name, file in expected.items():
        if name not in found:
            raise _damaged(f"{name!r} is missing")
        if not has_expected_content(directory / name, file):
            raise _damaged(f"{name!r} has the wrong content")


def has_expected_content(path: Path, file: ModelFile) -> bool:
    """Return whether an ordinary file has the expected size and SHA-256."""
    if is_link(path) or not path.is_file() or path.stat().st_size != file.size:
        return False
    with path.open("rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest() == file.sha256


def is_link(path: Path) -> bool:
    """Return whether a path is a symbolic link, or a junction, its relative in Windows."""
    return path.is_symlink() or path.is_junction()


def folder_names(files: tuple[ModelFile, ...]) -> set[str]:
    """Return the folders that contain the files, without the top one."""
    return {
        "/".join(parts[:end])
        for parts in (file.name.split("/") for file in files)
        for end in range(1, len(parts))
    }


def _entries(directory: Path, prefix: str = "") -> Iterator[tuple[str, os.DirEntry[str]]]:
    """Yield everything in a folder. A folder comes before its content, and links are not followed.

    The caller must stop at a link.
    """
    with os.scandir(directory) as entries:
        for entry in entries:
            name = prefix + entry.name
            yield name, entry
            if entry.is_dir(follow_symlinks=False):
                yield from _entries(Path(entry.path), f"{name}/")


def _damaged(reason: str) -> ModelFilesError:
    return ModelFilesError(
        f"The downloaded model cannot be used: {reason}. Run '{DOWNLOAD_COMMAND}' to repair it."
    )
