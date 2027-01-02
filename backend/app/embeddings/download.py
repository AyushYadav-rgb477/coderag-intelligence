"""Downloads the embedding model. Nothing else in the application uses the network for it.

The files are collected in ``<revision>.partial``. Its name changes to ``<revision>`` in one step,
after every file was checked, so an interrupted download never looks complete. The next one keeps
the files that are right and fetches the others again. See ADR 0019.
"""

import multiprocessing
import os
from collections.abc import Callable
from multiprocessing.connection import Connection
from pathlib import Path
from threading import Thread

from app.embeddings.model_files import (
    BGE_SMALL,
    ModelFile,
    ModelFilesError,
    PinnedModel,
    check_files,
    check_model,
    folder_names,
    has_expected_content,
    is_link,
    reject_links,
)
from app.ingestion.file_lock import FileLockedError, file_lock

# For everything together: fetching all files, checking them and moving the folder.
DOWNLOAD_TIMEOUT_SECONDS = 900

# The defaults of huggingface-hub, set here so that the environment cannot change them. They are
# the longest time without new data, and apply to each of its attempts. Only plain HTTPS follows
# them, so its other protocol, Xet, is switched off.
HUB_ENVIRONMENT = {
    "HF_HUB_DOWNLOAD_TIMEOUT": "10",
    "HF_HUB_ETAG_TIMEOUT": "10",
    "HF_HUB_DISABLE_XET": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
}

# Fetches one file of a model into a folder, under its own name.
Fetch = Callable[[PinnedModel, ModelFile, Path], None]


class ModelDownloadError(Exception):
    """The model could not be downloaded. The message can be shown to users."""


def fetch_from_hub(model: PinnedModel, file: ModelFile, directory: Path) -> None:
    """Fetch a file from Hugging Face, without any account that is stored on this computer."""
    os.environ.update(HUB_ENVIRONMENT)  # The library reads it once, while it is imported.
    from huggingface_hub import hf_hub_download

    hf_hub_download(
        model.name, file.name, revision=model.revision, local_dir=directory, token=False
    )


def download_model(
    data_dir: Path,
    model: PinnedModel = BGE_SMALL,
    fetch: Fetch = fetch_from_hub,
    timeout_seconds: float = DOWNLOAD_TIMEOUT_SECONDS,
) -> Path:
    """Download a model, or repair it, and return its folder. A complete one is only checked.

    This happens in a process of its own, because a call of the library cannot be interrupted.

    Raises:
        ModelDownloadError: It failed or took too long. What was there before is not usable then,
            unless it was complete.
    """
    # A new interpreter on every system, so that the process does not depend on this one's state.
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_work, args=(sender, data_dir, model, fetch), daemon=True)
    with receiver:
        try:
            with sender:
                process.start()
            # The connection also ends with the process, which then gives an EOFError.
            if not receiver.poll(timeout_seconds):
                raise ModelDownloadError(
                    f"Downloading the model took longer than {timeout_seconds:g} seconds. Run the "
                    "command again. Files that are complete are kept."
                )
            problem = receiver.recv()
        except EOFError:
            raise ModelDownloadError("The download ended unexpectedly. Try again.") from None
        finally:
            if process.pid is not None:
                process.kill()
                process.join()
    if problem is not None:
        raise ModelDownloadError(problem)
    return model.directory(data_dir)


def _work(sender: Connection, data_dir: Path, model: PinnedModel, fetch: Fetch) -> None:
    """Run in the other process, and send an error message or ``None``."""
    Thread(target=_end_with_parent, daemon=True).start()
    try:
        _download(data_dir, model, fetch)
    except FileLockedError:
        sender.send("Another process is downloading this model. Wait for it and try again.")
    except (ModelDownloadError, ModelFilesError) as error:
        sender.send(str(error))
    except Exception as error:
        # Libraries for networks have many kinds of errors, and the user needs to see the reason.
        sender.send(f"The model could not be downloaded. {type(error).__name__}: {error}")
    else:
        sender.send(None)


def _end_with_parent() -> None:
    """Nobody would stop this process after the time limit if the other one has crashed."""
    parent = multiprocessing.parent_process()
    if parent is not None:
        parent.join()
        os._exit(1)


def _download(data_dir: Path, model: PinnedModel, fetch: Fetch) -> None:
    directory = model.directory(data_dir)
    lock = directory.with_name(f"{model.revision}.lock")
    reject_links(data_dir, lock)
    directory.parent.mkdir(parents=True, exist_ok=True)
    with file_lock(lock):
        reject_links(data_dir, directory.parent)  # It may have changed until now.
        try:
            check_model(model, data_dir)
        except ModelFilesError:
            pass
        else:
            return

        partial = directory.with_name(f"{model.revision}.partial")
        if os.path.lexists(directory):
            # It is damaged. Its good files can be used again.
            _remove(partial)
            directory.rename(partial)
        if not _is_folder(partial):
            _remove(partial)
            partial.mkdir()
        _keep_good_files(partial, model.files)
        for file in model.files:
            if not (partial / file.name).exists():
                fetch(model, file, partial)
                if not has_expected_content(partial / file.name, file):
                    raise ModelDownloadError(
                        f"The downloaded file {file.name!r} does not have the expected SHA-256, so "
                        "the model is not used. Try again."
                    )
        # The library leaves its own notes in the folder. Fetching can take minutes, so check again.
        reject_links(data_dir, partial)
        _keep_good_files(partial, model.files)
        check_files(partial, model.files)
        partial.rename(directory)


def _keep_good_files(directory: Path, files: tuple[ModelFile, ...], prefix: str = "") -> None:
    """Delete everything that is not one of the files with the right content.

    Names are read one by one, because nobody knows how many there are. A system may skip some of
    them while others are deleted, so this repeats until there is nothing left to delete.
    """
    expected = {file.name: file for file in files}
    folders = folder_names(files)
    deleted = True
    while deleted:
        deleted = False
        with os.scandir(directory) as entries:
            for entry in entries:
                path, name = Path(entry.path), prefix + entry.name
                if name in folders and _is_folder(path):
                    _keep_good_files(path, files, f"{name}/")
                elif name not in expected or not has_expected_content(path, expected[name]):
                    _remove(path)
                    deleted = True


def _remove(path: Path) -> None:
    """Delete a file, a folder or a link if it exists. What a link points to is never touched."""
    if _is_folder(path):
        _remove_folder(path)
    else:
        path.unlink(missing_ok=True)


def _remove_folder(top: Path) -> None:
    """Delete a folder of any size and depth.

    ``shutil.rmtree`` would collect all names of a folder first. This always works in the deepest
    folder that it has found, and returns to the one above when that is empty.
    """
    folder = top
    while True:
        inner = None
        deleted = False
        with os.scandir(folder) as entries:
            for entry in entries:
                path = Path(entry.path)
                if _is_folder(path):
                    inner = path
                    break
                path.unlink()
                deleted = True
        if inner is not None:
            folder = inner
        elif not deleted:  # Otherwise read it again, as some names may have been skipped.
            folder.rmdir()
            if folder == top:
                return
            folder = folder.parent


def _is_folder(path: Path) -> bool:
    return path.is_dir() and not is_link(path)
