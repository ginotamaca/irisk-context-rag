"""Embed text locally with FastEmbed: a dense model for meaning, and BM25 for keywords.

Models load only from the models folder, never from the network. `irisk-rag setup models` downloads
them once and then writes a ready file, so a missing model is reported with that command instead of
being downloaded silently. FastEmbed is imported inside functions because importing it takes a
second or more, and most commands never need it.
"""

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

READY_FILE_NAME = "ready.json"
SETUP_COMMAND = "irisk-rag setup models"

# Texts embedded together. Measured in M5 on 458-token texts: batches of 8 ran as fast as 64, and
# peaked at 450 MB of memory where 64 took 2 GB. FastEmbed's default is 256.
DOCUMENT_BATCH_SIZE = 8


class TextTooLongError(ValueError):
    """A text has more tokens than the dense model reads. The message never holds the text."""


class ModelsNotReadyError(Exception):
    """The models aren't set up, or their files can't be loaded."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"{reason}. Run: {SETUP_COMMAND}")


@dataclass(frozen=True)
class ModelSet:
    dense: str
    sparse: str


@dataclass(frozen=True)
class SparseVector:
    indices: tuple[int, ...]
    values: tuple[float, ...]


@dataclass(frozen=True)
class Vectors:
    dense: tuple[float, ...]
    sparse: SparseVector


@dataclass(frozen=True)
class ModelTokenizer:
    """Counts tokens exactly as the dense model splits text, but never cuts the text short."""

    count: Callable[[str], int]
    max_text_tokens: int  # The model's input limit, less the tokens it adds around every text.


def read_ready_file(models_dir: Path) -> ModelSet | None:
    """Return the models setup downloaded and checked, or None if there's no usable record."""
    try:
        data = json.loads((models_dir / READY_FILE_NAME).read_text(encoding="utf-8"))
        return ModelSet(dense=str(data["dense_model"]), sparse=str(data["sparse_model"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_ready_file(models_dir: Path, models: ModelSet) -> None:
    data = {"dense_model": models.dense, "sparse_model": models.sparse}
    temporary = models_dir / f"{READY_FILE_NAME}.tmp"
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(models_dir / READY_FILE_NAME)  # One step, so a crash can't leave half a file.


def check_ready(models_dir: Path, models: ModelSet) -> None:
    ready = read_ready_file(models_dir)
    if ready is None:
        raise ModelsNotReadyError("The embedding models aren't set up yet")
    if ready != models:
        raise ModelsNotReadyError(
            f"The models set up ({ready.dense}, {ready.sparse}) aren't the ones in the config "
            f"({models.dense}, {models.sparse})"
        )


def _unloadable(models_dir: Path) -> ModelsNotReadyError:
    return ModelsNotReadyError(f"The model files in {models_dir} are missing or damaged")


def _open_dense(models_dir: Path, name: str, lazy: bool) -> Any:
    from fastembed import TextEmbedding

    try:
        dense = TextEmbedding(
            name, cache_dir=str(models_dir), local_files_only=True, lazy_load=lazy
        )
        dense.token_count("")  # Loads the tokenizer files now, so a missing one is reported here.
    except Exception:  # FastEmbed and ONNX Runtime raise several unrelated types for bad files.
        raise _unloadable(models_dir) from None
    return dense


def _tokenizer_for(dense: Any) -> ModelTokenizer:
    from tokenizers import Tokenizer

    source = dense.model.tokenizer
    limit = source.truncation["max_length"]
    # FastEmbed's own tokenizer stops at the model's limit, which would hide a chunk that's too
    # long, so count with a copy that doesn't.
    tokenizer = Tokenizer.from_str(source.to_str())
    tokenizer.no_truncation()
    tokenizer.no_padding()
    added = len(tokenizer.encode("", add_special_tokens=True).ids)

    def count(text: str) -> int:
        return len(tokenizer.encode(text, add_special_tokens=False).ids)

    return ModelTokenizer(count=count, max_text_tokens=limit - added)


def load_tokenizer(models_dir: Path, models: ModelSet) -> ModelTokenizer:
    """Load only the dense model's tokenizer, which is much quicker than loading the model."""
    check_ready(models_dir, models)
    return _tokenizer_for(_open_dense(models_dir, models.dense, lazy=True))


def _vectors(dense: Any, sparse: Any) -> Vectors:
    return Vectors(
        dense=tuple(dense.tolist()),
        sparse=SparseVector(tuple(sparse.indices.tolist()), tuple(sparse.values.tolist())),
    )


class Embedder:
    """Both models, loaded once. Use load_embedder(), which first checks that setup finished."""

    def __init__(self, models_dir: Path, models: ModelSet) -> None:
        from fastembed import SparseTextEmbedding

        self._dense = _open_dense(models_dir, models.dense, lazy=False)
        try:
            self._sparse = SparseTextEmbedding(
                models.sparse, cache_dir=str(models_dir), local_files_only=True
            )
        except Exception:
            raise _unloadable(models_dir) from None
        self.tokenizer = _tokenizer_for(self._dense)
        self.dimensions: int = self._dense.embedding_size

    def embed_documents(self, texts: Sequence[str]) -> list[Vectors]:
        """Embed chunk texts, refusing any text the dense model would silently cut short."""
        limit = self.tokenizer.max_text_tokens
        for position, text in enumerate(texts):
            tokens = self.tokenizer.count(text)
            if tokens > limit:
                # The message leaves out the text, because it's document content.
                raise TextTooLongError(
                    f"text {position + 1} has {tokens} tokens, and the dense model reads {limit}"
                )
        texts = list(texts)
        dense = self._dense.embed(texts, batch_size=DOCUMENT_BATCH_SIZE)
        sparse = self._sparse.embed(texts, batch_size=DOCUMENT_BATCH_SIZE)
        return [_vectors(d, s) for d, s in zip(dense, sparse, strict=True)]

    def embed_query(self, text: str) -> Vectors:
        """Embed a search query. BM25 weighs a query's words differently from a document's."""
        dense = next(iter(self._dense.query_embed(text)))
        sparse = next(iter(self._sparse.query_embed(text)))
        return _vectors(dense, sparse)


def load_embedder(models_dir: Path, models: ModelSet) -> Embedder:
    check_ready(models_dir, models)
    return Embedder(models_dir, models)
