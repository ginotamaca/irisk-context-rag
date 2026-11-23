"""The indexing pipeline, run against an in-memory Qdrant with a stand-in embedder.

`tests/test_indexing_qdrant.py` repeats the main cases against the real Qdrant binary.
"""

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from irisk_context_rag.connectors.local import LocalConnector
from irisk_context_rag.embedding.embedder import ModelSet
from irisk_context_rag.index import schema
from irisk_context_rag.index import writer as writer_module
from irisk_context_rag.index.manifest import (
    COMPLETE,
    PENDING,
    Manifest,
    RunCounts,
    open_manifest,
)
from irisk_context_rag.index.writer import IndexMismatchError, IndexWriteError, IndexWriter
from irisk_context_rag.ingest import pipeline
from irisk_context_rag.ingest.pipeline import (
    DocumentResult,
    IndexTarget,
    Outcome,
    pipeline_fingerprint,
    remove_document,
    run_ingest,
    run_refresh,
)
from irisk_context_rag.models import ParsedDocument
from irisk_context_rag.parsing import registry
from irisk_context_rag.parsing.registry import parser_for
from tests.conftest import DEFAULT_MODELS, make_scope
from tests.index_helpers import (
    FAKE_DIMENSIONS,
    FakeEmbedder,
    fake_vectors,
    long_document,
    memory_client,
    points_of,
    records_of,
    write,
)

COLLECTION = schema.collection_name(DEFAULT_MODELS)


class SimulatedCrash(BaseException):
    """Stands in for the process dying: nothing in the pipeline catches it."""


def parse_in_process(document: Any, timeout_seconds: int) -> ParsedDocument:
    """The parse worker costs a process per document; its own tests cover it."""
    output = parser_for(document.item.file_type).parse(document.content)
    return ParsedDocument(document.item, output.blocks, output.warnings)


@pytest.fixture(autouse=True)
def fast_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "parse_document", parse_in_process)


@dataclass
class Harness:
    root: Path
    state: Path
    client: Any = field(default_factory=memory_client)
    embedder: FakeEmbedder = field(default_factory=FakeEmbedder)
    project_tags: tuple[str, ...] = ()
    results: list[DocumentResult] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.writer = IndexWriter(self.client)
        self.writer.ensure_collection(COLLECTION, DEFAULT_MODELS, FAKE_DIMENSIONS)
        self.manifest = open_manifest(self.state)
        self.scope = make_scope(self.root)

    @property
    def target(self) -> IndexTarget:
        return IndexTarget(
            self.writer, self.manifest, COLLECTION, DEFAULT_MODELS, self.embedder, 60
        )

    def ingest(self, ref: Path | None = None, tags: list[str] | None = None) -> RunCounts:
        connector = LocalConnector()
        resolution = connector.resolve(str(ref or self.root), self.scope)
        self.results = []
        return run_ingest(
            resolution.accepted,
            connector,
            self.scope,
            self.target,
            self.project_tags,
            tags,
            self.results.append,
        )

    def refresh(self) -> RunCounts:
        self.results = []
        return run_refresh(self.scope, self.target, self.project_tags, self.results.append)

    def result(self, name: str) -> DocumentResult:
        return next(result for result in self.results if result.display_path == name)

    def points(self, *, keep_times: bool = True) -> dict[str, Any]:
        return points_of(self.client, COLLECTION, keep_times=keep_times)

    def records(self) -> list[dict[str, Any]]:
        return records_of(self.manifest, COLLECTION, self.scope.project_id)

    def document_points(self, name: str) -> dict[str, Any]:
        return {
            point_id: point
            for point_id, point in self.points().items()
            if point[0][schema.PATH] == name
        }


@pytest.fixture
def harness(tmp_path: Path, approved_root: Path) -> Iterator[Harness]:
    built = Harness(approved_root, tmp_path / "state")
    yield built
    built.manifest.close()


def clean_index(tmp_path: Path, root: Path) -> Harness:
    """Index the folder as it is now into a fresh index, to compare against."""
    fresh = Harness(root, tmp_path / "clean-state")
    fresh.ingest()
    return fresh


