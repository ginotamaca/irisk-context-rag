"""The write path to Qdrant, used only by ingest and `sources remove`, which Gino runs.

It holds the read-write key. The read path has its own module with the read-only key (D10).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from irisk_context_rag.embedding.embedder import ModelSet, Vectors
from irisk_context_rag.index import schema
from irisk_context_rag.index.connection import connect
from irisk_context_rag.service.keys import read_write_key
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import require_running

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

# Points sent in one request. A point carries 384 numbers and its chunk text, so 64 points make a
# request of roughly 300 KB.
UPSERT_BATCH_SIZE = 64


class IndexWriteError(Exception):
    """Qdrant refused a request or didn't answer. The message never holds document text."""


class IndexMismatchError(Exception):
    """An existing collection was made with other settings than this ingest would use."""


@dataclass(frozen=True)
class IndexPoint:
    point_id: str
    vectors: Vectors
    payload: Mapping[str, Any]


def open_writer(paths: ServicePaths) -> "QdrantClient":
    """Connect with the read-write key. Never starts Qdrant: raises ServiceNotRunningError."""
    record = require_running(paths)
    return connect(record.rest_port, read_write_key(paths.state))


def _document_filter(project_id: str, document_id: str, keep: Sequence[str] = ()) -> Any:
    from qdrant_client import models

    return models.Filter(
        must=[
            models.FieldCondition(key=schema.PROJECT_ID, match=models.MatchValue(value=project_id)),
            models.FieldCondition(
                key=schema.DOCUMENT_ID, match=models.MatchValue(value=document_id)
            ),
        ],
        must_not=[models.HasIdCondition(has_id=list(keep))] if keep else None,
    )


