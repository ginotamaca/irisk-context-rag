"""`irisk-rag sync` and the links it adds, with an in-memory Qdrant and a stand-in embedder."""

import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import open_manifest
from irisk_context_rag.index.writer import IndexWriter
from irisk_context_rag.ingest import pipeline
from irisk_context_rag.ingest.lock import IngestLock
from irisk_context_rag.ingest.pipeline import remove_document
from irisk_context_rag.retrieval.evidence import Hit, IndexInfo, build_evidence
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import ServiceNotRunningError
from tests.conftest import DEFAULT_MODELS
from tests.index_helpers import FakeEmbedder, memory_client, points_of, write
from tests.test_pipeline import parse_in_process

runner = CliRunner()
COLLECTION = schema.collection_name(DEFAULT_MODELS)
FOLDER_URL = "https://example.sharepoint.com/sites/Demo/Shared Documents/Approved"
LINK_BASE = "https://example.sharepoint.com/sites/Demo/Shared%20Documents/Approved"


@pytest.fixture(autouse=True)
def fast_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "parse_document", parse_in_process)


@pytest.fixture
def synced(tmp_path: Path) -> Path:
    folder = tmp_path / "CloudStorage" / "Demo - Approved"
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def home_config(isolated_home: Path, synced: Path, approved_root: Path) -> Path:
    isolated_home.mkdir()
    config = isolated_home / "config.toml"
    config.write_text(
        f"""
[projects.demo]
[[projects.demo.synced_folders]]
local = "{synced.as_posix()}"
sharepoint_url = "{FOLDER_URL}"

[projects.plain]
local_roots = ["{approved_root.as_posix()}"]
""",
        encoding="utf-8",
    )
    return config


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, home_config: Path) -> Any:
    """Qdrant 'running' in memory, and the models 'set up' as a stand-in embedder."""
    client = memory_client()
    monkeypatch.setattr(client, "close", lambda: None)  # Kept for the next command.
    monkeypatch.setattr(cli, "open_writer", lambda _paths: client)
    monkeypatch.setattr(cli, "check_ready", lambda _folder, _models: None)
    embedder = FakeEmbedder()
    monkeypatch.setattr(cli, "load_embedder", lambda _folder, _models: embedder)
    return client


def sync(*args: str) -> Any:
    return runner.invoke(app, ["sync", *args])


def indexed_paths(client: Any) -> set[str]:
    return {payload[schema.PATH] for payload, _ in points_of(client, COLLECTION).values()}