class TestFirstIngest:
    def test_indexes_every_accepted_document(self, harness: Harness) -> None:
        write(
            harness.root / "guide.md", "# Guide\n\n## Retries\n\nRetryJob calls scheduleRetry().\n"
        )
        write(harness.root / "sub" / "notes.txt", "Plain notes about MAX_RETRY_COUNT.\n")

        counts = harness.ingest()

        assert counts == RunCounts(indexed=2)
        assert [result.outcome for result in harness.results] == [Outcome.INDEXED] * 2
        points = harness.points()
        assert len(points) == 2
        payloads = {payload[schema.PATH]: payload for payload, _vectors in points.values()}
        guide = payloads["guide.md"]
        assert guide[schema.PROJECT_ID] == "demo"
        assert guide[schema.FILE_TYPE] == "md"
        assert guide[schema.SOURCE_TYPE] == "local"
        assert guide[schema.PATH_PARTS] == ["guide.md"]
        assert guide[schema.SECTION_PATH] == ["Guide", "Retries"]
        assert guide[schema.TEXT] == "RetryJob calls scheduleRetry()."
        assert (guide[schema.START_LINE], guide[schema.END_LINE]) == (5, 5)
        assert guide[schema.PAGE] is None
        assert guide[schema.IDENTIFIERS] == ["retryjob", "scheduleretry"]
        assert guide[schema.EMBEDDING_MODEL] == DEFAULT_MODELS.dense
        assert guide[schema.TAGS] == []
        assert guide[schema.MODIFIED_AT].endswith("Z")
        assert guide[schema.INGESTED_AT].endswith("Z")
        assert payloads["sub/notes.txt"][schema.PATH_PARTS] == ["sub", "sub/notes.txt"]
        assert payloads["sub/notes.txt"][schema.FILE_TYPE] == "txt"

        records = harness.manifest.documents(COLLECTION, "demo")
        assert [record.status for record in records] == [COMPLETE, COMPLETE]
        assert {record.chunk_count for record in records} == {1}
        assert all(record.indexed_at for record in records)

    def test_point_ids_are_the_same_in_every_index(self, harness: Harness, tmp_path: Path) -> None:
        write(harness.root / "guide.md", long_document("Guide", 3))
        harness.ingest()
        assert set(harness.points()) == set(clean_index(tmp_path, harness.root).points())

    def test_stores_the_vectors_the_embedder_gave(self, harness: Harness) -> None:
        write(harness.root / "guide.md", "# Guide\n\nSome text.\n")
        harness.ingest()
        ((_payload, vectors),) = harness.points().values()
        expected = fake_vectors("Guide\n\nSome text.")
        assert list(vectors[schema.SPARSE_VECTOR].indices) == list(expected.sparse.indices)
        assert len(vectors[schema.DENSE_VECTOR]) == FAKE_DIMENSIONS
        assert harness.embedder.embedded == ["Guide\n\nSome text."]


def record_calls(
    monkeypatch: pytest.MonkeyPatch, owner: object, name: str, calls: list[str]
) -> None:
    real = getattr(owner, name)

    def recorded(*args: object, **kwargs: object) -> object:
        calls.append(name)
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, recorded)


