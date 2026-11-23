"""Install the embedding models from a folder copied from another computer (Q6).

For a Mac that can't reach Hugging Face. The source is a models folder that `irisk-rag setup models`
filled on another computer, or a copy of one. Only the configured models' own folders are copied,
first into a staging folder, so a copy that stops part way never sits among the models. The copies
must load and produce vectors offline before they replace anything, and again once in place before
they're recorded as set up, just as after a download. Nothing here uses the network.
"""

import json
import shutil
from pathlib import Path

from irisk_context_rag.embedding.download import ModelSetupError, check_models, model_folders
from irisk_context_rag.embedding.embedder import READY_FILE_NAME, ModelSet, write_ready_file

STAGING_SUFFIX = ".incoming"
_OLD_SUFFIX = ".old"
# Hugging Face's cache keeps each file once in blobs/ and links to it from snapshots/ where it can,
# as on macOS. Links are copied as the files they point to, so blobs/ would be a second copy.
_SKIPPED = frozenset({"blobs"})
# FastEmbed lists a model's files and their sizes here, with paths written by the computer that
# downloaded them. Windows writes "snapshots\<revision>\config.json", which macOS reads as a single
# file name, so FastEmbed there finds none of the files, skips its size check and warns "Local file
# sizes do not match the metadata" at every load (M9). "/" works on both. A test checks the name
# against FastEmbed's own.
FASTEMBED_METADATA_FILE = "files_metadata.json"


class CopyError(ModelSetupError):
    """The models couldn't be copied, or don't work after copying."""


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _copy_folder(folder: Path, target: Path, model_root: Path) -> None:
    """Copy a model's folder. A link is followed only to a file in the same model's folder, as the
    Hugging Face cache makes them; any other link, or anything but files and folders, is refused."""
    target.mkdir(parents=True)
    for entry in sorted(folder.iterdir()):
        if folder == model_root and entry.name in _SKIPPED:
            continue
        destination = target / entry.name
        if _is_link(entry):
            try:
                resolved = entry.resolve(strict=True)
            except (OSError, RuntimeError):
                raise CopyError(f"{entry} is a link that leads nowhere") from None
            if not resolved.is_relative_to(model_root.resolve()) or not resolved.is_file():
                raise CopyError(f"{entry} is a link to something outside its model's folder")
            shutil.copyfile(resolved, destination)
        elif entry.is_dir():
            _copy_folder(entry, destination, model_root)
        elif entry.is_file():
            shutil.copyfile(entry, destination)
        else:
            raise CopyError(f"{entry} isn't a regular file or folder")


def _portable_metadata(model_folder: Path) -> None:
    """Write the paths in FastEmbed's file list with "/". Anything unexpected is left as it is,
    for the load check that follows to judge."""
    path = model_folder / FASTEMBED_METADATA_FILE
    try:
        files = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
        return
    if not isinstance(files, dict):
        return
    portable = {name.replace("\\", "/"): details for name, details in files.items()}
    if portable != files:
        path.write_text(json.dumps(portable), encoding="utf-8")


def _replace(staged: Path, target: Path) -> None:
    """Put a staged folder in place of the old one. Each rename is a single step."""
    old = target.with_name(target.name + _OLD_SUFFIX)
    shutil.rmtree(old, ignore_errors=True)
    if target.exists():
        target.rename(old)
    staged.rename(target)
    shutil.rmtree(old, ignore_errors=True)


def install_models_from(source: Path, models_dir: Path, models: ModelSet) -> None:
    """Copy both models from source into the models folder, check them, and record them as ready.

    Raises CopyError. If it fails before the copies are in place, the models folder is unchanged.
    """
    source = source.expanduser()
    if not source.is_dir():
        raise CopyError(f"{source} isn't a folder")
    source = source.resolve()
    models_dir.parent.mkdir(parents=True, exist_ok=True)
    if source.is_relative_to(models_dir.resolve()):
        raise CopyError("that's this computer's own models folder, so there's nothing to copy")
    folders = model_folders(models)
    missing = [name for name, folder in folders.items() if not (source / folder).is_dir()]
    if missing:
        raise CopyError(
            f"{source} doesn't hold {' or '.join(missing)}. Copy the whole models folder from a "
            "computer where `irisk-rag setup models` worked"
        )

    staging = models_dir.with_name(models_dir.name + STAGING_SUFFIX)
    shutil.rmtree(staging, ignore_errors=True)  # Left by a copy that stopped part way.
    try:
        for folder in folders.values():
            _copy_folder(source / folder, staging / folder, source / folder)
            _portable_metadata(staging / folder)
        try:
            check_models(staging, models, "were copied")
        except ModelSetupError as exc:
            raise CopyError(f"{exc}, so they weren't installed") from None
        models_dir.mkdir(exist_ok=True)
        (models_dir / READY_FILE_NAME).unlink(missing_ok=True)  # Not ready while files change.
        for folder in folders.values():
            _replace(staging / folder, models_dir / folder)
    except OSError as exc:
        raise CopyError(f"the copy failed: {exc.strerror or exc}") from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    try:
        check_models(models_dir, models, "were copied")
    except ModelSetupError as exc:
        raise CopyError(str(exc)) from None
    write_ready_file(models_dir, models)
