"""Syncing the folders the OneDrive app keeps in step with SharePoint (FD11), against an in-memory
Qdrant with a stand-in embedder. Every folder and file here is synthetic."""

import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest

from irisk_context_rag.connectors import local
from irisk_context_rag.connectors.local import LocalConnector, sharepoint_link
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import RunCounts, open_manifest
from irisk_context_rag.index.writer import IndexWriter
from irisk_context_rag.ingest import pipeline
from irisk_context_rag.ingest.pipeline import DocumentResult, IndexTarget, Outcome, run_ingest
from irisk_context_rag.models import ProjectScope, SyncedFolder
from irisk_context_rag.sync import folders
from irisk_context_rag.sync.folders import (
    COMMAND,
    PRUNE_COMMAND,
    REASON_GONE,
    FolderPlan,
    Hold,
    former_folder,
    outermost_folders,
    plan_folder,
    run_prune,
    run_sync,
    unlisted_documents,
)
from tests.conftest import DEFAULT_MODELS, make_dir_link, make_scope
from tests.index_helpers import FAKE_DIMENSIONS, FakeEmbedder, memory_client, points_of, write
from tests.test_pipeline import parse_in_process

COLLECTION = schema.collection_name(DEFAULT_MODELS)
FOLDER_URL = "https://example.sharepoint.com/sites/Demo/Shared Documents/Approved"
LINK_BASE = "https://example.sharepoint.com/sites/Demo/Shared%20Documents/Approved"


@pytest.fixture(autouse=True)
def fast_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "parse_document", parse_in_process)


def synced_scope(
    *folders: tuple[Path, str], roots: tuple[Path, ...] = (), **changes: Any
) -> ProjectScope:
    scope = make_scope(*roots)
    synced = tuple(SyncedFolder(local, url) for local, url in folders)
    return replace(scope, synced_folders=synced, **changes)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Stands in for a folder the OneDrive app syncs."""
    path = tmp_path / "CloudStorage" / "Demo - Approved"
    path.mkdir(parents=True)
    return path


@dataclass
class Sync:
    folder: Path
    state: Path
    client: Any = field(default_factory=memory_client)
    embedder: FakeEmbedder = field(default_factory=FakeEmbedder)
    results: list[DocumentResult] = field(default_factory=list)
    headings: list[FolderPlan] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.writer = IndexWriter(self.client)
        self.writer.ensure_collection(COLLECTION, DEFAULT_MODELS, FAKE_DIMENSIONS)
        self.manifest = open_manifest(self.state)
        self.scope = synced_scope((self.folder, FOLDER_URL))

    @property
    def target(self) -> IndexTarget:
        return IndexTarget(
            self.writer, self.manifest, COLLECTION, DEFAULT_MODELS, self.embedder, 60
        )

    def plans(self) -> list[FolderPlan]:
        records = self.manifest.documents(COLLECTION, self.scope.project_id)
        folders = outermost_folders(self.scope)
        return [plan_folder(folder, self.scope, records) for folder in folders]

    def run(self) -> RunCounts:
        self.results = []
        self.headings = []
        return run_sync(
            self.plans(), self.scope, self.target, (), self.results.append, self.headings.append
        )

    def outcomes(self) -> dict[str, Outcome]:
        return {result.display_path: result.outcome for result in self.results}

    def result(self, name: str) -> DocumentResult:
        return next(result for result in self.results if result.display_path == name)

    def payloads(self) -> dict[str, dict[str, Any]]:
        """One chunk's payload per indexed path."""
        return {
            payload[schema.PATH]: payload
            for payload, _ in points_of(self.client, COLLECTION).values()
        }

    def record(self, name: str) -> Any:
        records = self.manifest.documents(COLLECTION, self.scope.project_id)
        return next((record for record in records if record.display_path == name), None)


@pytest.fixture
def sync(folder: Path, tmp_path: Path) -> Sync:
    return Sync(folder, tmp_path / "state")


