"""Run approved documents through the pipeline: fetch, parse, chunk, embed and index.

Each document goes through these steps in this order, so a run that stops at any point is finished
by the next one (plan, section 5):

1. Fetch it and compute its SHA-256.
2. Skip it if the manifest has the same hash and pipeline fingerprint, marked complete.
3. Parse, chunk and embed it. A failure here leaves the version indexed earlier searchable.
4. Mark it pending in the manifest, then store its new chunks.
5. Delete its chunks that aren't in the new set.
6. Mark it complete.
"""

import json
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from hashlib import sha256
from typing import Any, Protocol

from irisk_context_rag.chunking.chunker import (
    CHUNKER_VERSION,
    DEFAULT_SETTINGS,
    ChunkingSettings,
    TokenCounter,
    chunk_document,
    estimate_tokens,
)
from irisk_context_rag.chunking.identifiers import IDENTIFIERS_VERSION
from irisk_context_rag.connectors.base import (
    ConnectorNotEnabledError,
    SourceConnector,
    SourceRefusedError,
    UnsupportedSourceError,
)
from irisk_context_rag.connectors.registry import connector_for
from irisk_context_rag.embedding.embedder import ModelSet, ModelTokenizer, TextTooLongError, Vectors
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import (
    PENDING,
    DocumentRecord,
    Manifest,
    RunCounts,
    utc_now,
)
from irisk_context_rag.index.writer import IndexPoint, IndexWriter
from irisk_context_rag.models import Chunk, ProjectScope, SourceItem
from irisk_context_rag.parsing.base import ParseError
from irisk_context_rag.parsing.registry import PARSER_VERSIONS
from irisk_context_rag.parsing.runner import parse_document


@dataclass(frozen=True)
class PreparedDocument:
    chunks: tuple[Chunk, ...]
    warnings: tuple[str, ...]


def prepare_chunks(
    item: SourceItem,
    connector: SourceConnector,
    scope: ProjectScope,
    parse_timeout_seconds: int,
    count_tokens: TokenCounter = estimate_tokens,
) -> PreparedDocument:
    """Fetch, parse and chunk one document. Raises SourceRefusedError or ParseError if it can't.

    count_tokens should be the embedding model's tokenizer. The estimate is only for previews made
    before the models are set up.
    """
    document = connector.fetch(item, scope)
    parsed = parse_document(document, parse_timeout_seconds)
    return PreparedDocument(chunk_document(parsed, count_tokens=count_tokens), parsed.warnings)


class DocumentEmbedder(Protocol):
    tokenizer: ModelTokenizer

    def embed_documents(self, texts: Sequence[str]) -> list[Vectors]: ...


def pipeline_fingerprint(
    file_type: str, models: ModelSet, settings: ChunkingSettings = DEFAULT_SETTINGS
) -> str:
    """Identify everything that shapes a document's chunks and vectors. When any of it changes, the
    next ingest re-indexes the document even though its content hasn't changed."""
    parts = {
        "payload": schema.PAYLOAD_VERSION,
        "parser": PARSER_VERSIONS[file_type],
        "chunker": CHUNKER_VERSION,
        "identifiers": IDENTIFIERS_VERSION,
        "chunking": asdict(settings),
        "dense_model": models.dense,
        "sparse_model": models.sparse,
    }
    return sha256(json.dumps(parts, sort_keys=True).encode("utf-8")).hexdigest()


class Outcome(StrEnum):
    INDEXED = "indexed"
    UNCHANGED = "unchanged"
    DETAILS_UPDATED = "details updated"  # Same content; only its path, date, tags or link changed.
    FAILED = "failed"
    MISSING = "missing"  # An indexed source that can't be found or approved, and stays indexed.
    REMOVED = "removed"  # Only from sync: a file gone from its synced folder.


@dataclass(frozen=True)
class DocumentResult:
    outcome: Outcome
    display_path: str
    document_id: str
    chunks: int = 0
    reason: str | None = None  # Why it failed or is missing. Never holds document text.
    warnings: tuple[str, ...] = ()
    previous_status: str | None = None  # The manifest status before this run, if it was indexed.


@dataclass(frozen=True)
class IndexTarget:
    """Where documents go, and what turns them into vectors."""

    writer: IndexWriter
    manifest: Manifest
    collection: str
    models: ModelSet
    embedder: DocumentEmbedder
    parse_timeout_seconds: int


def combined_tags(project_tags: Iterable[str], extra_tags: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(project_tags) | set(extra_tags)))


