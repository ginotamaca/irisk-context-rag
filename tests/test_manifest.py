import os
import sqlite3
import stat
import sys
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from irisk_context_rag.index import manifest as manifest_module
from irisk_context_rag.index.manifest import (
    COMPLETE,
    PENDING,
    SCHEMA_VERSION,
    DocumentRecord,
    ManifestError,
    RunCounts,
    manifest_path,
    open_manifest,
    open_manifest_read_only,
)

RECORD = DocumentRecord(
    collection="irisk_chunks__test",
    document_id="aaaaaaaa-0000-5000-8000-000000000001",
    project_id="demo",
    source_type="local",
    source_key="/docs/guide.md",
    locator="/docs/guide.md",
    display_path="guide.md",
    file_type=".md",
    size_bytes=10,
    modified_at="2026-01-01T00:00:00Z",
    content_sha256="a" * 64,
    fingerprint="f" * 64,
    extra_tags=("payments",),
    tags=("architecture", "payments"),
    status=PENDING,
    chunk_count=3,
    indexed_at=None,
)


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / "state"


class TestOpening:
    def test_reading_never_creates_it(self, state: Path) -> None:
        assert open_manifest_read_only(state) is None
        assert not state.exists()

    def test_writing_creates_it_once(self, state: Path) -> None:
        open_manifest(state).close()
        open_manifest(state).close()
        connection = sqlite3.connect(manifest_path(state))
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        connection.close()

    @pytest.mark.skipif(sys.platform == "win32", reason="permissions are checked on the Mac")
    def test_only_its_owner_can_read_it(self, state: Path) -> None:
        open_manifest(state).close()
        assert stat.S_IMODE(os.stat(manifest_path(state)).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(state).st_mode) == 0o700

    def test_a_newer_format_is_refused(self, state: Path) -> None:
        open_manifest(state).close()
        connection = sqlite3.connect(manifest_path(state))
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
        connection.close()
        for opener in (open_manifest, open_manifest_read_only):
            with pytest.raises(ManifestError, match="this version of the tool reads format"):
                opener(state)

    def test_a_damaged_file_is_reported(self, state: Path) -> None:
        state.mkdir()
        manifest_path(state).write_bytes(b"not a database, but long enough to look like one" * 20)
        for opener in (open_manifest, open_manifest_read_only):
            with pytest.raises(ManifestError, match="can't be opened"):
                opener(state)

    def test_reading_one_that_was_never_set_up_is_refused(self, state: Path) -> None:
        state.mkdir()
        manifest_path(state).touch()
        with pytest.raises(ManifestError, match="hasn't been set up"):
            open_manifest_read_only(state)

    def make_format_1(self, state: Path) -> None:
        """A manifest as the tool made it before F1, holding one record."""
        state.mkdir()
        connection = sqlite3.connect(manifest_path(state))
        schema = manifest_module._SCHEMA.replace("    web_url TEXT,\n", "")
        connection.executescript(f"BEGIN; {schema} PRAGMA user_version = 1; COMMIT;")
        values = {**asdict(RECORD), "extra_tags": '["payments"]', "tags": '["a", "b"]'}
        values.pop("web_url")
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with connection:
            connection.execute(
                f"INSERT INTO documents ({columns}) VALUES ({marks})", list(values.values())
            )
        connection.close()

    def test_a_format_1_manifest_is_read_without_changing_it(self, state: Path) -> None:
        self.make_format_1(state)
        manifest = open_manifest_read_only(state)
        assert manifest is not None
        [record] = manifest.documents(RECORD.collection, RECORD.project_id)
        manifest.close()
        assert record.web_url is None and record.display_path == "guide.md"
        connection = sqlite3.connect(manifest_path(state))
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 1
        connection.close()

    def test_opening_a_format_1_manifest_to_write_upgrades_it(self, state: Path) -> None:
        self.make_format_1(state)
        manifest = open_manifest(state)
        [record] = manifest.documents(RECORD.collection, RECORD.project_id)
        assert record.web_url is None
        manifest.mark_pending(replace(RECORD, web_url="https://example.sharepoint.com/a"))
        stored = manifest.get(RECORD.collection, RECORD.document_id)
        assert stored is not None and stored.web_url == "https://example.sharepoint.com/a"
        manifest.close()
        connection = sqlite3.connect(manifest_path(state))
        assert connection.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 2
        connection.close()

    def test_a_read_only_connection_can_t_write(self, state: Path) -> None:
        open_manifest(state).close()
        manifest = open_manifest_read_only(state)
        assert manifest is not None
        with pytest.raises(ManifestError, match="can't be updated"):
            manifest.mark_pending(RECORD)
        manifest.close()