class TestSync:
    def test_indexes_the_folder_then_skips_what_is_unchanged(
        self, client: Any, synced: Path
    ) -> None:
        write(synced / "guide.md", "# Guide\n\nText.\n")
        write(synced / "notes.txt", "Plain notes.\n")
        write(synced / ".DS_Store", "Finder's own file")

        first = sync()

        assert first.exit_code == 0, first.output
        assert "Syncing. Loading the embedding models..." in first.output
        assert "Project 'demo': 1 synced folder(s)." in first.output
        assert f"Folder: {synced}\n  indexed    guide.md: 1 chunk(s)" in first.output
        assert "Refused (1):\n  .DS_Store: file type not allowed" in first.output
        assert "Done: 2 indexed, 0 unchanged, 0 failed, 1 refused." in first.output
        assert "Project 'plain'" not in first.output  # It has no synced folders.
        assert indexed_paths(client) == {"guide.md", "notes.txt"}

        second = sync("--project", "demo")
        assert second.exit_code == 0, second.output
        assert "  unchanged  guide.md" in second.output
        assert "Done: 0 indexed, 2 unchanged, 0 failed, 1 refused." in second.output

    def test_a_file_deleted_in_sharepoint_is_removed(self, client: Any, synced: Path) -> None:
        write(synced / "guide.md", "# Guide\n\nText.\n")
        old = write(synced / "old.md", "# Old\n\nText.\n")
        sync()
        old.unlink()

        result = sync()

        assert result.exit_code == 0, result.output
        assert "  removed    old.md: no longer in its synced folder" in result.output
        assert "Done: 0 indexed, 1 unchanged, 1 removed, 0 failed." in result.output
        assert indexed_paths(client) == {"guide.md"}

    def test_a_missing_folder_removes_nothing_and_fails_the_run(
        self, client: Any, synced: Path
    ) -> None:
        write(synced / "guide.md", "# Guide\n\nText.\n")
        sync()
        (synced / "guide.md").unlink()
        synced.rmdir()

        result = sync()

        assert result.exit_code == 1
        assert "Not found. Nothing was indexed or removed from it." in result.output
        assert "OneDrive app is running" in result.output
        assert indexed_paths(client) == {"guide.md"}

    def test_a_folder_with_nothing_to_accept_removes_nothing(
        self, client: Any, synced: Path
    ) -> None:
        guide = write(synced / "guide.md", "# Guide\n\nText.\n")
        sync()
        guide.unlink()

        result = sync()

        assert result.exit_code == 1
        assert "while 1 document(s) from it are indexed, so nothing was removed" in result.output
        assert "irisk-rag sources remove <document-id> --project demo" in result.output
        assert indexed_paths(client) == {"guide.md"}

    def test_a_project_without_synced_folders_is_refused(self, client: Any) -> None:
        result = sync("--project", "plain")
        assert result.exit_code == 1
        assert "Project 'plain' has no synced_folders in the config." in result.output

    def test_an_unknown_project_is_refused(self, client: Any) -> None:
        result = sync("--project", "nope")
        assert result.exit_code == 1
        assert "Unknown project 'nope'" in result.output

    def test_no_synced_folders_anywhere_is_refused(
        self, isolated_home: Path, approved_root: Path
    ) -> None:
        isolated_home.mkdir()
        (isolated_home / "config.toml").write_text(
            f'[projects.plain]\nlocal_roots = ["{approved_root.as_posix()}"]\n', encoding="utf-8"
        )
        result = sync()
        assert result.exit_code == 1
        assert "No project has synced_folders in the config." in result.output

    def test_never_starts_the_service(
        self, monkeypatch: pytest.MonkeyPatch, home_config: Path, synced: Path
    ) -> None:
        write(synced / "guide.md", "# Guide\n\nText.\n")

        def not_running(_paths: Any) -> Any:
            raise ServiceNotRunningError()

        monkeypatch.setattr(cli, "open_writer", not_running)
        result = sync()
        assert result.exit_code == 1
        assert "The Qdrant service isn't running." in result.output
        assert "Nothing was read or written." in result.output


class TestDryRun:
    def test_reports_without_reading_or_writing(
        self, home_config: Path, isolated_home: Path, synced: Path
    ) -> None:
        write(synced / "guide.md", "# Guide\n\nText.\n")
        write(synced / ".DS_Store", "Finder's own file")

        result = sync("--dry-run")  # No service: a dry run needs none.

        assert result.exit_code == 0, result.output
        assert "Dry run for project 'demo'. No content was read" in result.output
        assert "  Accepted: 1 file(s), 1 of them not indexed yet\n    guide.md (" in result.output
        assert "Refused (1):\n  .DS_Store: file type not allowed" in result.output
        assert sorted(path.name for path in isolated_home.iterdir()) == ["config.toml"]

    def test_shows_what_a_sync_would_remove(self, client: Any, synced: Path) -> None:
        write(synced / "guide.md", "# Guide\n\nText.\n")
        old = write(synced / "old.md", "# Old\n\nText.\n")
        sync()
        old.unlink()

        result = sync("--dry-run")

        assert result.exit_code == 0, result.output
        assert "  Accepted: 1 file(s), 0 of them not indexed yet" in result.output
        assert "  Already indexed: 1, checked for changes when syncing" in result.output
        assert "  Would remove (1):\n    old.md: no longer in the folder" in result.output
        assert indexed_paths(client) == {"guide.md", "old.md"}

    def test_a_missing_folder_is_reported(self, home_config: Path, synced: Path) -> None:
        synced.rmdir()
        result = sync("--dry-run")
        assert result.exit_code == 0, result.output
        assert "Not found. A sync would index or remove nothing from it." in result.output


