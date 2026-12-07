"""What the API (F2) and the MCP tools (F4) read, in one place, so they answer the same way.

Every function here reads: the config as loaded, the manifest opened read-only, and Qdrant through
the read-only key, which Qdrant refuses for any write (D10). Nothing ingests, removes, starts or
stops anything, or opens a file or URL a caller names. A read that can't be answered raises
ReadError, whose message is safe to show: it never quotes document text or Qdrant's own message.
"""

import threading
import unicodedata
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Literal
from urllib.parse import unquote, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict

from irisk_context_rag.config import AppConfig, ConfigError, models_dir
from irisk_context_rag.embedding.embedder import (
    ModelSet,
    ModelsNotReadyError,
    Vectors,
    check_ready,
    load_embedder,
)
from irisk_context_rag.index.manifest import (
    DocumentRecord,
    ManifestError,
    open_manifest_read_only,
)
from irisk_context_rag.index.reader import open_reader
from irisk_context_rag.index.schema import collection_name
from irisk_context_rag.retrieval.evidence import DEFAULT_LIMITS, Evidence
from irisk_context_rag.retrieval.search import (
    QueryEmbedder,
    SearchInputError,
    SearchTarget,
    check_chunk_id,
    check_query,
    check_top_k,
    make_filters,
    project_filter,
    search,
    search_target,
    show_chunk,
)
from irisk_context_rag.service.keys import KeysMissingError
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import ServiceNotRunningError, service_status

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

SYNC_RUNS = "sync"  # How the manifest names a sync: sync.folders.COMMAND, which this can't import.
DEFAULT_SOURCES = 50  # Documents in one page of list_sources.
MAX_SOURCES = 200

NOT_RUNNING = "The Qdrant service isn't running. Start it with: irisk-rag serve, or with start"
NO_MODELS = "The embedding models aren't set up. Set them up with: irisk-rag setup models"
NO_MANIFEST = "The index's manifest can't be read. Check it with: irisk-rag status"

# input: the request can't be used. not_found: no such project or chunk. unavailable: Qdrant, the
# models or the manifest aren't ready. qdrant: Qdrant answered with an error.
ErrorKind = Literal["input", "not_found", "unavailable", "qdrant"]


class ReadError(Exception):
    """A read that can't be answered, and why. The message is safe to show to anyone."""

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind
        self.message = message


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProjectInfo(_Model):
    id: str
    description: str


class ProjectList(_Model):
    """The configured projects, without their folders, links or allowlists."""

    default_project: str | None
    projects: list[ProjectInfo]


class ProjectCounts(_Model):
    id: str
    documents: int
    unfinished: int  # Documents a run didn't finish indexing.
    chunks: int | None  # None while Qdrant isn't running.


class SyncCounts(_Model):
    indexed: int
    unchanged: int
    details_updated: int
    failed: int
    missing: int
    removed: int


class LastSync(_Model):
    project: str
    started_at: str
    finished_at: str | None
    outcome: str | None  # None if the run stopped without recording how it ended.
    counts: SyncCounts


class Status(_Model):
    healthy: bool  # Qdrant ready, the models set up and the manifest readable.
    qdrant: Literal["running", "starting", "stopped"]
    models_ready: bool
    embedding_model: str
    projects: list[ProjectCounts]
    last_sync: LastSync | None
    problems: list[str]


class SourceInfo(_Model):
    """One indexed document, with its path and link as search results show them."""

    document_id: str
    type: str  # "local", which includes the files of synced folders (FD12).
    path: str
    url: str | None  # Its SharePoint link, for a file in a synced folder.
    file_type: str  # md, txt, pdf or docx, as search's file_types filter takes them.
    version: str  # "sha256:" and the content hash, as in a search result's source.
    modified_at: str
    indexed_at: str | None
    chunks: int
    tags: list[str]
    complete: bool  # False if a run didn't finish indexing it.


class SourceList(_Model):
    """One page of a project's indexed documents, in path order."""

    project: str
    total: int
    offset: int
    sources: list[SourceInfo]
    next_offset: int | None  # Where the next page starts, or None after the last one.


