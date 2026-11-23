"""`ingest`, `sources` and `status` with an in-memory Qdrant and a stand-in embedder.

`tests/test_indexing_qdrant.py` runs the same commands against the real Qdrant binary.
"""

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app
from irisk_context_rag.embedding.embedder import ModelsNotReadyError
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import open_manifest, open_manifest_read_only
from irisk_context_rag.ingest.lock import IngestLock
from irisk_context_rag.service.qdrant_process import ServiceNotRunningError
from tests.conftest import DEFAULT_MODELS
from tests.index_helpers import FakeEmbedder, memory_client, points_of, write

runner = CliRunner()
COLLECTION = schema.collection_name(DEFAULT_MODELS)


@dataclass
class FakeService:
    client: Any
    embedder: FakeEmbedder
    state: Path

    def points(self) -> dict[str, Any]:
        return points_of(self.client, COLLECTION)

    def paths(self) -> set[str]:
        return {payload[schema.PATH] for payload, _ in self.points().values()}

    def document_id(self, name: str) -> str:
        manifest = open_manifest_read_only(self.state)
        assert manifest is not None
        try:
            records = manifest.documents(COLLECTION, "demo")
        finally:
            manifest.close()
        return next(record.document_id for record in records if record.display_path == name)


@pytest.fixture
def home_config(isolated_home: Path, valid_config_text: str) -> Path:
    isolated_home.mkdir()
    config = isolated_home / "config.toml"
    config.write_text(valid_config_text, encoding="utf-8")
    return config


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch, home_config: Path, isolated_home: Path) -> FakeService:
    """Qdrant 'running' in memory, and the models 'set up' as a stand-in embedder."""
    client = memory_client()
    monkeypatch.setattr(client, "close", lambda: None)  # Kept for the next command.
    monkeypatch.setattr(cli, "open_writer", lambda _paths: client)
    monkeypatch.setattr(cli, "check_ready", lambda _folder, _models: None)
    embedder = FakeEmbedder()
    monkeypatch.setattr(cli, "load_embedder", lambda _folder, _models: embedder)
    return FakeService(client, embedder, isolated_home / "state")


def ingest(*args: str, input: str | None = None) -> Any:
    return runner.invoke(app, ["ingest", *args, "--project", "demo"], input=input)


