"""Hybrid search over one project, through the read-only Qdrant key (plan, section 6).

One Qdrant query fuses three candidate lists by Reciprocal Rank Fusion: dense vectors for meaning,
BM25 for keywords, and dense vectors among chunks holding an exact identifier from the query. The
project filter is built here and applied to every list and to the result, so no caller can leave
it out. Nothing here can write: the architecture test keeps the write path out of this package.
"""

import re
import unicodedata
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from irisk_context_rag.chunking.identifiers import extract_identifiers
from irisk_context_rag.config import check_tag
from irisk_context_rag.embedding.embedder import Vectors
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import open_manifest_read_only
from irisk_context_rag.retrieval.evidence import (
    DEFAULT_LIMITS,
    Evidence,
    EvidenceLimits,
    Hit,
    IndexInfo,
    build_evidence,
)
from irisk_context_rag.retrieval.overlap import WordRuns, near_identical, word_runs

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

# Identifier extraction takes time that grows with the square of some inputs: 2,000 characters
# of "a-a-a-..." take about 20 ms, and 20,000 take 2 seconds. A query of 2,000 characters is also
# about as much as the dense model reads.
MAX_QUERY_CHARS = 2_000
MAX_IDS = 20
MAX_ID_CHARS = 200  # As long as an identifier the extractor keeps.
MAX_PATH_PREFIX_CHARS = 1_000
FILE_TYPES = ("docx", "md", "pdf", "txt")
PREFETCH_LIMIT = 50  # Candidates from each list.
CANDIDATE_LIMIT = 100  # Fused candidates, before the per-document cap, merging and top_k.


class SearchInputError(ValueError):
    """A query or filter can't be used. The message names the option, and is safe to show."""


class QueryEmbedder(Protocol):
    def embed_query(self, text: str) -> Vectors: ...


@dataclass(frozen=True)
class SearchFilters:
    """Repeating a filter allows any of its values. Different filters must all match."""

    identifiers: tuple[str, ...] = ()  # Hard filter: only chunks holding one of these.
    file_types: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    path_prefixes: tuple[str, ...] = ()
    modified_after: str | None = None  # UTC, "YYYY-MM-DDTHH:MM:SSZ". Inclusive.

    def applied(self) -> dict[str, list[str] | str]:
        """The filters in use, as evidence reports them."""
        applied: dict[str, list[str] | str] = {}
        for name, values in (
            ("identifiers", self.identifiers),
            ("file_type", self.file_types),
            ("tags", self.tags),
            ("path_prefix", self.path_prefixes),
        ):
            if values:
                applied[name] = list(values)
        if self.modified_after:
            applied["modified_after"] = self.modified_after
        return applied


def _normalize_id(value: str) -> str:
    cleaned = value.strip().lower()
    if not cleaned or len(cleaned) > MAX_ID_CHARS:
        raise SearchInputError(f"--id must have 1 to {MAX_ID_CHARS} characters")
    if any(char.isspace() or not char.isprintable() for char in cleaned):
        raise SearchInputError("--id must be one identifier, without spaces")
    return cleaned


def _normalize_file_type(value: str) -> str:
    cleaned = value.strip().lower().removeprefix(".")
    if cleaned not in FILE_TYPES:
        raise SearchInputError(f"--file-type must be one of {', '.join(FILE_TYPES)}")
    return cleaned


def _normalize_tag(value: str) -> str:
    try:
        return check_tag(value)
    except ValueError as exc:
        raise SearchInputError(f"--tag: {exc}") from None


def normalize_path_prefix(value: str) -> str:
    """Match stored paths, which use "/" and are relative to their approved folder."""
    cleaned = unicodedata.normalize("NFC", value.strip().replace("\\", "/"))
    parts = [part for part in cleaned.split("/") if part and part != "."]
    if not parts or len(cleaned) > MAX_PATH_PREFIX_CHARS or ".." in parts:
        raise SearchInputError(
            "--path-prefix must be a folder or file path, such as docs/architecture, without '..'"
        )
    if any(not char.isprintable() for char in cleaned):
        raise SearchInputError("--path-prefix must not contain control characters")
    return "/".join(parts)


