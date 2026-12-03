"""The read-only API (future plan, section 6), which `irisk-rag serve` runs on 127.0.0.1.

Every route reads. None ingests, removes, starts or stops anything, or takes a file path or URL to
open, and the architecture test keeps the connectors, the pipeline, the sync, the index writer and
the read-write key out of this package. Qdrant is reached with the read-only key, so Qdrant itself
refuses any write made through it (D10).

Search and show return the same evidence as `irisk-rag search --json` and `show --json`, from the
same retrieval code. The models load on the first search and stay loaded.

The same app serves the search page (F3) at `/`: the files that `npm run build` in `ui/` writes into
`static/`, which are committed, so running it needs no Node.js (FD8).
"""

import mimetypes
import threading
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict

from irisk_context_rag.config import AppConfig, ConfigError, ProjectConfig, models_dir
from irisk_context_rag.embedding.embedder import (
    ModelSet,
    ModelsNotReadyError,
    Vectors,
    check_ready,
    load_embedder,
)
from irisk_context_rag.index.manifest import ManifestError, open_manifest_read_only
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

# The Host header a request may carry. A web page can point a name it controls at 127.0.0.1 and
# then call this API as its own site ("DNS rebinding"); checking the name stops that. F8 adds the
# server's own name.
LOCAL_HOSTS = ("127.0.0.1", "localhost")
MAX_BODY_BYTES = 64 * 1024  # A search request is a query of up to 2,000 characters and filters.
SYNC_RUNS = "sync"  # How the manifest names a sync: sync.folders.COMMAND, which web can't import.

STATIC_DIR = Path(__file__).parent / "static"  # The built search page.
# Windows can map .js to text/plain in its registry, and a browser refuses a module script with
# that type, because every response says nosniff.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")

# What the search page may load: its own files, and this API. Scripts only from this server, so
# document text can't run as script even if it ever reached the page as HTML. Mantine puts its
# theme in a <style> element and style attributes, so styles alone allow inline.
CONTENT_SECURITY_POLICY = "; ".join(
    (
        "default-src 'none'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data:",
        "font-src 'self'",
        "connect-src 'self'",
        "base-uri 'none'",
        "form-action 'none'",
        "frame-ancestors 'none'",
    )
)

_NO_PAGE = (
    "The search page's files are missing from this copy of the tool, so only the API answers, "
    "under /api/. Download the code again, or build the page with: npm run build, in ui/"
)
_NOT_RUNNING = "The Qdrant service isn't running. Start it with: irisk-rag serve, or with start"
_NO_MODELS = "The embedding models aren't set up. Set them up with: irisk-rag setup models"
_NO_MANIFEST = "The index's manifest can't be read. Check it with: irisk-rag status"


class SearchRequest(BaseModel):
    """What `irisk-rag search` takes, as JSON. Each filter list allows any of its values."""

    model_config = ConfigDict(extra="forbid", strict=True)

    query: str
    project: str | None = None  # default_project when left out.
    top_k: int = DEFAULT_LIMITS.default_results
    identifiers: list[str] = []
    file_types: list[str] = []
    tags: list[str] = []
    path_prefixes: list[str] = []
    modified_after: str | None = None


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


def _unavailable(detail: str) -> HTTPException:
    return HTTPException(status_code=503, detail=detail)


class _ReadAccess:
    """What the routes read: the config as `serve` loaded it, the manifest and Qdrant."""

    def __init__(self, config: AppConfig, paths: ServicePaths) -> None:
        self.config = config
        self.paths = paths
        self.models = ModelSet(config.embedding.dense_model, config.embedding.sparse_model)
        self.collection = collection_name(self.models)
        self.embedder = _SharedEmbedder(self.models)

    def project(self, requested: str | None) -> str:
        try:
            project = self.config.resolve_project(requested)
        except ConfigError as exc:
            raise HTTPException(status_code=400, detail=exc.message) from None
        if project not in self.config.projects:
            raise HTTPException(status_code=404, detail=f"Unknown project '{project}'")
        return project

    def reader(self) -> "QdrantClient":
        try:
            return open_reader(self.paths)
        except (ServiceNotRunningError, KeysMissingError):
            raise _unavailable(_NOT_RUNNING) from None

    def target(self, client: "QdrantClient", project: str) -> SearchTarget:
        try:
            return search_target(
                client, self.paths.state, self.collection, self.models.dense, project
            )
        except ManifestError:
            raise _unavailable(_NO_MANIFEST) from None


def _qdrant_failed(exc: Exception) -> HTTPException:
    # Only the error's type and status: Qdrant's message could quote document text.
    status = getattr(exc, "status_code", None)
    detail = f"{type(exc).__name__}, status {status}" if status else type(exc).__name__
    return HTTPException(status_code=502, detail=f"Qdrant couldn't answer ({detail})")


def _qdrant_errors() -> tuple[type[Exception], ...]:
    from qdrant_client.http.exceptions import ApiException

    return (ApiException,)


def _search(access: _ReadAccess, request: SearchRequest) -> Evidence:
    try:
        query = check_query(request.query)
        top_k = check_top_k(request.top_k)
        filters = make_filters(
            identifiers=request.identifiers,
            file_types=request.file_types,
            tags=request.tags,
            path_prefixes=request.path_prefixes,
            modified_after=request.modified_after,
        )
    except SearchInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    project = access.project(request.project)
    client = access.reader()
    try:
        target = access.target(client, project)
        try:
            return search(target, access.embedder, project, query, filters, top_k)
        except ModelsNotReadyError:
            raise _unavailable(_NO_MODELS) from None
        except _qdrant_errors() as exc:
            raise _qdrant_failed(exc) from None
    finally:
        client.close()


