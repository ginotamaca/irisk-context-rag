"""One sync of a project's synced folders, which the OneDrive app keeps in step with SharePoint.

A sync is an ingest of those folders that also removes what has gone from them (FD11): new and
changed files go through the pipeline, unchanged ones are skipped, and a document whose file no
longer exists is removed from the index.

Removal is where the care goes. A OneDrive that's signed out or stopped can leave a folder missing,
or holding no files it would accept, which would look as if every file had been deleted. A folder
in either state removes nothing, and the run says why. A file that still exists but is no longer
accepted, such as one that grew past the size limit, stays indexed and is reported, as `--refresh`
does.

Nothing here writes to a synced folder: the sync is two-way, so a change would reach SharePoint.

A sync reads only the folders in the config, so taking a folder out of it leaves its documents in
the index. `unlisted_documents` finds them, and `irisk-rag sources prune` removes them after asking.
"""

import os
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from irisk_context_rag.connectors.local import SOURCE_TYPE, LocalConnector
from irisk_context_rag.index.manifest import DocumentRecord, Manifest, RunCounts
from irisk_context_rag.index.writer import IndexWriter
from irisk_context_rag.ingest.pipeline import (
    DocumentResult,
    IndexTarget,
    Outcome,
    ingest_document,
    purge_document,
    recorded_run,
)
from irisk_context_rag.models import ProjectScope, Resolution, SourceItem, SyncedFolder

COMMAND = "sync"  # How the manifest's run history names a sync.
PRUNE_COMMAND = "prune"  # And `sources prune`.
REASON_GONE = "no longer in its synced folder"
REASON_NOT_ACCEPTED = "no longer accepted"
REASON_UNLISTED = "its synced folder is no longer in the config"


class Hold(StrEnum):
    """Why a folder removes nothing in this run."""

    NOT_FOUND = "not found"
    NO_FILES = "no files"  # Nothing it would accept, while documents from it are indexed.


@dataclass(frozen=True)
class FolderPlan:
    """What a sync of one folder will do, worked out before any content is read."""

    folder: SyncedFolder
    resolution: Resolution  # The files in it now, accepted or refused by the approval rules.
    new: tuple[SourceItem, ...]  # Accepted files that aren't indexed yet.
    gone: tuple[DocumentRecord, ...]  # Indexed, and their file no longer exists: to remove.
    not_accepted: tuple[tuple[DocumentRecord, str], ...]  # Indexed, there, refused now: kept.
    indexed: int  # How many indexed documents come from the folder.
    hold: Hold | None = None


def _nfc(path: Path) -> Path:
    return Path(unicodedata.normalize("NFC", str(path)))


def _resolved(path: Path) -> Path | None:
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return None


def outermost_folders(scope: ProjectScope) -> list[SyncedFolder]:
    """The project's synced folders, leaving out repeats and any folder inside another one, whose
    files the outer folder's walk already covers. Each file's link still comes from the most
    specific folder holding it."""
    resolved = [(folder, _resolved(folder.local)) for folder in scope.synced_folders]
    roots = [_nfc(root) for _, root in resolved if root is not None]
    kept: list[SyncedFolder] = []
    seen: set[Path] = set()
    for folder, root in resolved:
        if root is None:
            kept.append(folder)  # Planning reports it as not found.
            continue
        key = _nfc(root)
        if key in seen or any(key != other and key.is_relative_to(other) for other in roots):
            continue
        seen.add(key)
        kept.append(folder)
    return kept


def unlisted_documents(
    scope: ProjectScope, records: Sequence[DocumentRecord]
) -> list[DocumentRecord]:
    """The indexed documents synced from a folder that's no longer in the project's config.

    They have a SharePoint link, so a synced folder held them, and no folder in the config holds
    their file now, synced or local. A document of a folder still in the config is never one of
    them, even when that folder is missing because OneDrive is stopped, and neither is one indexed
    through `ingest` without a link. Each folder counts as written and as resolved, so a symlink
    or an unresolvable folder can't make its documents look unlisted.
    """
    folders = [*scope.local_roots, *(folder.local for folder in scope.synced_folders)]
    roots = {_nfc(path) for path in folders}
    roots |= {_nfc(path) for path in map(_resolved, folders) if path is not None}
    return [
        record
        for record in records
        if record.source_type == SOURCE_TYPE
        and record.web_url
        and not any(_nfc(Path(record.locator)).is_relative_to(root) for root in roots)
    ]