class TestLinks:
    def test_a_link_is_the_folder_url_then_the_path(self) -> None:
        link = sharepoint_link(FOLDER_URL, ("Specs", "Retry plan v2.docx"))
        assert link == f"{LINK_BASE}/Specs/Retry%20plan%20v2.docx?web=1"

    def test_a_folder_url_copied_from_a_browser_isn_t_encoded_twice(self) -> None:
        copied = "https://example.sharepoint.com/sites/Demo/Shared%20Documents/Approved/"
        assert sharepoint_link(copied, ("a.md",)) == f"{LINK_BASE}/a.md?web=1"

    def test_characters_that_mean_something_in_a_url_are_encoded(self) -> None:
        link = sharepoint_link(FOLDER_URL, ("Q&A #1 at 50%? (draft).md",))
        assert link == f"{LINK_BASE}/Q&A%20%231%20at%2050%25%3F%20(draft).md?web=1"

    def test_names_are_encoded_in_one_unicode_form(self) -> None:
        decomposed = "Café.md"  # How macOS can store "Café".
        assert sharepoint_link(FOLDER_URL, (decomposed,)) == f"{LINK_BASE}/Caf%C3%A9.md?web=1"

    @pytest.mark.parametrize(
        "name",
        [
            *("a.md", "A.MD", "notes.v2.Md"),
            *("a.txt", "B.TXT", "a.pdf.txt"),
            *("a.docx", "C.DocX", "a.md.docx"),
        ],
    )
    def test_a_markdown_text_or_word_link_opens_in_the_browser(self, name: str) -> None:
        assert sharepoint_link(FOLDER_URL, (name,)) == f"{LINK_BASE}/{name}?web=1"

    @pytest.mark.parametrize("name", ["a.pdf", "A.PDF", "md", "txt", "docx", "a.docx.pdf", "web=1"])
    def test_other_links_are_the_file_s_plain_address(self, name: str) -> None:
        assert sharepoint_link(FOLDER_URL, (name,)) == f"{LINK_BASE}/{name}"

    def test_a_folder_named_like_a_viewer_type_doesn_t_count(self) -> None:
        link = sharepoint_link(FOLDER_URL, ("Specs.md", "Notes.txt", "Old.docx", "plan.pdf"))
        assert link == f"{LINK_BASE}/Specs.md/Notes.txt/Old.docx/plan.pdf"

    def test_the_host_is_lowercased(self) -> None:
        link = sharepoint_link("https://Example.SharePoint.com/sites/Demo", ("a.md",))
        assert link == "https://example.sharepoint.com/sites/Demo/a.md?web=1"

    def test_a_synced_file_gets_its_link(self, folder: Path) -> None:
        write(folder / "Specs" / "plan v2.md", "# Plan\n\nText.\n")
        accepted = LocalConnector().resolve(str(folder), synced_scope((folder, FOLDER_URL)))
        [item] = accepted.accepted
        assert item.display_path == "Specs/plan v2.md"
        assert item.web_url == f"{LINK_BASE}/Specs/plan%20v2.md?web=1"

    def test_a_file_in_a_local_root_has_no_link(self, approved_root: Path) -> None:
        write(approved_root / "a.md", "# A\n\nText.\n")
        [item] = LocalConnector().resolve(str(approved_root), make_scope(approved_root)).accepted
        assert item.web_url is None

    def test_the_most_specific_folder_gives_the_link(self, folder: Path) -> None:
        inner = folder / "Inner"
        write(inner / "a.md", "# A\n\nText.\n")
        other = "https://example.sharepoint.com/sites/Other/Shared Documents/Inner"
        scope = synced_scope((folder, FOLDER_URL), (inner, other))
        [item] = LocalConnector().resolve(str(folder), scope).accepted
        assert item.web_url == "https://example.sharepoint.com/sites/Other/Shared%20Documents/Inner/a.md?web=1"

    def test_reading_the_file_keeps_its_link(self, folder: Path) -> None:
        write(folder / "a.md", "# A\n\nText.\n")
        scope = synced_scope((folder, FOLDER_URL))
        connector = LocalConnector()
        [item] = connector.resolve(str(folder), scope).accepted
        assert connector.fetch(item, scope).item.web_url == f"{LINK_BASE}/a.md?web=1"

    def test_a_synced_folder_is_an_approved_folder(self, folder: Path, tmp_path: Path) -> None:
        write(folder / "a.md", "# A\n\nText.\n")
        outside = write(tmp_path / "elsewhere" / "b.md", "# B\n\nText.\n")
        scope = synced_scope((folder, FOLDER_URL))
        assert LocalConnector().resolve(str(folder / "a.md"), scope).accepted
        refused = LocalConnector().resolve(str(outside), scope).refused
        assert [source.reason for source in refused] == ["outside this project's approved folders"]