class TestLinksInOutput:
    def test_sources_list_shows_the_link(self, client: Any, synced: Path) -> None:
        write(synced / "Specs" / "plan v2.md", "# Plan\n\nText.\n")
        sync()
        result = runner.invoke(app, ["sources", "list", "--project", "demo"])
        assert result.exit_code == 0, result.output
        assert f"    in SharePoint: {LINK_BASE}/Specs/plan%20v2.md" in result.output

    def test_status_shows_the_last_sync(self, client: Any, synced: Path) -> None:
        write(synced / "guide.md", "# Guide\n\nText.\n")
        sync()
        result = runner.invoke(app, ["status"])
        assert "  last sync: project demo, 20" in result.output
        assert ", completed: 1 indexed, 0 unchanged, 0 failed" in result.output

    def test_search_output_shows_the_link(self, capsys: pytest.CaptureFixture[str]) -> None:
        payload = {schema.PATH: "guide.md", schema.TEXT: "Text.", schema.URL: f"{LINK_BASE}/a.md"}
        evidence = build_evidence(
            project_id="demo",
            query="guide",
            query_identifiers=[],
            filters={},
            index=IndexInfo(embedding_model=DEFAULT_MODELS.dense, documents=1, chunks=1),
            hits=[Hit("00000000-0000-5000-8000-000000000001", payload, 0.5)],
        )
        cli._print_evidence(evidence)
        assert f"    open in SharePoint: {LINK_BASE}/a.md\n" in capsys.readouterr().out


NEW_URL = "https://example.sharepoint.com/sites/Demo/Shared Documents/Useful"


