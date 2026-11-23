"""Download the embedding models: what `irisk-rag setup models` runs, and its worker process.

This is the only code that fetches models from the internet. The download runs in its own process
because the Hugging Face library reads its settings once, when it's imported. A fresh process lets
those settings keep every file it writes inside the models folder, instead of ~/.cache/huggingface,
and stops it from sending a personal access token if the machine happens to have one.
"""

import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from irisk_context_rag.embedding.embedder import (
    READY_FILE_NAME,
    Embedder,
    ModelSet,
    ModelsNotReadyError,
    write_ready_file,
)

HF_HOME_DIR_NAME = "huggingface"
_CHECK_TEXT = "Payment retries are scheduled by RetryJob."
_HF_PREFIXES = ("HF_", "HUGGINGFACE_", "HUGGING_FACE_")


class ModelSetupError(Exception):
    """The models couldn't be set up. The message says why, and is safe to show."""


class DownloadError(ModelSetupError):
    """The models couldn't be downloaded, or don't work after downloading."""


def _descriptions(model_class: type) -> dict[str, dict]:
    return {model["model"].lower(): model for model in model_class.list_supported_models()}


def model_folders(models: ModelSet) -> dict[str, str]:
    """Return the folder that holds each model inside the models folder, by model name.

    FastEmbed downloads a model from a Hugging Face repository, which can differ from the model's
    name, and keeps it in Hugging Face's cache layout: models--<owner>--<repository>.
    """
    from fastembed import SparseTextEmbedding, TextEmbedding

    folders = {}
    for model_class, name in ((TextEmbedding, models.dense), (SparseTextEmbedding, models.sparse)):
        repository = _descriptions(model_class)[name.lower()]["sources"]["hf"]
        if not repository:
            raise ModelSetupError(f"{name} isn't kept in a folder that can be copied")
        folders[name] = "models--" + repository.replace("/", "--")
    return folders


def check_models(models_dir: Path, models: ModelSet, done: str) -> None:
    """Prove both models load from the folder and produce vectors, without the internet."""
    try:
        embedder = Embedder(models_dir, models)
        vectors = embedder.embed_documents([_CHECK_TEXT])[0]
    except ModelsNotReadyError:
        raise ModelSetupError(f"the models {done}, but couldn't be loaded") from None
    if len(vectors.dense) != embedder.dimensions or not vectors.sparse.indices:
        raise ModelSetupError(f"the models {done}, but produced empty vectors")


def model_problems(models: ModelSet) -> list[str]:
    """Return why FastEmbed can't provide the configured models. Uses no network."""
    from fastembed import SparseTextEmbedding, TextEmbedding

    problems = []
    if models.dense.lower() not in _descriptions(TextEmbedding):
        problems.append(f"embedding.dense_model: FastEmbed has no dense model '{models.dense}'")
    if models.sparse.lower() not in _descriptions(SparseTextEmbedding):
        problems.append(f"embedding.sparse_model: FastEmbed has no sparse model '{models.sparse}'")
    return problems


def download_sizes_mb(models: ModelSet) -> dict[str, int]:
    """Return each model's download size in MB, as FastEmbed lists it."""
    from fastembed import SparseTextEmbedding, TextEmbedding

    dense = _descriptions(TextEmbedding)[models.dense.lower()]
    sparse = _descriptions(SparseTextEmbedding)[models.sparse.lower()]
    return {
        models.dense: round(dense["size_in_GB"] * 1000),
        models.sparse: round(sparse["size_in_GB"] * 1000),
    }


def worker_environment(models_dir: Path, base: Mapping[str, str]) -> dict[str, str]:
    """Return the worker's environment: the caller's, with every Hugging Face setting replaced."""
    environment = {
        name: value for name, value in base.items() if not name.upper().startswith(_HF_PREFIXES)
    }
    environment.update(
        {
            "HF_HOME": str(models_dir / HF_HOME_DIR_NAME),
            # Xet transfers keep a cache of their own. Plain downloads keep one copy of each file.
            "HF_HUB_DISABLE_XET": "1",
            "HF_HUB_DISABLE_TELEMETRY": "1",
            "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
            # Windows often can't make symlinks, so files are copied instead. macOS can.
            "HF_HUB_DISABLE_SYMLINKS_WARNING": "1",
        }
    )
    return environment


def _worker_command(models_dir: Path, models: ModelSet) -> list[str]:
    # -I ignores the current folder and PYTHON* settings, as the parse worker does.
    return [
        sys.executable,
        "-I",
        "-m",
        "irisk_context_rag.embedding.download",
        str(models_dir),
        models.dense,
        models.sparse,
    ]


def download_models(models_dir: Path, models: ModelSet) -> None:
    """Download both models, prove they load and work offline, then record them as ready."""
    models_dir.mkdir(parents=True, exist_ok=True)
    (models_dir / READY_FILE_NAME).unlink(missing_ok=True)  # Not ready while files change.
    try:
        completed = subprocess.run(
            _worker_command(models_dir, models),
            env=worker_environment(models_dir, os.environ),
            check=False,
        )
    except OSError:
        raise DownloadError("the download process couldn't start") from None
    if completed.returncode != 0:
        raise DownloadError("the download didn't finish. The messages above say why")

    try:
        check_models(models_dir, models, "downloaded")
    except ModelSetupError as exc:
        raise DownloadError(str(exc)) from None
    write_ready_file(models_dir, models)


def folder_size_bytes(folder: Path) -> int:
    # On macOS the Hugging Face cache links each file to a stored copy, so links aren't counted.
    return sum(
        path.stat().st_size
        for path in folder.rglob("*")
        if path.is_file() and not path.is_symlink()
    )


def main() -> int:
    models_dir, dense, sparse = sys.argv[1:4]
    from fastembed import SparseTextEmbedding, TextEmbedding

    try:
        # lazy_load downloads the files without loading the models: the parent loads them to check.
        TextEmbedding(dense, cache_dir=models_dir, lazy_load=True)
        SparseTextEmbedding(sparse, cache_dir=models_dir, lazy_load=True)
    except Exception as exc:  # Network, disk and server errors all end up here.
        print(f"Download failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