class IndexWriter:
    """Every change ingest makes to Qdrant. Each call waits until Qdrant has applied it."""

    def __init__(self, client: "QdrantClient") -> None:
        self._client = client

    def _call(self, action: str, request: Any) -> Any:
        from qdrant_client.http.exceptions import ApiException

        try:
            return request()
        except ApiException as exc:
            # Only the error's type and status: Qdrant's message could quote a payload value.
            status = getattr(exc, "status_code", None)
            detail = f"{type(exc).__name__}, status {status}" if status else type(exc).__name__
            raise IndexWriteError(f"Qdrant couldn't {action} ({detail})") from None

    def collections(self) -> list[str]:
        """Return this tool's collections, whichever models they were made for."""
        response = self._call("list its collections", self._client.get_collections)
        names = (collection.name for collection in response.collections)
        return sorted(name for name in names if name.startswith(schema.COLLECTION_PREFIX))

    def ensure_collection(self, name: str, models: ModelSet, dimensions: int) -> bool:
        """Create the collection if it's missing, and return whether it was created. Raises
        IndexMismatchError if one exists with other settings."""
        from qdrant_client import models as qm

        exists = self._call("check its collections", lambda: self._client.collection_exists(name))
        if not exists:
            self._call(
                "create a collection",
                lambda: self._client.create_collection(
                    name,
                    vectors_config={
                        schema.DENSE_VECTOR: qm.VectorParams(
                            size=dimensions, distance=qm.Distance.COSINE
                        )
                    },
                    # The BM25 model gives term counts. Qdrant weighs them by how rare each term is
                    # across the collection, which FastEmbed's BM25 model requires.
                    sparse_vectors_config={
                        schema.SPARSE_VECTOR: qm.SparseVectorParams(modifier=qm.Modifier.IDF)
                    },
                    metadata={
                        schema.METADATA_DENSE_MODEL: models.dense,
                        schema.METADATA_SPARSE_MODEL: models.sparse,
                    },
                ),
            )
        self._check_settings(name, models, dimensions)
        self._ensure_payload_indexes(name)
        return not exists

    def _check_settings(self, name: str, models: ModelSet, dimensions: int) -> None:
        from qdrant_client import models as qm

        config = self._call("read a collection", lambda: self._client.get_collection(name)).config
        vectors = config.params.vectors if isinstance(config.params.vectors, dict) else {}
        dense = vectors.get(schema.DENSE_VECTOR)
        sparse = (config.params.sparse_vectors or {}).get(schema.SPARSE_VECTOR)
        metadata = config.metadata or {}
        if (
            dense is None
            or dense.size != dimensions
            or dense.distance != qm.Distance.COSINE
            or sparse is None
            or sparse.modifier != qm.Modifier.IDF
            or metadata.get(schema.METADATA_DENSE_MODEL) != models.dense
            or metadata.get(schema.METADATA_SPARSE_MODEL) != models.sparse
        ):
            raise IndexMismatchError(
                f"The collection {name} in Qdrant was made with other models or settings than "
                f"{models.dense} and {models.sparse}, so nothing was added to it"
            )

    def _ensure_payload_indexes(self, name: str) -> None:
        """Create any missing payload index. Creating one again would also be harmless."""
        from qdrant_client import models as qm

        info = self._call("read a collection", lambda: self._client.get_collection(name))
        existing = set(info.payload_schema or {})
        tenant = qm.KeywordIndexParams(type=qm.KeywordIndexType.KEYWORD, is_tenant=True)
        wanted: dict[str, Any] = {
            schema.PROJECT_ID: tenant,
            **{field: qm.PayloadSchemaType.KEYWORD for field in schema.KEYWORD_FIELDS},
            **{field: qm.PayloadSchemaType.DATETIME for field in schema.DATETIME_FIELDS},
        }
        for field, field_schema in wanted.items():
            if field in existing:
                continue
            self._call(
                "create a payload index",
                lambda field=field, field_schema=field_schema: self._client.create_payload_index(
                    name, field, field_schema=field_schema, wait=True
                ),
            )

    def upsert(self, collection: str, points: Sequence[IndexPoint]) -> None:
        from qdrant_client import models as qm

        for start in range(0, len(points), UPSERT_BATCH_SIZE):
            batch = [
                qm.PointStruct(
                    id=point.point_id,
                    vector={
                        schema.DENSE_VECTOR: list(point.vectors.dense),
                        schema.SPARSE_VECTOR: qm.SparseVector(
                            indices=list(point.vectors.sparse.indices),
                            values=list(point.vectors.sparse.values),
                        ),
                    },
                    payload=dict(point.payload),
                )
                for point in points[start : start + UPSERT_BATCH_SIZE]
            ]
            self._call(
                "store chunks",
                lambda batch=batch: self._client.upsert(collection, batch, wait=True),
            )

    def delete_stale(
        self, collection: str, project_id: str, document_id: str, keep: Sequence[str]
    ) -> None:
        """Delete a document's points except those in keep, which must not be empty."""
        from qdrant_client import models as qm

        if not keep:
            raise ValueError("keep is empty: use delete_document to remove a whole document")
        selector = qm.FilterSelector(filter=_document_filter(project_id, document_id, keep))
        self._call(
            "delete old chunks",
            lambda: self._client.delete(collection, points_selector=selector, wait=True),
        )

    def delete_document(self, collection: str, project_id: str, document_id: str) -> None:
        from qdrant_client import models as qm

        selector = qm.FilterSelector(filter=_document_filter(project_id, document_id))
        self._call(
            "delete a document",
            lambda: self._client.delete(collection, points_selector=selector, wait=True),
        )

    def set_fields(
        self, collection: str, project_id: str, document_id: str, fields: Mapping[str, Any]
    ) -> None:
        """Overwrite payload fields on every chunk of a document, leaving the others as they are."""
        from qdrant_client import models as qm

        selector = qm.FilterSelector(filter=_document_filter(project_id, document_id))
        self._call(
            "update chunk details",
            lambda: self._client.set_payload(
                collection, payload=dict(fields), points=selector, wait=True
            ),
        )

    def count(self, collection: str, project_id: str, document_id: str) -> int:
        """Count one document's points."""
        response = self._call(
            "count chunks",
            lambda: self._client.count(
                collection, count_filter=_document_filter(project_id, document_id), exact=True
            ),
        )
        return response.count

    def close(self) -> None:
        self._client.close()