def _normalize_date(value: str) -> str:
    text = value.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            moment = datetime.combine(date.fromisoformat(text), datetime.min.time(), UTC)
        else:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise SearchInputError(
            "--modified-after must be a date such as 2026-01-31, or a full ISO time"
        ) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _unique(values: Sequence[str]) -> tuple[str, ...]:
    return tuple(sorted(set(values)))


def make_filters(
    *,
    identifiers: Sequence[str] = (),
    file_types: Sequence[str] = (),
    tags: Sequence[str] = (),
    path_prefixes: Sequence[str] = (),
    modified_after: str | None = None,
) -> SearchFilters:
    """Check and normalize filters as typed. Raises SearchInputError."""
    if len(identifiers) > MAX_IDS:
        raise SearchInputError(f"--id can be given at most {MAX_IDS} times")
    return SearchFilters(
        identifiers=_unique([_normalize_id(value) for value in identifiers]),
        file_types=_unique([_normalize_file_type(value) for value in file_types]),
        tags=_unique([_normalize_tag(value) for value in tags]),
        path_prefixes=_unique([normalize_path_prefix(value) for value in path_prefixes]),
        modified_after=_normalize_date(modified_after) if modified_after else None,
    )


def check_query(query: str) -> str:
    cleaned = query.strip()
    if not cleaned:
        raise SearchInputError("The query is empty")
    if len(cleaned) > MAX_QUERY_CHARS:
        raise SearchInputError(
            f"The query has {len(cleaned)} characters, and the limit is {MAX_QUERY_CHARS}. "
            "Search with the key words or names instead"
        )
    return cleaned


def check_top_k(top_k: int, limits: EvidenceLimits = DEFAULT_LIMITS) -> int:
    if not 1 <= top_k <= limits.max_results:
        raise SearchInputError(f"--top-k must be from 1 to {limits.max_results}")
    return top_k


def _match(key: str, values: Sequence[str]) -> Any:
    from qdrant_client import models

    if len(values) == 1:
        return models.FieldCondition(key=key, match=models.MatchValue(value=values[0]))
    return models.FieldCondition(key=key, match=models.MatchAny(any=list(values)))


def project_filter(project_id: str, filters: SearchFilters | None = None) -> Any:
    """The filter every search applies. The project condition is always first and always there."""
    from qdrant_client import models

    filters = filters or SearchFilters()
    conditions: list[Any] = [_match(schema.PROJECT_ID, [project_id])]
    for key, values in (
        (schema.IDENTIFIERS, filters.identifiers),
        (schema.FILE_TYPE, filters.file_types),
        (schema.TAGS, filters.tags),
        (schema.PATH_PARTS, filters.path_prefixes),
    ):
        if values:
            conditions.append(_match(key, values))
    if filters.modified_after:
        conditions.append(
            models.FieldCondition(
                key=schema.MODIFIED_AT, range=models.DatetimeRange(gte=filters.modified_after)
            )
        )
    return models.Filter(must=conditions)


def _with_identifiers(base: Any, identifiers: Sequence[str]) -> Any:
    from qdrant_client import models

    return models.Filter(must=[*base.must, _match(schema.IDENTIFIERS, identifiers)])


def document_paths(state_dir: Path, collection: str, project_id: str) -> list[str]:
    """A project's document paths, as search shows them, from the manifest opened read-only."""
    manifest = open_manifest_read_only(state_dir)
    if manifest is None:
        return []
    try:
        return [record.display_path for record in manifest.documents(collection, project_id)]
    finally:
        manifest.close()