class FolderLocation(_Model):
    """An approved folder that holds indexed documents. Paths are stored relative to it, so a
    search can pick one of its subfolders but not the approved folder itself."""

    url: str | None  # Its address in SharePoint, or None for documents without a SharePoint link.
    documents: int


class FolderInfo(_Model):
    """A folder of indexed documents, which a search covers with path_prefixes=[path]."""

    path: str  # Relative to its approved folder, with "/", as path_prefixes takes it.
    documents: int  # The documents such a search covers, in this folder and its subfolders.
    location: int | None  # Its approved folder, in locations, or None if more than one holds it.
    url: str | None  # The folder in SharePoint, when one SharePoint location holds it.


class FolderList(_Model):
    """A project's folders, for the search page's folder filter. Local paths are left out."""

    project: str
    locations: list[FolderLocation]  # SharePoint folders in address order, then the others.
    folders: list[FolderInfo]  # In path order, each folder before its subfolders.


def sharepoint_parts(web_url: str | None, parts: Sequence[str]) -> tuple[str, list[str]] | None:
    """Where a document's SharePoint link puts its approved folder: that folder's address, and
    the link's segments, still encoded, for each part of the document's path.

    The sync builds a link from its synced folder's address and the file's path in that folder,
    one encoded segment per part (`sharepoint_link` in connectors/local.py), and the path that
    search filters on is the same file's path in its approved folder. A link whose last segments
    aren't that path isn't used.
    """
    if not web_url or not parts:
        return None
    link = urlsplit(web_url)
    segments = link.path.split("/")[1:]
    if link.scheme != "https" or not link.hostname or len(segments) <= len(parts):
        return None
    tail = segments[-len(parts) :]
    if [unicodedata.normalize("NFC", unquote(segment)) for segment in tail] != list(parts):
        return None
    base = "/" + "/".join(segments[: -len(parts)])
    return urlunsplit(("https", link.netloc, base, "", "")), tail


@dataclass
class _Folder:
    documents: int = 0
    links: dict[str | None, str | None] = field(default_factory=dict)  # Location: folder URL.


def folder_list(project: str, records: Sequence[DocumentRecord]) -> FolderList:
    """The folders that hold a project's documents, grouped by approved folder."""
    counts: dict[str | None, int] = {}
    folders: dict[str, _Folder] = {}
    for record in records:
        parts = [part for part in record.display_path.split("/") if part]
        linked = sharepoint_parts(record.web_url, parts)
        location = linked[0] if linked else None
        counts[location] = counts.get(location, 0) + 1
        for depth in range(1, len(parts)):  # Every folder above the file.
            folder = folders.setdefault("/".join(parts[:depth]), _Folder())
            folder.documents += 1
            folder.links[location] = (
                f"{location}/{'/'.join(linked[1][:depth])}" if linked and location else None
            )

    sharepoint = sorted((url for url in counts if url), key=str.casefold)
    order: list[str | None] = [*sharepoint, None] if None in counts else [*sharepoint]
    position = {url: number for number, url in enumerate(order)}

    def info(path: str, folder: _Folder) -> FolderInfo:
        # A path in two approved folders matches in both, so it belongs to neither.
        (location, url), *others = folder.links.items()
        if others:
            return FolderInfo(path=path, documents=folder.documents, location=None, url=None)
        return FolderInfo(
            path=path, documents=folder.documents, location=position[location], url=url
        )

    return FolderList(
        project=project,
        locations=[FolderLocation(url=url, documents=counts[url]) for url in order],
        folders=[
            info(path, folders[path])
            for path in sorted(folders, key=lambda path: [p.casefold() for p in path.split("/")])
        ],
    )


class _SharedEmbedder:
    """The models, loaded on first use and kept, embedding one query at a time."""

    def __init__(self, models: ModelSet) -> None:
        self._models = models
        self._lock = threading.Lock()
        self._loaded: QueryEmbedder | None = None

    def embed_query(self, text: str) -> Vectors:
        with self._lock:
            if self._loaded is None:
                self._loaded = load_embedder(models_dir(), self._models)
            return self._loaded.embed_query(text)