class TestDocuments:
    def test_pending_then_complete(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        assert manifest.get(RECORD.collection, RECORD.document_id) == RECORD
        manifest.mark_complete(RECORD.collection, RECORD.document_id, "2026-02-01T00:00:00Z")
        stored = manifest.get(RECORD.collection, RECORD.document_id)
        assert stored == replace(RECORD, status=COMPLETE, indexed_at="2026-02-01T00:00:00Z")
        assert stored is not None and stored.complete
        manifest.close()

    def test_a_new_version_replaces_the_old_and_is_pending(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        manifest.mark_complete(RECORD.collection, RECORD.document_id, "2026-02-01T00:00:00Z")
        manifest.mark_pending(replace(RECORD, content_sha256="b" * 64, chunk_count=5))
        stored = manifest.get(RECORD.collection, RECORD.document_id)
        assert stored is not None
        assert (stored.status, stored.content_sha256, stored.chunk_count) == (PENDING, "b" * 64, 5)
        assert stored.indexed_at is None
        manifest.close()

    def test_details_change_without_touching_the_rest(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        manifest.update_details(
            RECORD.collection,
            RECORD.document_id,
            locator="/new/guide.md",
            display_path="new/guide.md",
            modified_at="2026-03-01T00:00:00Z",
            extra_tags=(),
            tags=("architecture",),
        )
        stored = manifest.get(RECORD.collection, RECORD.document_id)
        assert stored == replace(
            RECORD,
            locator="/new/guide.md",
            display_path="new/guide.md",
            modified_at="2026-03-01T00:00:00Z",
            extra_tags=(),
            tags=("architecture",),
        )
        manifest.close()

    def test_a_link_is_a_detail_too(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        link = "https://example.sharepoint.com/sites/Demo/guide.md"
        manifest.update_details(
            RECORD.collection,
            RECORD.document_id,
            locator=RECORD.locator,
            display_path=RECORD.display_path,
            modified_at=RECORD.modified_at,
            extra_tags=RECORD.extra_tags,
            tags=RECORD.tags,
            web_url=link,
        )
        assert manifest.get(RECORD.collection, RECORD.document_id) == replace(RECORD, web_url=link)
        manifest.close()

    def test_documents_are_listed_by_project_and_collection(self, state: Path) -> None:
        manifest = open_manifest(state)
        second = replace(RECORD, document_id="bbbb", source_key="/docs/a.md")
        manifest.mark_pending(RECORD)
        manifest.mark_pending(second)
        manifest.mark_pending(replace(RECORD, project_id="other", document_id="cccc"))
        manifest.mark_pending(replace(RECORD, collection="irisk_chunks__other"))
        listed = manifest.documents(RECORD.collection, "demo")
        assert [record.document_id for record in listed] == ["bbbb", RECORD.document_id]
        manifest.close()

    def test_find_by_id_prefix_across_collections(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        manifest.mark_pending(replace(RECORD, collection="irisk_chunks__other"))
        manifest.mark_pending(replace(RECORD, document_id="aaaaaaaa-0000-5000-8000-000000000002"))
        assert len(manifest.find("demo", "aaaaaaaa")) == 3
        assert len(manifest.find("demo", RECORD.document_id)) == 2
        assert manifest.find("other", "aaaaaaaa") == []
        assert manifest.find("demo", "aaaaaaab") == []
        manifest.close()

    def test_remove_forgets_it_in_every_collection(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        manifest.mark_pending(replace(RECORD, collection="irisk_chunks__other"))
        manifest.mark_pending(replace(RECORD, project_id="other", document_id="cccc"))
        assert manifest.remove("demo", RECORD.document_id) == 2
        assert manifest.find("demo", RECORD.document_id) == []
        assert len(manifest.find("other", "cccc")) == 1
        manifest.close()

    def test_counts_complete_and_pending_documents_per_project(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        manifest.mark_pending(replace(RECORD, document_id="bbbb"))
        manifest.mark_complete(RECORD.collection, "bbbb", "2026-02-01T00:00:00Z")
        manifest.mark_pending(replace(RECORD, project_id="other", document_id="cccc"))
        manifest.mark_pending(replace(RECORD, collection="irisk_chunks__other", document_id="dddd"))
        assert manifest.document_counts(RECORD.collection) == {"demo": (1, 1), "other": (0, 1)}
        manifest.close()

    def test_a_change_that_fails_part_way_leaves_nothing_behind(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        with pytest.raises(ManifestError):
            with manifest._transaction() as db:
                db.execute("DELETE FROM documents")
                db.execute("INSERT INTO documents (collection) VALUES ('x')")  # Missing columns.
        assert manifest.get(RECORD.collection, RECORD.document_id) is not None
        manifest.close()

    def test_holds_no_document_text(self, state: Path) -> None:
        manifest = open_manifest(state)
        manifest.mark_pending(RECORD)
        manifest.close()
        connection = sqlite3.connect(manifest_path(state))
        columns = [row[1] for row in connection.execute("PRAGMA table_info(documents)")]
        connection.close()
        assert "text" not in columns


class TestRuns:
    def test_the_last_run_of_one_command(self, state: Path) -> None:
        manifest = open_manifest(state)
        assert manifest.last_run("sync") is None
        sync = manifest.start_run("demo", "sync")
        manifest.finish_run(sync, "completed", RunCounts(indexed=1, removed=2))
        manifest.finish_run(manifest.start_run("demo", "ingest"), "completed", RunCounts())
        last_sync = manifest.last_run("sync")
        assert last_sync is not None
        assert (last_sync.command, last_sync.counts) == ("sync", RunCounts(indexed=1, removed=2))
        last = manifest.last_run()
        assert last is not None and last.command == "ingest"
        manifest.close()

    def test_the_last_run_is_reported(self, state: Path) -> None:
        manifest = open_manifest(state)
        assert manifest.last_run() is None
        first = manifest.start_run("demo", "ingest")
        manifest.finish_run(first, "completed", RunCounts(indexed=2, unchanged=1))
        second = manifest.start_run("demo", "refresh")
        last = manifest.last_run()
        assert last is not None
        assert (last.command, last.outcome, last.finished_at) == ("refresh", None, None)
        manifest.finish_run(second, "stopped", RunCounts(missing=1))
        last = manifest.last_run()
        assert last is not None
        assert (last.outcome, last.counts) == ("stopped", RunCounts(missing=1))
        assert last.started_at.endswith("Z")
        manifest.close()