class TestFolders:
    def test_a_folder_inside_another_or_repeated_is_walked_once(self, folder: Path) -> None:
        inner = folder / "Inner"
        inner.mkdir()
        scope = synced_scope((folder, FOLDER_URL), (inner, FOLDER_URL), (folder, FOLDER_URL))
        assert [synced.local for synced in outermost_folders(scope)] == [folder]

    def test_separate_folders_are_both_kept(self, tmp_path: Path) -> None:
        first, second = tmp_path / "one", tmp_path / "two"
        first.mkdir()
        second.mkdir()
        scope = synced_scope((first, FOLDER_URL), (second, FOLDER_URL))
        assert [synced.local for synced in outermost_folders(scope)] == [first, second]


class TestSync:
    def test_the_first_sync_indexes_every_file_with_its_link(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nRetryJob text.\n")
        write(sync.folder / "notes" / "plan.txt", "Plain notes.\n")

        counts = sync.run()

        assert counts == RunCounts(indexed=2)
        assert sync.outcomes() == {"guide.md": Outcome.INDEXED, "notes/plan.txt": Outcome.INDEXED}
        payloads = sync.payloads()
        assert payloads["guide.md"][schema.URL] == f"{LINK_BASE}/guide.md?web=1"
        assert payloads["notes/plan.txt"][schema.URL] == f"{LINK_BASE}/notes/plan.txt?web=1"
        assert sync.record("guide.md").web_url == f"{LINK_BASE}/guide.md?web=1"
        last = sync.manifest.last_run(COMMAND)
        assert last is not None and last.command == "sync" and last.outcome == "completed"
        assert [heading.folder.local for heading in sync.headings] == [sync.folder]

    def test_a_second_sync_changes_nothing(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        sync.run()
        embedded = len(sync.embedder.embedded)
        before = points_of(sync.client, COLLECTION)

        assert sync.run() == RunCounts(unchanged=1)
        assert len(sync.embedder.embedded) == embedded
        assert points_of(sync.client, COLLECTION) == before

    def test_a_changed_file_is_indexed_again(self, sync: Sync) -> None:
        guide = write(sync.folder / "guide.md", "# Guide\n\nFirst version.\n")
        sync.run()
        guide.write_text("# Guide\n\nSecond version.\n", encoding="utf-8")

        assert sync.run() == RunCounts(indexed=1)
        assert "Second version." in sync.payloads()["guide.md"][schema.TEXT]

    def test_a_deleted_file_is_removed(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        old = write(sync.folder / "old.md", "# Old\n\nText.\n")
        sync.run()
        old.unlink()

        assert sync.run() == RunCounts(unchanged=1, removed=1)
        assert sync.result("old.md").outcome == Outcome.REMOVED
        assert sync.result("old.md").reason == REASON_GONE
        assert set(sync.payloads()) == {"guide.md"}
        assert sync.record("old.md") is None

    def test_a_renamed_file_is_removed_and_indexed_again(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        sync.run()
        (sync.folder / "guide.md").rename(sync.folder / "handbook.md")

        assert sync.run() == RunCounts(indexed=1, removed=1)
        assert sync.outcomes() == {"handbook.md": Outcome.INDEXED, "guide.md": Outcome.REMOVED}
        assert sync.payloads()["handbook.md"][schema.URL] == f"{LINK_BASE}/handbook.md?web=1"
        assert set(sync.payloads()) == {"handbook.md"}

    def test_a_file_no_longer_accepted_stays_indexed(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        write(sync.folder / "notes.txt", "Plain notes.\n")
        sync.run()
        sync.scope = replace(sync.scope, allowed_extensions=frozenset({".md"}))

        assert sync.run() == RunCounts(unchanged=1, missing=1)
        assert sync.result("notes.txt").outcome == Outcome.MISSING
        assert sync.result("notes.txt").reason == "file type not allowed"
        assert set(sync.payloads()) == {"guide.md", "notes.txt"}

    def test_a_missing_folder_removes_nothing(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        sync.run()
        shutil.rmtree(sync.folder)  # As if the OneDrive app were signed out.

        [plan] = sync.plans()
        assert plan.hold == Hold.NOT_FOUND
        assert sync.run() == RunCounts()
        assert set(sync.payloads()) == {"guide.md"}

    def test_a_folder_with_nothing_to_accept_removes_nothing(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        write(sync.folder / "notes.md", "# Notes\n\nText.\n")
        sync.run()
        for path in sync.folder.iterdir():
            path.unlink()
        write(sync.folder / ".DS_Store", "Finder's own file")  # Refused, so not a file to keep.

        [plan] = sync.plans()
        assert (plan.hold, plan.indexed) == (Hold.NO_FILES, 2)
        assert sync.run() == RunCounts()
        assert set(sync.payloads()) == {"guide.md", "notes.md"}

    def test_an_empty_folder_with_nothing_indexed_is_fine(self, sync: Sync) -> None:
        [plan] = sync.plans()
        assert plan.hold is None
        assert sync.run() == RunCounts()

    def test_one_file_left_still_lets_the_others_be_removed(self, sync: Sync) -> None:
        for name in ("a.md", "b.md", "c.md"):
            write(sync.folder / name, f"# {name}\n\nText.\n")
        sync.run()
        (sync.folder / "a.md").unlink()
        (sync.folder / "b.md").unlink()

        assert sync.run() == RunCounts(unchanged=1, removed=2)

    def test_documents_from_other_folders_are_left_alone(
        self, sync: Sync, approved_root: Path
    ) -> None:
        local = write(approved_root / "local.md", "# Local\n\nText.\n")
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")  # So the folder isn't held back.
        sync.scope = synced_scope((sync.folder, FOLDER_URL), roots=(approved_root,))
        connector = LocalConnector()
        accepted = connector.resolve(str(approved_root), sync.scope).accepted
        run_ingest(accepted, connector, sync.scope, sync.target, (), None, list().append)
        local.unlink()  # Only `ingest --refresh` reports this one; a sync doesn't touch it.

        assert sync.run() == RunCounts(indexed=1)
        assert set(sync.payloads()) == {"local.md", "guide.md"}

    def test_a_new_folder_url_updates_links_without_embedding_again(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        sync.run()
        embedded = len(sync.embedder.embedded)
        moved = "https://example.sharepoint.com/sites/Demo/Shared Documents/Moved"
        sync.scope = synced_scope((sync.folder, moved))

        assert sync.run() == RunCounts(details_updated=1)
        assert len(sync.embedder.embedded) == embedded
        link = "https://example.sharepoint.com/sites/Demo/Shared%20Documents/Moved/guide.md?web=1"
        assert sync.payloads()["guide.md"][schema.URL] == link
        assert sync.record("guide.md").web_url == link

    def test_a_link_indexed_before_web_1_gains_it_without_embedding_again(
        self, sync: Sync, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        write(sync.folder / "plan.txt", "Plain notes.\n")
        monkeypatch.setattr(local, "_OPENS_IN_VIEWER", frozenset())  # As links were before.
        sync.run()
        assert sync.record("guide.md").web_url == f"{LINK_BASE}/guide.md"
        assert sync.record("plan.txt").web_url == f"{LINK_BASE}/plan.txt"
        embedded = len(sync.embedder.embedded)
        monkeypatch.undo()

        assert sync.run() == RunCounts(details_updated=2)
        assert len(sync.embedder.embedded) == embedded
        for name in ("guide.md", "plan.txt"):
            assert sync.payloads()[name][schema.URL] == f"{LINK_BASE}/{name}?web=1"
            assert sync.record(name).web_url == f"{LINK_BASE}/{name}?web=1"
        assert sync.run() == RunCounts(unchanged=2)

    def test_a_file_indexed_before_its_folder_was_synced_gains_its_link(
        self, sync: Sync
    ) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        plain = make_scope(sync.folder)
        connector = LocalConnector()
        accepted = connector.resolve(str(sync.folder), plain).accepted
        run_ingest(accepted, connector, plain, sync.target, (), None, list().append)
        assert sync.payloads()["guide.md"][schema.URL] is None
        embedded = len(sync.embedder.embedded)

        assert sync.run() == RunCounts(details_updated=1)
        assert len(sync.embedder.embedded) == embedded
        assert sync.payloads()["guide.md"][schema.URL] == f"{LINK_BASE}/guide.md?web=1"

    def test_tags_given_with_ingest_are_kept(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        connector = LocalConnector()
        accepted = connector.resolve(str(sync.folder), sync.scope).accepted
        run_ingest(accepted, connector, sync.scope, sync.target, (), ["payments"], list().append)

        assert sync.run() == RunCounts(unchanged=1)
        assert sync.payloads()["guide.md"][schema.TAGS] == ["payments"]


class TestUnlisted:
    """The documents `sources prune` removes: synced from a folder no longer in the config."""

    def records(self, sync: Sync) -> list[Any]:
        return sync.manifest.documents(COLLECTION, sync.scope.project_id)

    def test_a_folder_taken_out_of_the_config_leaves_them(
        self, sync: Sync, tmp_path: Path
    ) -> None:
        write(sync.folder / "Specs" / "plan.md", "# Plan\n\nText.\n")
        sync.run()
        other = tmp_path / "CloudStorage" / "Other"
        other.mkdir()
        sync.scope = synced_scope((other, FOLDER_URL))

        unlisted = unlisted_documents(sync.scope, self.records(sync))

        assert [record.display_path for record in unlisted] == ["Specs/plan.md"]
        assert Path(former_folder(unlisted[0])) == sync.folder.resolve()

    def test_pruning_removes_them_and_records_a_run(self, sync: Sync, tmp_path: Path) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        sync.run()
        other = tmp_path / "CloudStorage" / "Other"
        other.mkdir()
        sync.scope = synced_scope((other, FOLDER_URL))
        results: list[DocumentResult] = []

        unlisted = unlisted_documents(sync.scope, self.records(sync))
        counts = run_prune("demo", unlisted, sync.writer, sync.manifest, results.append)

        assert counts == RunCounts(removed=1)
        assert [result.outcome for result in results] == [Outcome.REMOVED]
        assert sync.payloads() == {}
        assert self.records(sync) == []
        last = sync.manifest.last_run()
        assert last is not None and last.command == PRUNE_COMMAND
        assert (sync.folder / "guide.md").exists()

    def test_documents_of_folders_in_the_config_are_never_unlisted(self, sync: Sync) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        sync.run()
        shutil.rmtree(sync.folder)  # Missing, as with OneDrive stopped, but still configured.
        assert unlisted_documents(sync.scope, self.records(sync)) == []

    def test_a_document_without_a_link_is_never_unlisted(
        self, sync: Sync, approved_root: Path
    ) -> None:
        write(approved_root / "local.md", "# Local\n\nText.\n")
        plain = make_scope(approved_root)
        connector = LocalConnector()
        accepted = connector.resolve(str(approved_root), plain).accepted
        run_ingest(accepted, connector, plain, sync.target, (), None, list().append)

        assert len(self.records(sync)) == 1
        assert unlisted_documents(sync.scope, self.records(sync)) == []

    def test_a_document_of_another_source_type_is_never_unlisted(
        self, sync: Sync, tmp_path: Path
    ) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        sync.run()
        (record,) = self.records(sync)
        other = tmp_path / "CloudStorage" / "Other"
        other.mkdir()
        sync.scope = synced_scope((other, FOLDER_URL))
        assert unlisted_documents(sync.scope, [record]) == [record]
        assert unlisted_documents(sync.scope, [replace(record, source_type="sharepoint")]) == []

    @pytest.mark.parametrize(
        ("on_disk", "in_config"),
        [("Café", "Café"), ("Café", "Café")],
        ids=["composed-on-disk", "decomposed-on-disk"],
    )
    def test_a_folder_written_in_another_unicode_form_still_holds_them(
        self, tmp_path: Path, on_disk: str, in_config: str
    ) -> None:
        write(tmp_path / on_disk / "guide.md", "# Guide\n\nText.\n")
        sync = Sync(tmp_path / on_disk, tmp_path / "state")
        sync.run()
        sync.scope = synced_scope((tmp_path / in_config, FOLDER_URL))
        assert unlisted_documents(sync.scope, self.records(sync)) == []

    def test_a_folder_given_through_a_link_still_holds_them(self, tmp_path: Path) -> None:
        real = tmp_path / "real"
        write(real / "guide.md", "# Guide\n\nText.\n")
        make_dir_link(tmp_path / "link", real)
        sync = Sync(tmp_path / "link", tmp_path / "state")
        sync.run()  # The files are recorded under the real path.
        assert len(self.records(sync)) == 1
        assert unlisted_documents(sync.scope, self.records(sync)) == []

    def test_a_folder_that_can_t_be_resolved_still_holds_them(
        self, sync: Sync, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(sync.folder / "guide.md", "# Guide\n\nText.\n")
        sync.run()
        monkeypatch.setattr(folders, "_resolved", lambda _path: None)
        assert unlisted_documents(sync.scope, self.records(sync)) == []

    def test_the_former_folder_falls_back_to_the_file_s_parent(self, sync: Sync) -> None:
        write(sync.folder / "Specs" / "plan.md", "# Plan\n\nText.\n")
        sync.run()
        (record,) = self.records(sync)
        odd = replace(record, display_path="elsewhere.md")
        assert Path(former_folder(odd)) == Path(record.locator).parent
