"""Helpers for indexing tests: a stand-in embedder, an in-memory Qdrant and index snapshots."""

import zlib
from collections.abc import Sequence
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from typing import Any

from irisk_context_rag.chunking.chunker import estimate_tokens
from irisk_context_rag.embedding.embedder import ModelTokenizer, SparseVector, Vectors
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import Manifest

FAKE_DIMENSIONS = 8


class FakeEmbedder:
    """Stands in for the real models, which only `pytest -m models` loads. The same text always
    gives the same vectors, and every embedded text is recorded."""

    dimensions = FAKE_DIMENSIONS

    def __init__(self) -> None:
        self.tokenizer = ModelTokenizer(count=estimate_tokens, max_text_tokens=510)
        self.embedded: list[str] = []

    def embed_documents(self, texts: Sequence[str]) -> list[Vectors]:
        self.embedded.extend(texts)
        return [fake_vectors(text) for text in texts]

    def embed_query(self, text: str) -> Vectors:
        return fake_vectors(text)


def fake_vectors(text: str) -> Vectors:
    digest = sha256(text.encode("utf-8")).digest()
    dense = tuple((byte + 1) / 256 for byte in digest[:FAKE_DIMENSIONS])
    terms = sorted({zlib.crc32(word.lower().encode("utf-8")) for word in text.split()})
    return Vectors(dense, SparseVector(tuple(terms), tuple(1.0 for _ in terms)))


def memory_client() -> Any:
    """An in-process Qdrant that keeps everything in memory. Payload indexes do nothing in it, so
    tests of those run against the real binary."""
    from qdrant_client import QdrantClient

    return QdrantClient(location=":memory:")


def points_of(client: Any, collection: str, *, keep_times: bool = True) -> dict[str, Any]:
    """Every point's payload and vectors, by ID. Without keep_times, ingested_at is left out."""
    if not client.collection_exists(collection):
        return {}
    found: dict[str, Any] = {}
    offset = None
    while True:
        points, offset = client.scroll(
            collection, limit=256, offset=offset, with_payload=True, with_vectors=True
        )
        for point in points:
            payload = dict(point.payload)
            if not keep_times:
                payload.pop(schema.INGESTED_AT, None)
            vectors = dict(point.vector)
            # Qdrant normalizes dense vectors for cosine, and the in-memory one can round the last
            # digit differently when the same vector is stored again.
            vectors[schema.DENSE_VECTOR] = [round(v, 5) for v in vectors[schema.DENSE_VECTOR]]
            found[str(point.id)] = (payload, vectors)
        if offset is None:
            return found


def records_of(manifest: Manifest, collection: str, project: str) -> list[dict[str, Any]]:
    """The manifest's records, without the times that differ between runs."""
    records = []
    for record in manifest.documents(collection, project):
        data = asdict(record)
        data.pop("indexed_at")
        records.append(data)
    return records


def write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def long_document(title: str, sections: int, words: int = 80) -> str:
    """A Markdown document with one chunk per section, so tests can change the chunk count."""
    body = []
    for number in range(1, sections + 1):
        text = " ".join(f"{title.lower()}{number}word{index}" for index in range(words))
        body.append(f"## {title} part {number}\n\n{text}.\n")
    return f"# {title}\n\n" + "\n".join(body)