def count_documents(state_dir: Path, collection: str, project_id: str) -> int:
    """Count a project's documents from the manifest. 0 if there's none."""
    return len(document_paths(state_dir, collection, project_id))


@dataclass(frozen=True)
class SearchTarget:
    """What a search reads: Qdrant through the read-only key, and one collection in it."""

    client: "QdrantClient"
    collection: str
    embedding_model: str
    documents: int  # From count_documents, which the caller runs.
    limits: EvidenceLimits = field(default=DEFAULT_LIMITS)

    def index_info(self, project_id: str, exists: bool) -> IndexInfo:
        chunks = 0
        if exists:
            chunks = self.client.count(
                self.collection, count_filter=project_filter(project_id), exact=True
            ).count
        return IndexInfo(
            embedding_model=self.embedding_model, documents=self.documents, chunks=chunks
        )


def search_target(
    client: "QdrantClient", state_dir: Path, collection: str, embedding_model: str, project_id: str
) -> SearchTarget:
    """The target `search`, `show` and the API read, so they report the same index. Raises
    ManifestError if the manifest can't be read."""
    documents = count_documents(state_dir, collection, project_id)
    return SearchTarget(client, collection, embedding_model, documents)


def _own_hits(points: Sequence[Any], project_id: str, *, scored: bool = True) -> list[Hit]:
    """Keep only the project's chunks. The filter already does this; this is a second guard."""
    return [
        Hit(str(point.id), point.payload or {}, point.score if scored else None)
        for point in points
        if (point.payload or {}).get(schema.PROJECT_ID) == project_id
    ]


def _in_rank_order(hits: Sequence[Hit]) -> list[Hit]:
    """Order by score, and equal scores by chunk ID. Qdrant returns equal fused scores in a
    different order on each query: M9 measured each of two tied chunks first about half the time
    over 300 identical queries. Without this, the same search could return a different chunk
    first, or swap two documents. Ties at the 100th candidate can still differ, which matters
    only when the per-document cap skips almost every candidate."""
    return sorted(hits, key=lambda hit: (-(hit.score or 0.0), hit.chunk_id))


def _document(hit: Hit) -> str:
    return str(hit.payload.get(schema.DOCUMENT_ID, ""))


def _capped(hits: Sequence[Hit], per_document: int) -> list[Hit]:
    """Keep the best few chunks of each document, in rank order. Before merging, so a document
    can't be shown more often than this, whichever group its chunks end up in."""
    kept: list[Hit] = []
    per: Counter[str] = Counter()
    for hit in hits:
        document = _document(hit)
        if per[document] < per_document:
            per[document] += 1
            kept.append(hit)
    return kept


def _merged(hits: Sequence[Hit], top_k: int) -> list[Hit]:
    """Merge near-identical results into one, in rank order, up to top_k (D28).

    M9 found older versions of a document, kept as separate files, taking places in the top results
    and once ranking above the newer version. A hit joins the group holding a text it nearly
    repeats, and a hit that nearly repeats two groups joins them. So a chain of versions, each a
    small edit of the last, ends up in one group in any rank order. Once there are top_k groups,
    later hits can still join one, because a newer version can rank lower, but they can't start
    one. That keeps each hit's comparisons to the members of top_k groups. The cost: when a later
    hit then joins two groups, the results come up short, which takes a chain of versions spread
    far down the ranking."""
    groups: list[list[int]] = []  # Positions in hits, in rank order.
    runs: list[WordRuns] = []
    for position, hit in enumerate(hits):
        own = word_runs(str(hit.payload.get(schema.TEXT, "")))
        runs.append(own)
        matching = [
            number
            for number, members in enumerate(groups)
            if any(near_identical(own, runs[member]) for member in members)
        ]
        if matching:
            first, *others = matching
            for number in reversed(others):
                groups[first].extend(groups.pop(number))
            groups[first].append(position)
            groups[first].sort()
        elif len(groups) < top_k:
            groups.append([position])
    return [_newest_of([hits[position] for position in group]) for group in groups]