def _utc_text(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _document_fields(item: SourceItem, tags: Sequence[str]) -> dict[str, Any]:
    """The payload fields every chunk of a document shares, apart from its IDs."""
    return {
        schema.SOURCE_TYPE: item.source_type,
        schema.FILE_TYPE: item.file_type.removeprefix("."),
        schema.PATH: item.display_path,
        schema.PATH_PARTS: schema.path_parts(item.display_path),
        schema.MODIFIED_AT: _utc_text(item.modified_at),
        schema.TAGS: list(tags),
        schema.URL: item.web_url,
    }


def _chunk_payload(
    chunk: Chunk,
    document_fields: dict[str, Any],
    project_id: str,
    document_id: str,
    content_sha256: str,
    ingested_at: str,
    models: ModelSet,
) -> dict[str, Any]:
    return {
        schema.PROJECT_ID: project_id,
        schema.DOCUMENT_ID: document_id,
        **document_fields,
        schema.IDENTIFIERS: list(chunk.identifiers),
        schema.TEXT: chunk.text,
        schema.CONTENT_SHA256: content_sha256,
        schema.SECTION_PATH: list(chunk.section_path),
        schema.CHUNK_ORDINAL: chunk.ordinal,
        schema.PAGE: chunk.page,
        schema.END_PAGE: chunk.end_page,
        schema.START_LINE: chunk.start_line,
        schema.END_LINE: chunk.end_line,
        schema.INGESTED_AT: ingested_at,
        schema.EMBEDDING_MODEL: models.dense,
    }


def ingest_document(
    item: SourceItem,
    connector: SourceConnector,
    scope: ProjectScope,
    target: IndexTarget,
    project_tags: Sequence[str],
    extra_tags: Sequence[str] | None,
) -> DocumentResult:
    """Bring one document's chunks up to date. With extra_tags None, it keeps the tags given with
    --tag before. Raises IndexWriteError or ManifestError if the index can't be updated."""
    project_id = scope.project_id
    document_id = schema.document_id(project_id, item.source_type, item.source_key)
    previous = target.manifest.get(target.collection, document_id)
    previous_status = previous.status if previous else None
    if extra_tags is not None:
        kept_tags = tuple(sorted(set(extra_tags)))
    else:
        kept_tags = previous.extra_tags if previous else ()
    tags = combined_tags(project_tags, kept_tags)

    def failed(reason: str) -> DocumentResult:
        return DocumentResult(
            Outcome.FAILED,
            item.display_path,
            document_id,
            reason=reason,
            previous_status=previous_status,
        )

    # 1. Fetch. The connector checks approval again, because the file may have changed.
    try:
        fetched = connector.fetch(item, scope)
    except SourceRefusedError as exc:
        return failed(str(exc))
    current = fetched.item
    fingerprint = pipeline_fingerprint(current.file_type, target.models)
    fields = _document_fields(current, tags)

    # 2. Skip it if this version is already indexed, updating only details that changed.
    if (
        previous is not None
        and previous.complete
        and previous.content_sha256 == fetched.sha256
        and previous.fingerprint == fingerprint
    ):
        details = (
            current.locator,
            current.display_path,
            fields[schema.MODIFIED_AT],
            tags,
            current.web_url,
        )
        recorded = (
            previous.locator,
            previous.display_path,
            previous.modified_at,
            previous.tags,
            previous.web_url,
        )
        if details == recorded and kept_tags == previous.extra_tags:
            return DocumentResult(
                Outcome.UNCHANGED,
                current.display_path,
                document_id,
                previous.chunk_count,
                previous_status=previous_status,
            )
        target.writer.set_fields(target.collection, project_id, document_id, fields)
        target.manifest.update_details(
            target.collection,
            document_id,
            locator=current.locator,
            display_path=current.display_path,
            modified_at=fields[schema.MODIFIED_AT],
            extra_tags=kept_tags,
            tags=tags,
            web_url=current.web_url,
        )
        return DocumentResult(
            Outcome.DETAILS_UPDATED,
            current.display_path,
            document_id,
            previous.chunk_count,
            previous_status=previous_status,
        )

    # 3. Parse, chunk and embed. Nothing has been written yet.
    try:
        parsed = parse_document(fetched, target.parse_timeout_seconds)
        chunks = chunk_document(parsed, count_tokens=target.embedder.tokenizer.count)
        if not chunks:
            raise ParseError("no text found")
        vectors = target.embedder.embed_documents([chunk.embed_text for chunk in chunks])
    except (ParseError, TextTooLongError) as exc:
        return failed(str(exc))

    ingested_at = utc_now()
    points = [
        IndexPoint(
            schema.chunk_id(document_id, fingerprint, chunk.ordinal, chunk.embed_text),
            chunk_vectors,
            _chunk_payload(
                chunk, fields, project_id, document_id, fetched.sha256, ingested_at, target.models
            ),
        )
        for chunk, chunk_vectors in zip(chunks, vectors, strict=True)
    ]

    # 4. Mark it pending, so a run that stops before step 6 leaves it to be indexed again.
    target.manifest.mark_pending(
        DocumentRecord(
            collection=target.collection,
            document_id=document_id,
            project_id=project_id,
            source_type=current.source_type,
            source_key=current.source_key,
            locator=current.locator,
            display_path=current.display_path,
            file_type=current.file_type,
            size_bytes=current.size_bytes,
            modified_at=fields[schema.MODIFIED_AT],
            content_sha256=fetched.sha256,
            fingerprint=fingerprint,
            extra_tags=kept_tags,
            tags=tags,
            status=PENDING,
            chunk_count=len(points),
            indexed_at=None,
            web_url=current.web_url,
        )
    )
    target.writer.upsert(target.collection, points)
    # 5. Delete the chunks of earlier versions, or of a run that stopped part way.
    keep = [point.point_id for point in points]
    target.writer.delete_stale(target.collection, project_id, document_id, keep)
    # 6. Done.
    target.manifest.mark_complete(target.collection, document_id, ingested_at)
    return DocumentResult(
        Outcome.INDEXED,
        current.display_path,
        document_id,
        len(points),
        warnings=parsed.warnings,
        previous_status=previous_status,
    )


def refresh_document(
    record: DocumentRecord, scope: ProjectScope, target: IndexTarget, project_tags: Sequence[str]
) -> DocumentResult:
    """Check an indexed source again, and index it again if it changed. A source that has gone, or
    is no longer approved, is reported as missing and stays indexed."""

    def missing(reason: str) -> DocumentResult:
        return DocumentResult(
            Outcome.MISSING,
            record.display_path,
            record.document_id,
            record.chunk_count,
            reason=reason,
            previous_status=record.status,
        )

    try:
        connector = connector_for(record.locator)
        resolution = connector.resolve(record.locator, scope)
    except (UnsupportedSourceError, ConnectorNotEnabledError) as exc:
        return missing(str(exc))
    matches = [item for item in resolution.accepted if item.source_key == record.source_key]
    if not matches:
        reason = resolution.refused[0].reason if resolution.refused else "not a file any more"
        return missing(reason)
    return ingest_document(matches[0], connector, scope, target, project_tags, extra_tags=None)


def _tally(results: Counter[Outcome]) -> RunCounts:
    return RunCounts(
        indexed=results[Outcome.INDEXED],
        unchanged=results[Outcome.UNCHANGED],
        details_updated=results[Outcome.DETAILS_UPDATED],
        failed=results[Outcome.FAILED],
        missing=results[Outcome.MISSING],
        removed=results[Outcome.REMOVED],
    )


def recorded_run(
    manifest: Manifest,
    project_id: str,
    command: str,
    steps: Iterable[Callable[[], DocumentResult]],
    report: Callable[[DocumentResult], None],
) -> RunCounts:
    """Run each document's step, and record the run in the manifest's history."""
    run_id = manifest.start_run(project_id, command)
    results: Counter[Outcome] = Counter()
    try:
        for step in steps:
            result = step()
            results[result.outcome] += 1
            report(result)
    except BaseException:
        with suppress(Exception):  # Don't hide why the run stopped.
            manifest.finish_run(run_id, "stopped", _tally(results))
        raise
    counts = _tally(results)
    manifest.finish_run(run_id, "completed", counts)
    return counts


def run_ingest(
    items: Sequence[SourceItem],
    connector: SourceConnector,
    scope: ProjectScope,
    target: IndexTarget,
    project_tags: Sequence[str],
    extra_tags: Sequence[str] | None,
    report: Callable[[DocumentResult], None],
) -> RunCounts:
    steps = (
        lambda item=item: ingest_document(item, connector, scope, target, project_tags, extra_tags)
        for item in items
    )
    return recorded_run(target.manifest, scope.project_id, "ingest", steps, report)


def run_refresh(
    scope: ProjectScope,
    target: IndexTarget,
    project_tags: Sequence[str],
    report: Callable[[DocumentResult], None],
) -> RunCounts:
    records = target.manifest.documents(target.collection, scope.project_id)
    steps = (
        lambda record=record: refresh_document(record, scope, target, project_tags)
        for record in records
    )
    return recorded_run(target.manifest, scope.project_id, "refresh", steps, report)


def purge_document(
    project_id: str, document_id: str, writer: IndexWriter, manifest: Manifest
) -> list[str]:
    """Delete a document's chunks from every collection, then forget it. Return the collections.

    The chunks go first: if this stops part way, the manifest still lists the document, so running
    the removal again finishes it.
    """
    collections = writer.collections()
    for collection in collections:
        writer.delete_document(collection, project_id, document_id)
    manifest.remove(project_id, document_id)
    return collections


def remove_document(
    project_id: str, document_id: str, writer: IndexWriter, manifest: Manifest
) -> list[str]:
    """Remove one document, as `sources remove` does, recording it as a run of its own."""
    run_id = manifest.start_run(project_id, "remove")
    collections = purge_document(project_id, document_id, writer, manifest)
    manifest.finish_run(run_id, "completed", RunCounts(removed=1))
    return collections