class TestSecondIngest:
    def test_skips_everything_and_writes_nothing(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(harness.root / "guide.md", long_document("Guide", 3))
        write(harness.root / "notes.txt", "Plain notes.\n")
        harness.ingest()
        points, records = harness.points(), harness.manifest.documents(COLLECTION, "demo")
        embedded = list(harness.embedder.embedded)

        calls: list[str] = []
        for name in ("upsert", "delete", "set_payload", "create_collection"):
            record_calls(monkeypatch, harness.client, name, calls)
        record_calls(monkeypatch, pipeline, "parse_document", calls)

        counts = harness.ingest()

        assert counts == RunCounts(unchanged=2)
        assert calls == []
        assert harness.embedder.embedded == embedded
        assert harness.points() == points
        assert harness.manifest.documents(COLLECTION, "demo") == records


class TestEditing:
    def test_editing_one_file_updates_only_that_document(
        self, harness: Harness, tmp_path: Path
    ) -> None:
        guide = write(harness.root / "guide.md", long_document("Guide", 3))
        write(harness.root / "other.md", long_document("Other", 2))
        harness.ingest()
        old_guide = harness.document_points("guide.md")
        other = harness.document_points("other.md")
        assert (len(old_guide), len(other)) == (3, 2)

        guide.write_text(long_document("Guide", 1), encoding="utf-8")
        counts = harness.ingest()

        assert counts == RunCounts(indexed=1, unchanged=1)
        assert harness.result("guide.md").outcome == Outcome.INDEXED
        assert harness.document_points("other.md") == other  # Untouched, times included.
        new_guide = harness.document_points("guide.md")
        assert len(new_guide) == 1
        assert harness.points(keep_times=False) == clean_index(tmp_path, harness.root).points(
            keep_times=False
        )
        record = harness.manifest.get(COLLECTION, harness.result("guide.md").document_id)
        assert record is not None and record.chunk_count == 1 and record.complete

    def test_a_longer_version_adds_chunks_and_keeps_none_of_the_old(
        self, harness: Harness, tmp_path: Path
    ) -> None:
        guide = write(harness.root / "guide.md", long_document("Guide", 2))
        harness.ingest()
        old_ids = set(harness.points())
        guide.write_text(long_document("Guide", 2) + "\nOne more line.\n", encoding="utf-8")
        harness.ingest()
        assert harness.points(keep_times=False) == clean_index(tmp_path, harness.root).points(
            keep_times=False
        )
        assert old_ids - set(harness.points())  # The changed chunk got a new ID.

    def test_a_file_that_can_t_be_parsed_now_keeps_the_old_version(self, harness: Harness) -> None:
        notes = write(harness.root / "notes.txt", "Plain notes.\n")
        harness.ingest()
        points = harness.points()
        notes.write_bytes(b"caf\xe9 private words")

        counts = harness.ingest()

        assert counts == RunCounts(failed=1)
        result = harness.result("notes.txt")
        assert result.reason == "not valid UTF-8 text"
        assert result.previous_status == COMPLETE
        assert harness.points() == points
        (record,) = harness.manifest.documents(COLLECTION, "demo")
        assert record.complete

    def test_a_document_with_no_text_left_keeps_the_old_version(self, harness: Harness) -> None:
        guide = write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest()
        points = harness.points()
        guide.write_text("---\n", encoding="utf-8")
        assert harness.ingest() == RunCounts(failed=1)
        assert harness.result("guide.md").reason == "no text found"
        assert harness.points() == points

    def test_a_file_refused_when_read_is_reported(self, harness: Harness) -> None:
        guide = write(harness.root / "guide.md", "# Guide\n\nText.\n")
        connector = LocalConnector()
        (item,) = connector.resolve(str(guide), harness.scope).accepted
        guide.write_text("x" * 2_000_000, encoding="utf-8")  # Over the 1 MB test limit.
        counts = run_ingest(
            [item], connector, harness.scope, harness.target, (), None, harness.results.append
        )
        assert counts == RunCounts(failed=1)
        assert harness.results[0].reason == "larger than the configured size limit"
        assert harness.results[0].previous_status is None
        assert harness.points() == {}


def crash_after(
    monkeypatch: pytest.MonkeyPatch, owner: object, name: str, *, before: bool = False
) -> None:
    """Make owner.name crash, after it has done its work unless before is set."""
    real = getattr(owner, name)

    def crashing(*args: object, **kwargs: object) -> object:
        if not before:
            real(*args, **kwargs)
        raise SimulatedCrash()

    monkeypatch.setattr(owner, name, crashing)


def crash_while_marking_complete(
    self: Manifest, collection: str, document_id: str, at: str
) -> None:
    """Stop inside the transaction, after the update but before it's committed."""
    with self._transaction() as db:
        db.execute(
            "UPDATE documents SET status = 'complete', indexed_at = ? "
            "WHERE collection = ? AND document_id = ?",
            (at, collection, document_id),
        )
        raise SimulatedCrash()


CRASH_POINTS: dict[str, Callable[[pytest.MonkeyPatch, Harness], None]] = {
    "while fetching": lambda mp, h: crash_after(mp, LocalConnector, "fetch"),
    "while parsing": lambda mp, h: crash_after(mp, pipeline, "parse_document", before=True),
    "while embedding": lambda mp, h: crash_after(mp, h.embedder, "embed_documents", before=True),
    "after marking pending": lambda mp, h: crash_after(mp, h.manifest, "mark_pending"),
    "between upsert batches": lambda mp, h: (
        mp.setattr(writer_module, "UPSERT_BATCH_SIZE", 1),
        crash_after(mp, h.client, "upsert"),
    ),
    "after storing chunks": lambda mp, h: crash_after(mp, h.writer, "upsert"),
    "after deleting old chunks": lambda mp, h: crash_after(mp, h.writer, "delete_stale"),
    "while marking complete": lambda mp, h: mp.setattr(
        Manifest, "mark_complete", crash_while_marking_complete
    ),
}


class TestCrashes:
    @pytest.mark.parametrize("crash", list(CRASH_POINTS))
    def test_the_next_run_finishes_the_job(
        self, harness: Harness, tmp_path: Path, crash: str
    ) -> None:
        guide = write(harness.root / "guide.md", long_document("Guide", 3))
        write(harness.root / "other.md", long_document("Other", 2))
        harness.ingest()
        guide.write_text(long_document("Guide", 2) + "\nAn edit.\n", encoding="utf-8")

        with pytest.MonkeyPatch.context() as patch:
            CRASH_POINTS[crash](patch, harness)
            with pytest.raises(SimulatedCrash):
                harness.ingest()

        harness.ingest()

        clean = clean_index(tmp_path, harness.root)
        assert harness.points(keep_times=False) == clean.points(keep_times=False)
        assert harness.records() == clean.records()
        assert all(record["status"] == COMPLETE for record in harness.records())

    @pytest.mark.parametrize("crash", ["after storing chunks", "after deleting old chunks"])
    def test_reverting_the_file_after_a_crash_restores_the_old_version(
        self, harness: Harness, tmp_path: Path, crash: str
    ) -> None:
        original = long_document("Guide", 3)
        guide = write(harness.root / "guide.md", original)
        modified = guide.stat().st_mtime
        harness.ingest()
        before = harness.points(keep_times=False)
        guide.write_text(long_document("Guide", 1), encoding="utf-8")
        with pytest.MonkeyPatch.context() as patch:
            CRASH_POINTS[crash](patch, harness)
            with pytest.raises(SimulatedCrash):
                harness.ingest()
        assert harness.points(keep_times=False) != before
        (record,) = harness.manifest.documents(COLLECTION, "demo")
        assert record.status == PENDING

        guide.write_text(original, encoding="utf-8")
        os.utime(guide, (modified, modified))  # As it was, so only the crash is under test.
        assert harness.ingest() == RunCounts(indexed=1)
        assert harness.points(keep_times=False) == before

    def test_a_crash_on_a_new_document_leaves_it_pending(
        self, harness: Harness, tmp_path: Path
    ) -> None:
        write(harness.root / "guide.md", long_document("Guide", 2))
        with pytest.MonkeyPatch.context() as patch:
            crash_after(patch, harness.writer, "upsert")
            with pytest.raises(SimulatedCrash):
                harness.ingest()
        (record,) = harness.manifest.documents(COLLECTION, "demo")
        assert record.status == PENDING
        assert harness.ingest() == RunCounts(indexed=1)
        assert harness.points(keep_times=False) == clean_index(tmp_path, harness.root).points(
            keep_times=False
        )

    def test_a_stopped_run_is_recorded(self, harness: Harness) -> None:
        write(harness.root / "a.md", "# A\n\nText.\n")
        write(harness.root / "b.md", "# B\n\nText.\n")
        with pytest.MonkeyPatch.context() as patch:
            calls = []
            real = harness.writer.upsert

            def second_crashes(*args: object) -> None:
                calls.append(1)
                if len(calls) == 2:
                    raise SimulatedCrash()
                real(*args)

            patch.setattr(harness.writer, "upsert", second_crashes)
            with pytest.raises(SimulatedCrash):
                harness.ingest()
        last = harness.manifest.last_run()
        assert last is not None
        assert (last.command, last.outcome, last.counts) == (
            "ingest",
            "stopped",
            RunCounts(indexed=1),
        )


class TestFingerprint:
    def test_a_chunker_change_indexes_every_document_again(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(harness.root / "guide.md", long_document("Guide", 2))
        write(harness.root / "notes.txt", "Plain notes.\n")
        harness.ingest()
        old_ids = set(harness.points())

        monkeypatch.setattr(pipeline, "CHUNKER_VERSION", 2)
        assert harness.ingest() == RunCounts(indexed=2)

        new_ids = set(harness.points())
        assert len(new_ids) == len(old_ids)
        assert not new_ids & old_ids  # Every old chunk was deleted.

    def test_a_parser_change_indexes_only_that_file_type_again(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(harness.root / "guide.md", long_document("Guide", 2))
        write(harness.root / "notes.txt", "Plain notes.\n")
        harness.ingest()
        monkeypatch.setitem(registry.PARSER_VERSIONS, ".txt", 2)
        assert harness.ingest() == RunCounts(indexed=1, unchanged=1)
        assert harness.result("notes.txt").outcome == Outcome.INDEXED

    @pytest.mark.parametrize(
        "change",
        [
            lambda mp: mp.setattr(pipeline, "CHUNKER_VERSION", 99),
            lambda mp: mp.setattr(pipeline, "IDENTIFIERS_VERSION", 99),
            lambda mp: mp.setattr(pipeline.schema, "PAYLOAD_VERSION", 99),
            lambda mp: mp.setitem(registry.PARSER_VERSIONS, ".md", 99),
            lambda mp: mp.setattr(
                pipeline, "DEFAULT_SETTINGS", pipeline.ChunkingSettings(target_tokens=300)
            ),
        ],
    )
    def test_every_input_changes_it(self, monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
        before = pipeline_fingerprint(".md", DEFAULT_MODELS, pipeline.DEFAULT_SETTINGS)
        change(monkeypatch)
        after = pipeline_fingerprint(".md", DEFAULT_MODELS, pipeline.DEFAULT_SETTINGS)
        assert before != after

    def test_the_models_change_it(self) -> None:
        other = ModelSet(DEFAULT_MODELS.dense, "Qdrant/bm42")
        assert pipeline_fingerprint(".md", DEFAULT_MODELS) != pipeline_fingerprint(".md", other)

    def test_it_differs_by_file_type_only_through_the_parser_version(self) -> None:
        assert pipeline_fingerprint(".md", DEFAULT_MODELS) == pipeline_fingerprint(
            ".txt", DEFAULT_MODELS
        )


class TestDetails:
    def test_tags_come_from_the_project_and_the_command(self, harness: Harness) -> None:
        write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.project_tags = ("architecture",)
        harness.ingest(tags=["payments", "payments"])
        ((payload, _vectors),) = harness.points().values()
        assert payload[schema.TAGS] == ["architecture", "payments"]
        (record,) = harness.manifest.documents(COLLECTION, "demo")
        assert (record.extra_tags, record.tags) == (("payments",), ("architecture", "payments"))

    def test_without_tag_documents_keep_theirs(self, harness: Harness) -> None:
        write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest(tags=["payments"])
        assert harness.ingest() == RunCounts(unchanged=1)
        ((payload, _vectors),) = harness.points().values()
        assert payload[schema.TAGS] == ["payments"]

    def test_new_tags_replace_old_ones_without_embedding_again(self, harness: Harness) -> None:
        write(harness.root / "guide.md", long_document("Guide", 2))
        harness.ingest(tags=["payments"])
        ids = set(harness.points())
        embedded = len(harness.embedder.embedded)

        assert harness.ingest(tags=["retries"]) == RunCounts(details_updated=1)

        assert set(harness.points()) == ids
        assert len(harness.embedder.embedded) == embedded
        assert {payload[schema.TAGS][0] for payload, _ in harness.points().values()} == {"retries"}
        assert harness.ingest(tags=[]) == RunCounts(details_updated=1)
        assert {len(payload[schema.TAGS]) for payload, _ in harness.points().values()} == {0}

    def test_a_new_project_tag_updates_details(self, harness: Harness) -> None:
        write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest()
        harness.project_tags = ("architecture",)
        assert harness.ingest() == RunCounts(details_updated=1)
        ((payload, _vectors),) = harness.points().values()
        assert payload[schema.TAGS] == ["architecture"]

    def test_a_new_modified_time_updates_details_only(self, harness: Harness) -> None:
        guide = write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest()
        ids = set(harness.points())
        os.utime(guide, (1_700_000_000, 1_700_000_000))
        assert harness.ingest() == RunCounts(details_updated=1)
        assert set(harness.points()) == ids
        ((payload, _vectors),) = harness.points().values()
        assert payload[schema.MODIFIED_AT] == "2023-11-14T22:13:20Z"
        (record,) = harness.manifest.documents(COLLECTION, "demo")
        assert record.modified_at == "2023-11-14T22:13:20Z"

    def test_a_new_display_path_updates_details(
        self, harness: Harness, approved_root: Path
    ) -> None:
        guide = write(approved_root / "docs" / "guide.md", "# Guide\n\nText.\n")
        harness.ingest()
        ((payload, _vectors),) = harness.points().values()
        assert payload[schema.PATH] == "docs/guide.md"
        # A more specific approved root makes the path shorter, though the file is the same.
        harness.scope = make_scope(approved_root, approved_root / "docs")
        assert harness.ingest(guide) == RunCounts(details_updated=1)
        ((payload, _vectors),) = harness.points().values()
        assert (payload[schema.PATH], payload[schema.PATH_PARTS]) == ("guide.md", ["guide.md"])


class TestRefresh:
    def test_reports_a_missing_source_and_keeps_it(self, harness: Harness) -> None:
        gone = write(harness.root / "gone.md", "# Gone\n\nText.\n")
        write(harness.root / "kept.md", "# Kept\n\nText.\n")
        harness.ingest()
        points = harness.points()
        gone.unlink()

        counts = harness.refresh()

        assert counts == RunCounts(unchanged=1, missing=1)
        result = harness.result("gone.md")
        assert (result.outcome, result.reason) == (Outcome.MISSING, "not found")
        assert harness.points() == points
        assert len(harness.manifest.documents(COLLECTION, "demo")) == 2

    def test_indexes_changed_sources_again(self, harness: Harness, tmp_path: Path) -> None:
        guide = write(harness.root / "guide.md", long_document("Guide", 3))
        write(harness.root / "kept.md", "# Kept\n\nText.\n")
        harness.ingest()
        guide.write_text(long_document("Guide", 1), encoding="utf-8")
        assert harness.refresh() == RunCounts(indexed=1, unchanged=1)
        assert harness.points(keep_times=False) == clean_index(tmp_path, harness.root).points(
            keep_times=False
        )

    def test_doesn_t_add_new_files(self, harness: Harness) -> None:
        write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest()
        write(harness.root / "new.md", "# New\n\nText.\n")
        assert harness.refresh() == RunCounts(unchanged=1)

    def test_a_source_no_longer_approved_is_missing(self, harness: Harness, tmp_path: Path) -> None:
        write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        harness.scope = make_scope(elsewhere)
        assert harness.refresh() == RunCounts(missing=1)
        assert harness.results[0].reason == "outside this project's approved folders"

    def test_keeps_tags_given_on_the_command_line(self, harness: Harness) -> None:
        guide = write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest(tags=["payments"])
        guide.write_text("# Guide\n\nNew text.\n", encoding="utf-8")
        assert harness.refresh() == RunCounts(indexed=1)
        ((payload, _vectors),) = harness.points().values()
        assert payload[schema.TAGS] == ["payments"]

    def test_records_the_run(self, harness: Harness) -> None:
        write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest()
        harness.refresh()
        last = harness.manifest.last_run()
        assert last is not None
        assert (last.command, last.outcome, last.counts) == (
            "refresh",
            "completed",
            RunCounts(unchanged=1),
        )


class TestRemove:
    def test_removes_the_document_from_every_collection_and_the_manifest(
        self, harness: Harness
    ) -> None:
        write(harness.root / "private.md", long_document("Private", 2))
        write(harness.root / "kept.md", "# Kept\n\nText.\n")
        harness.ingest()
        private_id = harness.result("private.md").document_id
        kept = harness.document_points("kept.md")

        # The same document indexed with other models, in their own collection.
        other_models = ModelSet("BAAI/bge-base-en-v1.5", "Qdrant/bm25")
        other = schema.collection_name(other_models)
        harness.writer.ensure_collection(other, other_models, FAKE_DIMENSIONS)
        other_target = IndexTarget(
            harness.writer, harness.manifest, other, other_models, harness.embedder, 60
        )
        connector = LocalConnector()
        resolution = connector.resolve(str(harness.root), harness.scope)
        run_ingest(
            resolution.accepted, connector, harness.scope, other_target, (), None, list().append
        )
        assert points_of(harness.client, other)

        collections = remove_document("demo", private_id, harness.writer, harness.manifest)

        assert collections == sorted([COLLECTION, other])
        assert harness.document_points("private.md") == {}
        assert harness.document_points("kept.md") == kept
        assert all(
            payload[schema.DOCUMENT_ID] != private_id
            for payload, _ in points_of(harness.client, other).values()
        )
        assert harness.manifest.find("demo", private_id) == []
        last = harness.manifest.last_run()
        assert last is not None and (last.command, last.counts.removed) == ("remove", 1)

    def test_running_a_stopped_removal_again_finishes_it(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(harness.root / "private.md", long_document("Private", 2))
        harness.ingest()
        private_id = harness.result("private.md").document_id
        with pytest.MonkeyPatch.context() as patch:
            crash_after(patch, harness.manifest, "remove", before=True)
            with pytest.raises(SimulatedCrash):
                remove_document("demo", private_id, harness.writer, harness.manifest)
        assert harness.points() == {}
        assert len(harness.manifest.find("demo", private_id)) == 1  # Still listed, so it can rerun.
        remove_document("demo", private_id, harness.writer, harness.manifest)
        assert harness.manifest.find("demo", private_id) == []

    def test_the_same_file_in_another_project_stays(self, harness: Harness) -> None:
        write(harness.root / "guide.md", "# Guide\n\nText.\n")
        harness.ingest()
        harness.scope = replace(harness.scope, project_id="other")
        harness.ingest()
        demo_id = harness.manifest.documents(COLLECTION, "demo")[0].document_id
        other_id = harness.manifest.documents(COLLECTION, "other")[0].document_id
        assert demo_id != other_id
        remove_document("demo", demo_id, harness.writer, harness.manifest)
        remaining = harness.points()
        assert len(remaining) == 1
        assert next(iter(remaining.values()))[0][schema.PROJECT_ID] == "other"


class TestCollection:
    def test_is_created_once(self) -> None:
        writer = IndexWriter(memory_client())
        assert writer.ensure_collection(COLLECTION, DEFAULT_MODELS, 8) is True
        assert writer.ensure_collection(COLLECTION, DEFAULT_MODELS, 8) is False
        assert writer.collections() == [COLLECTION]

    @pytest.mark.parametrize(
        ("models", "dimensions"),
        [
            (DEFAULT_MODELS, 16),
            (ModelSet("Other/bge-small-en-v1.5", DEFAULT_MODELS.sparse), 8),
            (ModelSet(DEFAULT_MODELS.dense, "Other/bm25"), 8),
        ],
    )
    def test_refuses_a_collection_made_for_other_vectors(
        self, models: ModelSet, dimensions: int
    ) -> None:
        writer = IndexWriter(memory_client())
        writer.ensure_collection(COLLECTION, DEFAULT_MODELS, 8)
        with pytest.raises(IndexMismatchError, match="other models or settings"):
            writer.ensure_collection(COLLECTION, models, dimensions)

    def test_refuses_a_collection_made_by_something_else(self) -> None:
        from qdrant_client import models as qm

        client = memory_client()
        client.create_collection(
            COLLECTION, vectors_config=qm.VectorParams(size=8, distance=qm.Distance.COSINE)
        )
        with pytest.raises(IndexMismatchError):
            IndexWriter(client).ensure_collection(COLLECTION, DEFAULT_MODELS, 8)

    def test_only_this_tool_s_collections_are_listed(self) -> None:
        from qdrant_client import models as qm

        client = memory_client()
        client.create_collection(
            "someone_else", vectors_config=qm.VectorParams(size=8, distance=qm.Distance.COSINE)
        )
        assert IndexWriter(client).collections() == []

    def test_deleting_stale_chunks_needs_some_to_keep(self) -> None:
        writer = IndexWriter(memory_client())
        writer.ensure_collection(COLLECTION, DEFAULT_MODELS, 8)
        with pytest.raises(ValueError, match="keep is empty"):
            writer.delete_stale(COLLECTION, "demo", "doc", [])

    def test_qdrant_errors_never_show_document_text(
        self, harness: Harness, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from qdrant_client.http.exceptions import UnexpectedResponse

        def refuse(*_args: object, **_kwargs: object) -> None:
            raise UnexpectedResponse(400, "Bad Request", b'{"status": "private words"}', None)

        monkeypatch.setattr(harness.client, "upsert", refuse)
        write(harness.root / "guide.md", "# Guide\n\nprivate words\n")
        with pytest.raises(IndexWriteError) as error:
            harness.ingest()
        assert "private" not in str(error.value)
        assert "UnexpectedResponse, status 400" in str(error.value)