def _newest_of(group: Sequence[Hit]) -> Hit:
    """The member from the most recently modified document, in the group's place with its best
    score. Equal dates keep the higher-ranked one. The other documents' best members are its
    copies. Another member of the shown document is only a repeat, so it's dropped.

    Dates are each file's modified time. A copy of an old version saved later would count as the
    newest, which the listed copies and their dates let an agent notice."""
    shown = max(group, key=lambda hit: str(hit.payload.get(schema.MODIFIED_AT) or ""))
    seen = {_document(shown)}
    copies = []
    for member in group:
        if _document(member) not in seen:
            seen.add(_document(member))
            copies.append(member)
    return replace(shown, score=group[0].score, copies=tuple(copies))


def search(
    target: SearchTarget,
    embedder: QueryEmbedder,
    project_id: str,
    query: str,
    filters: SearchFilters | None = None,
    top_k: int | None = None,
) -> Evidence:
    """Search one project. Raises SearchInputError for a query or top_k that can't be used."""
    from qdrant_client import models

    filters = filters or SearchFilters()
    query = check_query(query)
    top_k = check_top_k(top_k or target.limits.default_results, target.limits)
    query_identifiers = list(extract_identifiers(query))
    boost = sorted(set(query_identifiers) | set(filters.identifiers))
    exists = target.client.collection_exists(target.collection)
    hits: list[Hit] = []
    if exists:
        base = project_filter(project_id, filters)
        vectors = embedder.embed_query(query)
        dense = list(vectors.dense)
        prefetch = [
            models.Prefetch(
                query=dense, using=schema.DENSE_VECTOR, filter=base, limit=PREFETCH_LIMIT
            )
        ]
        if vectors.sparse.indices:  # A query of only common words has no BM25 terms.
            sparse = models.SparseVector(
                indices=list(vectors.sparse.indices), values=list(vectors.sparse.values)
            )
            prefetch.append(
                models.Prefetch(
                    query=sparse, using=schema.SPARSE_VECTOR, filter=base, limit=PREFETCH_LIMIT
                )
            )
        if boost:
            prefetch.append(
                models.Prefetch(
                    query=dense,
                    using=schema.DENSE_VECTOR,
                    filter=_with_identifiers(base, boost),
                    limit=PREFETCH_LIMIT,
                )
            )
        response = target.client.query_points(
            target.collection,
            prefetch=prefetch,
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            query_filter=base,
            limit=CANDIDATE_LIMIT,
            with_payload=True,
        )
        ranked = _in_rank_order(_own_hits(response.points, project_id))
        hits = _merged(_capped(ranked, target.limits.per_document), top_k)
    return build_evidence(
        project_id=project_id,
        query=query,
        query_identifiers=query_identifiers,
        filters=filters.applied(),
        index=target.index_info(project_id, exists),
        hits=hits,
        limits=target.limits,
    )


def check_chunk_id(value: str) -> str:
    try:
        return str(uuid.UUID(value.strip()))
    except ValueError:
        raise SearchInputError("That isn't a chunk ID: search results show them") from None


def show_chunk(target: SearchTarget, project_id: str, chunk_id: str) -> Evidence | None:
    """Return one indexed chunk of the project, or None. It never reads a file."""
    chunk_id = check_chunk_id(chunk_id)
    exists = target.client.collection_exists(target.collection)
    if not exists:
        return None
    points = target.client.retrieve(target.collection, ids=[chunk_id], with_payload=True)
    hits = _own_hits(points, project_id, scored=False)
    if not hits:
        return None  # Missing, or in another project: the answer is the same.
    whole = replace(target.limits, result_chars=target.limits.response_chars)
    return build_evidence(
        project_id=project_id,
        query=None,
        query_identifiers=[],
        filters={},
        index=target.index_info(project_id, exists),
        hits=hits,
        limits=whole,
    )