class TestIngest:
    def test_indexes_then_skips_what_is_unchanged(
        self, service: FakeService, approved_root: Path
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nRetryJob text.\n")
        write(approved_root / "notes.txt", "Plain notes.\n")

        first = ingest(str(approved_root))

        assert first.exit_code == 0, first.output
        assert "Indexing into project 'demo'" in first.output
        assert f"Created the collection {COLLECTION} in Qdrant." in first.output
        assert "  indexed    guide.md: 1 chunk(s)" in first.output
        assert "  indexed    notes.txt: 1 chunk(s)" in first.output
        assert "Done: 2 indexed, 0 unchanged, 0 failed." in first.output
        assert "Indexing took " in first.output and " for 2 chunk(s), " in first.output
        assert " chunks a second. Peak memory of this command: " in first.output
        assert service.paths() == {"guide.md", "notes.txt"}

        second = ingest(str(approved_root))
        assert second.exit_code == 0, second.output
        assert "Created the collection" not in second.output
        assert "  unchanged  guide.md" in second.output
        assert "Done: 0 indexed, 2 unchanged, 0 failed." in second.output
        assert " for 0 chunk(s). Peak memory" in second.output

    def test_refused_files_are_listed_but_don_t_fail_the_run(
        self, service: FakeService, approved_root: Path
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        write(approved_root / ".env", "SYNTHETIC=1\n")
        result = ingest(str(approved_root))
        assert result.exit_code == 0, result.output
        assert "Refused (1):\n  .env: name commonly holds secrets" in result.output
        assert "Done: 1 indexed, 0 unchanged, 0 failed, 1 refused." in result.output

    def test_a_failed_document_is_reported_and_the_others_continue(
        self, service: FakeService, approved_root: Path
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        (approved_root / "bad.txt").write_bytes(b"caf\xe9 private words")
        result = ingest(str(approved_root))
        assert result.exit_code == 1
        assert "  failed     bad.txt: not valid UTF-8 text" in result.output
        assert "private words" not in result.output
        assert "Done: 1 indexed, 0 unchanged, 1 failed." in result.output
        assert service.paths() == {"guide.md"}

    def test_a_failure_after_an_earlier_version_says_that_one_stays(
        self, service: FakeService, approved_root: Path
    ) -> None:
        notes = write(approved_root / "notes.txt", "Plain notes.\n")
        ingest(str(approved_root))
        notes.write_bytes(b"caf\xe9")
        result = ingest(str(approved_root))
        assert "The version indexed earlier stays searchable." in result.output
        assert service.paths() == {"notes.txt"}

    def test_nothing_accepted_writes_nothing(
        self, service: FakeService, approved_root: Path, isolated_home: Path
    ) -> None:
        write(approved_root / ".env", "SYNTHETIC=1\n")
        result = ingest(str(approved_root))
        assert result.exit_code == 1
        assert "No file was accepted, so nothing was indexed." in result.output
        assert sorted(path.name for path in isolated_home.iterdir()) == ["config.toml"]
        assert service.client.get_collections().collections == []

    def test_tags_are_stored(self, service: FakeService, approved_root: Path) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        result = ingest(str(approved_root), "--tag", "payments", "--tag", "retries")
        assert result.exit_code == 0, result.output
        ((payload, _),) = service.points().values()
        assert payload[schema.TAGS] == ["payments", "retries"]
        changed = ingest(str(approved_root), "--tag", "payments")
        assert "  updated    guide.md: same content, new path, date, tags or link" in changed.output
        assert "Done: 0 indexed, 0 unchanged, 1 updated, 0 failed." in changed.output

    def test_without_tag_documents_keep_theirs(
        self, service: FakeService, approved_root: Path
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        ingest(str(approved_root), "--tag", "payments")
        again = ingest(str(approved_root))
        assert "Done: 0 indexed, 1 unchanged, 0 failed." in again.output
        refreshed = ingest("--refresh")
        assert "Done: 0 indexed, 1 unchanged, 0 failed." in refreshed.output
        ((payload, _),) = service.points().values()
        assert payload[schema.TAGS] == ["payments"]

    def test_project_tags_from_the_config_are_stored(
        self, service: FakeService, approved_root: Path, home_config: Path
    ) -> None:
        home_config.write_text(
            home_config.read_text(encoding="utf-8") + 'tags = ["architecture"]\n',
            encoding="utf-8",
        )
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        assert ingest(str(approved_root)).exit_code == 0
        ((payload, _),) = service.points().values()
        assert payload[schema.TAGS] == ["architecture"]

    @pytest.mark.parametrize("tag", ["Payments", "two words", "-x", "a" * 65, ""])
    def test_invalid_tags_are_refused_before_anything_is_read(
        self, service: FakeService, approved_root: Path, tag: str
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        result = ingest(str(approved_root), "--tag", tag)
        assert result.exit_code == 2
        assert "tags may use only lowercase letters" in result.output
        assert service.client.get_collections().collections == []

    def test_refresh_reports_a_missing_source_with_the_command_to_remove_it(
        self, service: FakeService, approved_root: Path
    ) -> None:
        gone = write(approved_root / "gone.md", "# Gone\n\nText.\n")
        write(approved_root / "kept.md", "# Kept\n\nText.\n")
        ingest(str(approved_root))
        document_id = service.document_id("gone.md")
        gone.unlink()

        result = ingest("--refresh")

        assert result.exit_code == 0, result.output
        assert "  missing    gone.md: not found. It stays indexed until removed:" in result.output
        assert f"irisk-rag sources remove {document_id} --project demo" in result.output
        assert "  unchanged  kept.md" in result.output
        assert "Done: 0 indexed, 1 unchanged, 0 failed, 1 missing." in result.output
        assert service.paths() == {"gone.md", "kept.md"}

    def test_refresh_with_nothing_indexed_says_so(self, service: FakeService) -> None:
        result = ingest("--refresh")
        assert result.exit_code == 0
        assert "Nothing is indexed in project 'demo', so there's nothing to check." in result.output

    def test_another_ingest_running_blocks_this_one(
        self, service: FakeService, approved_root: Path
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        with IngestLock(service.state):
            result = ingest(str(approved_root))
        assert result.exit_code == 1
        assert "Another ingest or sources remove is running" in result.output
        assert "Nothing was indexed." in result.output
        assert service.client.get_collections().collections == []

    def test_models_not_set_up(
        self, service: FakeService, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def not_ready(_folder: object, _models: object) -> None:
            raise ModelsNotReadyError("The embedding models aren't set up yet")

        monkeypatch.setattr(cli, "check_ready", not_ready)
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        result = ingest(str(approved_root))
        assert result.exit_code == 1
        assert "Run: irisk-rag setup models. Nothing was read or written." in result.output

    def test_a_collection_made_for_other_vectors_is_left_alone(
        self, service: FakeService, approved_root: Path
    ) -> None:
        from qdrant_client import models as qm

        service.client.create_collection(
            COLLECTION, vectors_config=qm.VectorParams(size=3, distance=qm.Distance.DOT)
        )
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        result = ingest(str(approved_root))
        assert result.exit_code == 1
        assert "was made with other models or settings" in result.output
        assert "Nothing was indexed." in result.output
        assert service.client.count(COLLECTION).count == 0

    def test_qdrant_failing_part_way_stops_the_run_and_says_how_to_finish(
        self, service: FakeService, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from qdrant_client.http.exceptions import ResponseHandlingException

        def unreachable(*_args: object, **_kwargs: object) -> None:
            raise ResponseHandlingException(ConnectionError("refused"))

        monkeypatch.setattr(service.client, "upsert", unreachable)
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        result = ingest(str(approved_root))
        assert result.exit_code == 1
        assert "Qdrant couldn't store chunks (ResponseHandlingException)" in result.output
        assert "Running the same command again finishes the job" in result.output
        assert "To check the service: irisk-rag status" in result.output

    def test_ctrl_c_stops_with_the_same_advice(
        self, service: FakeService, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def interrupted(_texts: object) -> None:
            raise KeyboardInterrupt()

        monkeypatch.setattr(service.embedder, "embed_documents", interrupted)
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        result = ingest(str(approved_root))
        assert result.exit_code == 130
        assert "Stopped. Running the same command again finishes the job" in result.output

    def test_a_sharepoint_url_is_not_enabled_and_not_echoed(self, service: FakeService) -> None:
        result = ingest("https://example.sharepoint.com/sites/Demo/a.docx?token=abc123")
        assert result.exit_code == 1
        assert "isn't enabled yet" in result.output
        assert "abc123" not in result.output

    def test_unknown_project(self, service: FakeService, approved_root: Path) -> None:
        result = runner.invoke(app, ["ingest", str(approved_root), "--project", "other"])
        assert result.exit_code == 1
        assert "Unknown project 'other'" in result.output


@pytest.mark.usefixtures("home_config")
class TestArguments:
    @pytest.mark.parametrize(
        ("args", "message"),
        [
            ([], "Give a file, folder or SharePoint URL to ingest, or use --refresh."),
            (["--refresh", "docs"], "--refresh checks every source already indexed"),
            (["--refresh", "--tag", "x"], "--refresh checks every source already indexed"),
            (["--refresh", "--dry-run"], "--refresh checks every source already indexed"),
            (["docs", "--show-chunks"], "--show-chunks works only with --dry-run."),
            (["docs", "--dry-run", "--tag", "x"], "--tag applies only when indexing"),
        ],
    )
    def test_combinations_that_make_no_sense(self, args: list[str], message: str) -> None:
        result = ingest(*args)
        assert result.exit_code == 2
        assert message in result.output
        assert "Nothing was read or written." in result.output


class TestSourcesList:
    def test_nothing_indexed_creates_nothing(self, home_config: Path, isolated_home: Path) -> None:
        result = runner.invoke(app, ["sources", "list", "--project", "demo"])
        assert result.exit_code == 0
        assert "Nothing is indexed in project 'demo' with BAAI/bge-small-en-v1.5." in result.output
        assert sorted(path.name for path in isolated_home.iterdir()) == ["config.toml"]

    def test_lists_ids_full_paths_and_tags_without_the_service(
        self, service: FakeService, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guide = write(approved_root / "guide.md", "# Guide\n\nText.\n")
        write(approved_root / "notes.txt", "Notes.\n")
        ingest(str(approved_root), "--tag", "payments")

        def stopped(_paths: object) -> None:
            raise ServiceNotRunningError()

        monkeypatch.setattr(cli, "open_writer", stopped)
        result = runner.invoke(app, ["sources", "list", "--project", "demo"])

        assert result.exit_code == 0, result.output
        assert f"Project 'demo': 2 document(s), 2 chunk(s), in collection {COLLECTION}" in (
            result.output
        )
        assert f"  {service.document_id('guide.md')}  1 chunk(s), indexed 20" in result.output
        assert " UTC" in result.output
        assert f"    {guide.resolve().as_posix()}" in result.output
        assert "    tags: payments" in result.output

    def test_an_unfinished_document_says_so(
        self, service: FakeService, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")

        def interrupted(*_args: object, **_kwargs: object) -> None:
            raise KeyboardInterrupt()

        monkeypatch.setattr(service.client, "delete", interrupted)
        assert ingest(str(approved_root)).exit_code == 130
        result = runner.invoke(app, ["sources", "list", "--project", "demo"])
        assert "1 chunk(s), not finished: run the ingest again" in result.output

    def test_a_project_no_longer_configured_can_still_be_listed(
        self, service: FakeService, approved_root: Path, home_config: Path
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        ingest(str(approved_root))
        home_config.write_text(
            home_config.read_text(encoding="utf-8").replace("[projects.demo]", "[projects.next]"),
            encoding="utf-8",
        )
        result = runner.invoke(app, ["sources", "list", "--project", "demo"])
        assert "Note: 'demo' isn't in the config. Configured projects: next" in result.output
        assert "Project 'demo': 1 document(s)" in result.output


def remove(document_id: str, input: str | None = None) -> Any:
    return runner.invoke(app, ["sources", "remove", document_id, "--project", "demo"], input=input)


class TestSourcesRemove:
    @pytest.fixture
    def indexed(self, service: FakeService, approved_root: Path) -> FakeService:
        write(approved_root / "private.md", "# Private\n\nText.\n")
        write(approved_root / "kept.md", "# Kept\n\nText.\n")
        assert ingest(str(approved_root)).exit_code == 0
        return service

    def test_answering_no_removes_nothing(self, indexed: FakeService) -> None:
        document_id = indexed.document_id("private.md")
        result = remove(document_id, input="n\n")
        assert result.exit_code == 1
        assert "This removes a document from the index of project 'demo':" in result.output
        assert "private.md" in result.output
        assert "The file itself isn't touched" in result.output
        assert "Remove it? [y/N]" in result.output
        assert "Nothing was removed." in result.output
        assert indexed.paths() == {"private.md", "kept.md"}

    @pytest.mark.parametrize("answer", ["", "\n"])
    def test_no_answer_or_just_enter_removes_nothing(
        self, indexed: FakeService, answer: str
    ) -> None:
        result = remove(indexed.document_id("private.md"), input=answer)
        assert result.exit_code == 1
        assert indexed.paths() == {"private.md", "kept.md"}

    def test_there_is_no_option_to_skip_the_question(self, indexed: FakeService) -> None:
        result = runner.invoke(
            app,
            ["sources", "remove", indexed.document_id("private.md"), "--project", "demo", "--yes"],
        )
        assert result.exit_code == 2
        assert indexed.paths() == {"private.md", "kept.md"}

    def test_answering_yes_removes_it_from_the_index_and_the_manifest(
        self, indexed: FakeService, approved_root: Path
    ) -> None:
        document_id = indexed.document_id("private.md")
        result = remove(document_id, input="y\n")
        assert result.exit_code == 0, result.output
        assert f"Removed. Its chunks are gone from {COLLECTION}" in result.output
        assert indexed.paths() == {"kept.md"}
        assert (approved_root / "private.md").exists()
        listed = runner.invoke(app, ["sources", "list", "--project", "demo"]).output
        assert "private.md" not in listed
        assert "kept.md" in listed

    def test_the_first_8_characters_are_enough(self, indexed: FakeService) -> None:
        document_id = indexed.document_id("private.md")
        result = remove(document_id[:8].upper(), input="y\n")
        assert result.exit_code == 0, result.output
        assert indexed.paths() == {"kept.md"}

    @pytest.mark.parametrize("value", ["abc", "1234567", "../../etc/passwd", "zzzzzzzz", "%"])
    def test_something_that_isn_t_an_id_is_refused(self, indexed: FakeService, value: str) -> None:
        result = remove(value)
        assert result.exit_code == 1
        assert "That isn't a document ID." in result.output
        assert "Nothing was removed." in result.output

    def test_an_unknown_id(self, indexed: FakeService) -> None:
        result = remove("0123abcd")
        assert result.exit_code == 1
        assert "No document in project 'demo' has an ID starting with 0123abcd." in result.output

    def test_a_prefix_two_documents_share_is_refused(self, indexed: FakeService) -> None:
        manifest = open_manifest(indexed.state)
        (record, *_) = manifest.documents(COLLECTION, "demo")
        for suffix in ("1", "2"):
            twin = replace(record, document_id=f"abcdef01-0000-5000-8000-00000000000{suffix}")
            manifest.mark_pending(twin)
        manifest.close()
        result = remove("abcdef01")
        assert result.exit_code == 1
        assert "More than one document's ID starts with abcdef01. Give more of it:" in (
            result.output
        )
        assert "abcdef01-0000-5000-8000-000000000001" in result.output

    def test_the_service_must_be_running(
        self, indexed: FakeService, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def stopped(_paths: object) -> None:
            raise ServiceNotRunningError()

        monkeypatch.setattr(cli, "open_writer", stopped)
        result = remove(indexed.document_id("private.md"), input="y\n")
        assert result.exit_code == 1
        assert "isn't running" in result.output
        assert "Remove it?" not in result.output
        assert "Nothing was removed." in result.output

    def test_another_ingest_running_blocks_it(self, indexed: FakeService) -> None:
        with IngestLock(indexed.state):
            result = remove(indexed.document_id("private.md"), input="y\n")
        assert result.exit_code == 1
        assert "Another ingest or sources remove is running" in result.output
        assert "Nothing was removed." in result.output
        assert indexed.paths() == {"private.md", "kept.md"}


class TestStatus:
    def test_counts_documents_while_the_service_is_stopped(
        self, service: FakeService, approved_root: Path
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        write(approved_root / "notes.txt", "Notes.\n")
        ingest(str(approved_root))
        result = runner.invoke(app, ["status"])
        assert result.exit_code == 3
        assert "  documents: 2 in project demo" in result.output
        assert "  last change: ingest in project demo, 20" in result.output
        assert "UTC, completed" in result.output

    def test_none_indexed_yet(self, home_config: Path, isolated_home: Path) -> None:
        result = runner.invoke(app, ["status"])
        assert "  documents: none indexed yet" in result.output
        assert sorted(path.name for path in isolated_home.iterdir()) == ["config.toml"]

    def test_unfinished_documents_are_counted_apart(
        self, service: FakeService, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")

        def interrupted(*_args: object, **_kwargs: object) -> None:
            raise KeyboardInterrupt()

        monkeypatch.setattr(service.client, "delete", interrupted)
        ingest(str(approved_root))
        output = runner.invoke(app, ["status"]).output
        assert "  documents: 0 in project demo, and 1 not finished: run the ingest again" in output
        assert "stopped before it finished" in output