def _qdrant_failed(exc: Exception) -> ReadError:
    # Only the error's type and status: Qdrant's message could quote document text.
    status = getattr(exc, "status_code", None)
    detail = f"{type(exc).__name__}, status {status}" if status else type(exc).__name__
    return ReadError("qdrant", f"Qdrant couldn't answer ({detail})")


def _qdrant_errors() -> tuple[type[Exception], ...]:
    from qdrant_client.http.exceptions import ApiException

    return (ApiException,)


class ReadAccess:
    """The config as loaded, the manifest and Qdrant, read the same way for the API and MCP. The
    models load on the first search and stay loaded. A change to config.toml needs a restart."""

    def __init__(self, config: AppConfig, paths: ServicePaths) -> None:
        self.config = config
        self.paths = paths
        self.models = ModelSet(config.embedding.dense_model, config.embedding.sparse_model)
        self.collection = collection_name(self.models)
        self.embedder = _SharedEmbedder(self.models)

    def project(self, requested: str | None) -> str:
        """The project named, or default_project. Only configured projects are read."""
        try:
            project = self.config.resolve_project(requested)
        except ConfigError as exc:
            raise ReadError("input", exc.message) from None
        if project not in self.config.projects:
            raise ReadError("not_found", f"Unknown project '{project}'")
        return project

    def _reader(self) -> "QdrantClient":
        try:
            return open_reader(self.paths)
        except (ServiceNotRunningError, KeysMissingError):
            raise ReadError("unavailable", NOT_RUNNING) from None

    def _target(self, client: "QdrantClient", project: str) -> SearchTarget:
        try:
            return search_target(
                client, self.paths.state, self.collection, self.models.dense, project
            )
        except ManifestError:
            raise ReadError("unavailable", NO_MANIFEST) from None

    def projects(self) -> ProjectList:
        return ProjectList(
            default_project=self.config.default_project,
            projects=[
                ProjectInfo(id=name, description=project.description)
                for name, project in sorted(self.config.projects.items())
            ],
        )

    def search(
        self,
        query: str,
        project: str | None = None,
        top_k: int = DEFAULT_LIMITS.default_results,
        *,
        identifiers: Sequence[str] = (),
        file_types: Sequence[str] = (),
        tags: Sequence[str] = (),
        path_prefixes: Sequence[str] = (),
        modified_after: str | None = None,
    ) -> Evidence:
        """The same evidence as `irisk-rag search --json`."""
        try:
            query = check_query(query)
            top_k = check_top_k(top_k)
            filters = make_filters(
                identifiers=identifiers,
                file_types=file_types,
                tags=tags,
                path_prefixes=path_prefixes,
                modified_after=modified_after,
            )
        except SearchInputError as exc:
            raise ReadError("input", str(exc)) from None
        project = self.project(project)
        client = self._reader()
        try:
            target = self._target(client, project)
            try:
                return search(target, self.embedder, project, query, filters, top_k)
            except ModelsNotReadyError:
                raise ReadError("unavailable", NO_MODELS) from None
            except _qdrant_errors() as exc:
                raise _qdrant_failed(exc) from None
        finally:
            client.close()

    def show(self, chunk_id: str, project: str | None = None) -> Evidence:
        """One chunk in full, like `irisk-rag show --json`. It reads the index, never a file."""
        try:
            chunk_id = check_chunk_id(chunk_id)
        except SearchInputError as exc:
            raise ReadError("input", str(exc)) from None
        project = self.project(project)
        client = self._reader()
        try:
            target = self._target(client, project)
            try:
                evidence = show_chunk(target, project, chunk_id)
            except _qdrant_errors() as exc:
                raise _qdrant_failed(exc) from None
        finally:
            client.close()
        if evidence is None:  # Missing, or in another project: the answer is the same.
            raise ReadError("not_found", f"No chunk with that ID in project '{project}'")
        return evidence

    def sources(
        self, project: str | None = None, offset: int = 0, limit: int = DEFAULT_SOURCES
    ) -> SourceList:
        """A page of the project's indexed documents, like `irisk-rag sources list`. It reads
        only the manifest, so it works while Qdrant is stopped."""
        if offset < 0:
            raise ReadError("input", "offset can't be negative")
        if not 1 <= limit <= MAX_SOURCES:
            raise ReadError("input", f"limit must be from 1 to {MAX_SOURCES}")
        project = self.project(project)
        records = self._documents(project)
        page = records[offset : offset + limit]
        end = offset + len(page)
        return SourceList(
            project=project,
            total=len(records),
            offset=offset,
            sources=[
                SourceInfo(
                    document_id=record.document_id,
                    type=record.source_type,
                    path=record.display_path,
                    url=record.web_url,
                    file_type=record.file_type.removeprefix("."),
                    version=f"sha256:{record.content_sha256}",
                    modified_at=record.modified_at,
                    indexed_at=record.indexed_at,
                    chunks=record.chunk_count,
                    tags=list(record.tags),
                    complete=record.complete,
                )
                for record in page
            ],
            next_offset=end if end < len(records) else None,
        )

    def folders(self, project: str | None = None) -> FolderList:
        """The folders of the project's indexed documents, and where each is in SharePoint. It
        reads only the manifest, so it works while Qdrant is stopped."""
        project = self.project(project)
        return folder_list(project, self._documents(project))

    def _documents(self, project: str) -> list[DocumentRecord]:
        try:
            manifest = open_manifest_read_only(self.paths.state)
            if manifest is None:
                return []
            try:
                return manifest.documents(self.collection, project)
            finally:
                manifest.close()
        except ManifestError:
            raise ReadError("unavailable", NO_MANIFEST) from None

    def _chunk_counts(self, projects: list[str]) -> dict[str, int] | None:
        try:
            client = open_reader(self.paths)
        except (ServiceNotRunningError, KeysMissingError):
            return None
        try:
            if not client.collection_exists(self.collection):
                return dict.fromkeys(projects, 0)
            return {
                project: client.count(
                    self.collection, count_filter=project_filter(project), exact=True
                ).count
                for project in projects
            }
        except _qdrant_errors():
            return None
        finally:
            client.close()

    def status(self) -> Status:
        problems: list[str] = []
        report = service_status(self.paths)
        if report.running is None:
            qdrant = "stopped"
            problems.append(NOT_RUNNING)
        elif not report.ready:
            qdrant = "starting"
            problems.append("Qdrant is running, but isn't ready yet")
        else:
            qdrant = "running"
        try:
            check_ready(models_dir(), self.models)
            models_ready = True
        except ModelsNotReadyError:
            models_ready = False
            problems.append(NO_MODELS)

        names = sorted(self.config.projects)
        documents: dict[str, tuple[int, int]] = {}
        last = None
        try:
            manifest = open_manifest_read_only(self.paths.state)
            if manifest is not None:
                try:
                    documents = manifest.document_counts(self.collection)
                    last = manifest.last_run(SYNC_RUNS)
                finally:
                    manifest.close()
        except ManifestError:
            problems.append(NO_MANIFEST)
        chunks = self._chunk_counts(names) if qdrant == "running" else None
        if qdrant == "running" and chunks is None:
            problems.append("Qdrant couldn't count the chunks")

        return Status(
            healthy=not problems,
            qdrant=qdrant,
            models_ready=models_ready,
            embedding_model=self.models.dense,
            projects=[
                ProjectCounts(
                    id=name,
                    documents=documents.get(name, (0, 0))[0],
                    unfinished=documents.get(name, (0, 0))[1],
                    chunks=None if chunks is None else chunks.get(name, 0),
                )
                for name in names
            ],
            last_sync=None
            if last is None
            else LastSync(
                project=last.project_id,
                started_at=last.started_at,
                finished_at=last.finished_at,
                outcome=last.outcome,
                counts=SyncCounts(**asdict(last.counts)),
            ),
            problems=problems,
        )