def former_folder(record: DocumentRecord) -> str:
    """The folder a document was indexed from: its path without the part it was shown with."""
    path = Path(record.locator)
    depth = len(Path(record.display_path).parts)
    if 0 < depth < len(path.parts) and _nfc(path).as_posix().endswith(record.display_path):
        return str(path.parents[depth - 1])
    return str(path.parent)


def plan_folder(
    folder: SyncedFolder, scope: ProjectScope, records: Sequence[DocumentRecord]
) -> FolderPlan:
    """Compare a folder's files with the project's indexed documents. Reads names and metadata
    only, like a dry run of `ingest`."""
    root = _resolved(folder.local)
    if root is None or not root.is_dir():
        return FolderPlan(folder, Resolution(), (), (), (), 0, Hold.NOT_FOUND)

    from_folder = [
        record for record in records if _nfc(Path(record.locator)).is_relative_to(_nfc(root))
    ]
    resolution = LocalConnector().resolve(str(root), scope)
    if not resolution.accepted and from_folder:
        return FolderPlan(folder, resolution, (), (), (), len(from_folder), Hold.NO_FILES)

    present = {item.source_key for item in resolution.accepted}
    known = {record.source_key for record in records}
    reasons = {refused.display_path: refused.reason for refused in resolution.refused}
    gone: list[DocumentRecord] = []
    not_accepted: list[tuple[DocumentRecord, str]] = []
    for record in from_folder:
        if record.source_key in present:
            continue
        if os.path.lexists(record.locator):
            reason = reasons.get(record.display_path, REASON_NOT_ACCEPTED)
            not_accepted.append((record, reason))
        else:
            gone.append(record)
    return FolderPlan(
        folder,
        resolution,
        new=tuple(item for item in resolution.accepted if item.source_key not in known),
        gone=tuple(gone),
        not_accepted=tuple(not_accepted),
        indexed=len(from_folder),
    )


def run_sync(
    plans: Sequence[FolderPlan],
    scope: ProjectScope,
    target: IndexTarget,
    project_tags: Sequence[str],
    report: Callable[[DocumentResult], None],
    on_folder: Callable[[FolderPlan], None] = lambda _plan: None,
) -> RunCounts:
    """Carry out the plans, recording one run in the manifest. on_folder is called as each folder
    starts, so its results can be shown under it."""
    connector = LocalConnector()

    def ingest(item: SourceItem) -> DocumentResult:
        # extra_tags None keeps the tags each document was given with --tag.
        return ingest_document(item, connector, scope, target, project_tags, extra_tags=None)

    def remove_from_index(record: DocumentRecord) -> DocumentResult:
        return _purge(scope.project_id, record, target.writer, target.manifest, REASON_GONE)

    def keep(record: DocumentRecord, reason: str) -> DocumentResult:
        return DocumentResult(
            Outcome.MISSING,
            record.display_path,
            record.document_id,
            record.chunk_count,
            reason=reason,
            previous_status=record.status,
        )

    def steps() -> Iterator[Callable[[], DocumentResult]]:
        for plan in plans:
            on_folder(plan)
            for item in plan.resolution.accepted:
                yield lambda item=item: ingest(item)
            for record in plan.gone:
                yield lambda record=record: remove_from_index(record)
            for record, reason in plan.not_accepted:
                yield lambda record=record, reason=reason: keep(record, reason)

    return recorded_run(target.manifest, scope.project_id, COMMAND, steps(), report)


def run_prune(
    project_id: str,
    records: Sequence[DocumentRecord],
    writer: IndexWriter,
    manifest: Manifest,
    report: Callable[[DocumentResult], None],
) -> RunCounts:
    """Remove documents from the index and the manifest, recording one run. Their files aren't
    touched. If it stops part way, the documents not yet removed are still listed, so running it
    again finishes the job."""
    steps = (
        lambda record=record: _purge(project_id, record, writer, manifest, REASON_UNLISTED)
        for record in records
    )
    return recorded_run(manifest, project_id, PRUNE_COMMAND, steps, report)


def _purge(
    project_id: str,
    record: DocumentRecord,
    writer: IndexWriter,
    manifest: Manifest,
    reason: str,
) -> DocumentResult:
    purge_document(project_id, record.document_id, writer, manifest)
    return DocumentResult(
        Outcome.REMOVED,
        record.display_path,
        record.document_id,
        record.chunk_count,
        reason=reason,
        previous_status=record.status,
    )
