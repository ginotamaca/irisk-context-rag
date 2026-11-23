"""What the index holds: collection names, vector names, payload fields and point IDs.

The write path uses this now, and the read path will from M8, so both agree on the layout.
"""

import re
import uuid
from hashlib import sha256

from irisk_context_rag.embedding.embedder import ModelSet

# Raise this when the vectors or their settings change. That needs a new collection, so it's part
# of the collection's name.
COLLECTION_VERSION = 1

# Raise this when the payload fields or the point IDs change. It's part of each document's pipeline
# fingerprint, so the next ingest re-indexes every document. F1 added URL without raising it: a
# chunk without the field has no link, which is right for every chunk indexed before F1, and a link
# that appears or changes later is updated in place, like a new path (D22), without embedding again.
PAYLOAD_VERSION = 1

COLLECTION_PREFIX = "irisk_chunks__"
DENSE_VECTOR = "dense"
SPARSE_VECTOR = "bm25"

# Never change this. Every document and chunk ID comes from it, so changing it would leave every
# indexed chunk behind as a duplicate.
_ID_NAMESPACE = uuid.UUID("193d7025-50d6-4daf-a2aa-645371ce1e5a")

# Payload fields that have an index, for filtering.
PROJECT_ID = "project_id"  # A tenant index, because every search filters on it.
DOCUMENT_ID = "document_id"
IDENTIFIERS = "identifiers"
SOURCE_TYPE = "source_type"
FILE_TYPE = "file_type"  # Without the dot: "md", "pdf".
TAGS = "tags"
PATH_PARTS = "path_parts"
MODIFIED_AT = "modified_at"
KEYWORD_FIELDS = (DOCUMENT_ID, IDENTIFIERS, SOURCE_TYPE, FILE_TYPE, TAGS, PATH_PARTS)
DATETIME_FIELDS = (MODIFIED_AT,)

# Payload fields that are only stored.
TEXT = "text"
PATH = "path"
URL = "url"  # The file's SharePoint link, for a file in a synced folder (F1).
CONTENT_SHA256 = "content_sha256"
SECTION_PATH = "section_path"
CHUNK_ORDINAL = "chunk_ordinal"
PAGE = "page"
END_PAGE = "end_page"
START_LINE = "start_line"
END_LINE = "end_line"
INGESTED_AT = "ingested_at"
EMBEDDING_MODEL = "embedding_model"

# Kept with the collection, so one made for other models is never written to by mistake.
METADATA_DENSE_MODEL = "dense_model"
METADATA_SPARSE_MODEL = "sparse_model"


def _slug(model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", model.rsplit("/", 1)[-1].lower()).strip("_")


def collection_name(models: ModelSet) -> str:
    """One collection per pair of models, so vectors from different models are never mixed."""
    dense, sparse = _slug(models.dense), _slug(models.sparse)
    return f"{COLLECTION_PREFIX}{dense}__{sparse}__v{COLLECTION_VERSION}"


def document_id(project_id: str, source_type: str, source_key: str) -> str:
    # Neither a project ID nor a source type can contain "|", so the joined text is unambiguous.
    return str(uuid.uuid5(_ID_NAMESPACE, f"{project_id}|{source_type}|{source_key}"))


def chunk_id(document: str, fingerprint: str, ordinal: int, embedded_text: str) -> str:
    """A chunk's point ID. It hashes the text that gets embedded, heading path included, so a
    chunk whose heading changes gets a new ID, just as its vector changes."""
    digest = sha256(embedded_text.encode("utf-8")).hexdigest()
    return str(uuid.uuid5(_ID_NAMESPACE, f"{document}|{fingerprint}|{ordinal}|{digest}"))


def path_parts(path: str) -> list[str]:
    """Every leading part of a path, so a filter can match a folder: a/b/c.md gives a, a/b and
    a/b/c.md."""
    parts = [part for part in path.split("/") if part]
    return ["/".join(parts[: index + 1]) for index in range(len(parts))]