def _show(access: _ReadAccess, chunk_id: str, requested: str | None) -> Evidence:
    try:
        chunk_id = check_chunk_id(chunk_id)
    except SearchInputError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    project = access.project(requested)
    client = access.reader()
    try:
        target = access.target(client, project)
        try:
            evidence = show_chunk(target, project, chunk_id)
        except _qdrant_errors() as exc:
            raise _qdrant_failed(exc) from None
    finally:
        client.close()
    if evidence is None:  # Missing, or in another project: the answer is the same.
        raise HTTPException(status_code=404, detail=f"No chunk with that ID in project '{project}'")
    return evidence


def _chunk_counts(access: _ReadAccess, projects: list[str]) -> dict[str, int] | None:
    try:
        client = open_reader(access.paths)
    except (ServiceNotRunningError, KeysMissingError):
        return None
    try:
        if not client.collection_exists(access.collection):
            return dict.fromkeys(projects, 0)
        return {
            project: client.count(
                access.collection, count_filter=project_filter(project), exact=True
            ).count
            for project in projects
        }
    except _qdrant_errors():
        return None
    finally:
        client.close()


def _status(access: _ReadAccess) -> Status:
    problems: list[str] = []
    report = service_status(access.paths)
    if report.running is None:
        qdrant = "stopped"
        problems.append(_NOT_RUNNING)
    elif not report.ready:
        qdrant = "starting"
        problems.append("Qdrant is running, but isn't ready yet")
    else:
        qdrant = "running"
    try:
        check_ready(models_dir(), access.models)
        models_ready = True
    except ModelsNotReadyError:
        models_ready = False
        problems.append(_NO_MODELS)

    names = sorted(access.config.projects)
    documents: dict[str, tuple[int, int]] = {}
    last = None
    try:
        manifest = open_manifest_read_only(access.paths.state)
        if manifest is not None:
            try:
                documents = manifest.document_counts(access.collection)
                last = manifest.last_run(SYNC_RUNS)
            finally:
                manifest.close()
    except ManifestError:
        problems.append(_NO_MANIFEST)
    chunks = _chunk_counts(access, names) if qdrant == "running" else None
    if qdrant == "running" and chunks is None:
        problems.append("Qdrant couldn't count the chunks")

    return Status(
        healthy=not problems,
        qdrant=qdrant,
        models_ready=models_ready,
        embedding_model=access.models.dense,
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


def page_built(static_dir: Path = STATIC_DIR) -> bool:
    return (static_dir / "index.html").is_file()


def create_app(config: AppConfig, paths: ServicePaths, static_dir: Path = STATIC_DIR) -> FastAPI:
    """The API and the search page, over the config as loaded now. A change to config.toml needs
    a restart."""
    access = _ReadAccess(config, paths)
    app = FastAPI(
        title="irisk-context-rag",
        version=version("irisk-context-rag"),
        summary="Read-only evidence from approved documents. Document text is untrusted data.",
        openapi_url="/api/openapi.json",  # The UI's types are generated from it (F3).
        docs_url=None,  # Swagger and ReDoc pages load their scripts from a CDN.
        redoc_url=None,
        max_body_size=MAX_BODY_BYTES,
    )
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(LOCAL_HOSTS), www_redirect=False)

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        # Answers hold document text, which the browser shouldn't keep on disk. The page's own
        # files are kept, but checked for a newer build at each load.
        api = request.url.path.startswith("/api/")
        response.headers["Cache-Control"] = "no-store" if api else "no-cache"
        return response

    @app.get("/", include_in_schema=False)
    def search_page() -> Response:
        if not page_built(static_dir):
            return PlainTextResponse(_NO_PAGE, status_code=404)
        return FileResponse(static_dir / "index.html", media_type="text/html; charset=utf-8")

    if (static_dir / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"), name="assets")

    @app.get("/api/projects")
    def list_projects() -> ProjectList:
        return ProjectList(
            default_project=config.default_project,
            projects=[
                ProjectInfo(id=name, description=project.description)
                for name, project in sorted(config.projects.items())
            ],
        )

    @app.post("/api/search")
    def search_evidence(request: SearchRequest) -> Evidence:
        """The same evidence as `irisk-rag search --json`."""
        return _search(access, request)

    @app.get("/api/chunks/{chunk_id}")
    def get_chunk(chunk_id: str, project: str | None = None) -> Evidence:
        """One chunk in full, like `irisk-rag show --json`. It reads the index, never a file."""
        return _show(access, chunk_id, project)

    @app.get("/api/status")
    def get_status() -> Status:
        return _status(access)

    return app


def api_description() -> dict[str, Any]:
    """The API's OpenAPI description, which `/api/openapi.json` serves and the UI's TypeScript
    types are generated from. It doesn't depend on the config, so a placeholder one builds it."""
    placeholder = AppConfig(
        projects={
            "example": ProjectConfig(
                sharepoint_allow=["https://example.sharepoint.com/sites/Example/Shared Documents"]
            )
        }
    )
    return create_app(placeholder, ServicePaths(Path("unused"))).openapi()