def demo_config(home: Path, folders: list[tuple[Path, str]], roots: list[Path]) -> None:
    lines = ['default_project = "demo"', "[projects.demo]"]
    if roots:
        lines.append("local_roots = [" + ", ".join(f'"{root.as_posix()}"' for root in roots) + "]")
    for local, url in folders:
        lines += [
            "[[projects.demo.synced_folders]]",
            f'local = "{local.as_posix()}"',
            f'sharepoint_url = "{url}"',
        ]
    (home / "config.toml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def prune(*args: str, input: str | None = None) -> Any:
    return runner.invoke(app, ["sources", "prune", *args], input=input)


class TestPrune:
    """`sources prune` after the synced folder is switched to another one in the config."""

    @pytest.fixture
    def new(self, tmp_path: Path) -> Path:
        folder = tmp_path / "CloudStorage" / "Demo - Useful"
        write(folder / "useful.md", "# Useful\n\nText.\n")
        return folder

    @pytest.fixture
    def switched(
        self, client: Any, isolated_home: Path, synced: Path, approved_root: Path, new: Path
    ) -> Any:
        """Two files synced from the old folder and one ingested from a local root, then the
        config names the new folder instead of the old one."""
        write(synced / "old.md", "# Old\n\nText.\n")
        write(synced / "Specs" / "plan.md", "# Plan\n\nText.\n")
        write(approved_root / "kept.md", "# Kept\n\nText.\n")
        demo_config(isolated_home, [(synced, FOLDER_URL)], [approved_root])
        assert sync().exit_code == 0
        ingested = runner.invoke(app, ["ingest", str(approved_root), "--project", "demo"])
        assert ingested.exit_code == 0, ingested.output
        assert indexed_paths(client) == {"old.md", "Specs/plan.md", "kept.md"}
        demo_config(isolated_home, [(new, NEW_URL)], [approved_root])
        return client

    def test_a_dry_run_lists_them_and_removes_nothing(
        self, switched: Any, synced: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def not_running(_paths: Any) -> Any:
            raise ServiceNotRunningError()

        monkeypatch.setattr(cli, "open_writer", not_running)  # A dry run needs no service.

        result = prune("--dry-run")

        assert result.exit_code == 0, result.output
        assert (
            f"From {synced}, which is no longer in the config: 2 document(s), 2 chunk(s)\n"
            "  Specs/plan.md\n  old.md\n"
        ) in result.output
        assert (
            "To remove: 2 document(s), 2 chunk(s), from 1 folder(s). The project's 1 other "
            "document(s) stay, and no file is touched."
        ) in result.output
        assert "Dry run: nothing was removed." in result.output
        assert "irisk-rag sources prune --project demo" in result.output
        assert indexed_paths(switched) == {"old.md", "Specs/plan.md", "kept.md"}

    def test_answering_no_removes_nothing(self, switched: Any) -> None:
        result = prune(input="n\n")
        assert result.exit_code == 1
        assert "Remove them from the index? [y/N]" in result.output
        assert "Nothing was removed." in result.output
        assert indexed_paths(switched) == {"old.md", "Specs/plan.md", "kept.md"}

    def test_no_answer_removes_nothing(self, switched: Any) -> None:
        result = prune(input="")
        assert result.exit_code == 1
        assert indexed_paths(switched) == {"old.md", "Specs/plan.md", "kept.md"}

    def test_there_is_no_option_to_skip_the_question(self, switched: Any) -> None:
        result = prune("--yes")
        assert result.exit_code == 2
        assert indexed_paths(switched) == {"old.md", "Specs/plan.md", "kept.md"}

    def test_answering_yes_removes_only_the_old_folder_s_documents(
        self, switched: Any, synced: Path
    ) -> None:
        result = prune(input="y\n")

        assert result.exit_code == 0, result.output
        assert "  removed    old.md: its synced folder is no longer in the config" in result.output
        assert result.output.rstrip().endswith(
            "Removed 2 document(s) and their 2 chunk(s) from the index. "
            "1 document(s) stay in project 'demo'."
        )
        assert indexed_paths(switched) == {"kept.md"}
        assert (synced / "old.md").exists()  # The files aren't touched.
        assert (synced / "Specs" / "plan.md").exists()
        listed = runner.invoke(app, ["sources", "list", "--project", "demo"]).output
        assert "old.md" not in listed
        assert "kept.md" in listed
        status = runner.invoke(app, ["status"]).output
        assert "  last change: prune in project demo, 20" in status

    def test_then_the_first_sync_indexes_the_new_folder_only(self, switched: Any) -> None:
        prune(input="y\n")

        result = sync()

        assert result.exit_code == 0, result.output
        assert "Done: 1 indexed, 0 unchanged, 0 failed." in result.output
        assert "Note:" not in result.output
        assert indexed_paths(switched) == {"kept.md", "useful.md"}

    def test_a_sync_points_to_prune_while_they_are_indexed(self, switched: Any) -> None:
        note = (
            "Note: 2 document(s) in project 'demo' came from a synced folder that's no longer in "
            "the config, and a sync leaves them. To remove them:\n"
            "  irisk-rag sources prune --project demo"
        )
        dry_run = sync("--dry-run")
        assert note in dry_run.output

        result = sync()

        assert result.exit_code == 0, result.output
        assert note in result.output
        assert indexed_paths(switched) == {"old.md", "Specs/plan.md", "kept.md", "useful.md"}

    def test_a_missing_folder_still_in_the_config_keeps_its_documents(
        self, switched: Any, isolated_home: Path, synced: Path, approved_root: Path, new: Path
    ) -> None:
        demo_config(isolated_home, [(synced, FOLDER_URL), (new, NEW_URL)], [approved_root])
        shutil.rmtree(synced)  # As if OneDrive were signed out.

        result = prune(input="y\n")

        assert result.exit_code == 0, result.output
        assert "Nothing to remove." in result.output
        assert indexed_paths(switched) == {"old.md", "Specs/plan.md", "kept.md"}

    def test_a_synced_file_now_under_a_local_root_stays(
        self, switched: Any, isolated_home: Path, synced: Path, approved_root: Path, new: Path
    ) -> None:
        demo_config(isolated_home, [(new, NEW_URL)], [approved_root, synced])
        result = prune(input="y\n")
        assert result.exit_code == 0, result.output
        assert "Nothing to remove." in result.output

    def test_nothing_to_remove_without_a_switch(self, client: Any, synced: Path) -> None:
        write(synced / "guide.md", "# Guide\n\nText.\n")
        sync()
        result = prune("--project", "demo")
        assert result.exit_code == 0, result.output
        assert (
            "No document in project 'demo' comes from a synced folder that's no longer in the "
            "config. Nothing to remove."
        ) in result.output
        assert indexed_paths(client) == {"guide.md"}

    def test_an_unknown_project_is_refused(self, switched: Any) -> None:
        result = prune("--project", "nope", input="y\n")
        assert result.exit_code == 1
        assert "Unknown project 'nope'" in result.output
        assert "Nothing was removed." in result.output

    def test_the_service_must_be_running(
        self, switched: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def not_running(_paths: Any) -> Any:
            raise ServiceNotRunningError()

        monkeypatch.setattr(cli, "open_writer", not_running)
        result = prune(input="y\n")
        assert result.exit_code == 1
        assert "The Qdrant service isn't running." in result.output
        assert "Remove them" not in result.output
        assert "Nothing was removed." in result.output

    def test_a_sync_running_blocks_it(self, switched: Any, isolated_home: Path) -> None:
        with IngestLock(ServicePaths(isolated_home).state):
            result = prune(input="y\n")
        assert result.exit_code == 1
        assert "Another ingest, sync or removal is running" in result.output
        assert "Nothing was removed." in result.output
        assert indexed_paths(switched) == {"old.md", "Specs/plan.md", "kept.md"}

    def test_a_document_removed_while_it_asks_isn_t_counted_twice(
        self, switched: Any, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def remove_one_meanwhile(_question: str, **_kwargs: Any) -> bool:
            state = ServicePaths(isolated_home).state
            manifest = open_manifest(state)
            records = manifest.documents(COLLECTION, "demo")
            (record,) = [r for r in records if r.display_path == "old.md"]
            remove_document("demo", record.document_id, IndexWriter(switched), manifest)
            manifest.close()
            return True

        monkeypatch.setattr(cli.typer, "confirm", remove_one_meanwhile)
        result = prune()
        assert result.exit_code == 0, result.output
        assert "Removed 1 document(s) and their 1 chunk(s) from the index." in result.output
        assert indexed_paths(switched) == {"kept.md"}

    def test_only_what_it_listed_is_removed(
        self,
        switched: Any,
        isolated_home: Path,
        synced: Path,
        approved_root: Path,
        new: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def sync_the_old_folder_meanwhile(_question: str, **_kwargs: Any) -> bool:
            # As a serve started before the switch would, still using the old config.
            write(synced / "late.md", "# Late\n\nText.\n")
            demo_config(isolated_home, [(synced, FOLDER_URL)], [approved_root])
            assert sync().exit_code == 0
            demo_config(isolated_home, [(new, NEW_URL)], [approved_root])
            return True

        monkeypatch.setattr(cli.typer, "confirm", sync_the_old_folder_meanwhile)
        result = prune()
        assert result.exit_code == 0, result.output
        assert "Removed 2 document(s)" in result.output
        assert indexed_paths(switched) == {"kept.md", "late.md"}
