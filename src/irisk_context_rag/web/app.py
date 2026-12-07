"""The read-only API (future plan, section 6), which `irisk-rag serve` runs on 127.0.0.1.

Every route reads. None ingests, removes, starts or stops anything, or takes a file path or URL to
open, and the architecture test keeps the connectors, the pipeline, the sync, the index writer and
the read-write key out of this package. Qdrant is reached with the read-only key, so Qdrant itself
refuses any write made through it (D10).

Search and show return the same evidence as `irisk-rag search --json` and `show --json`, from the
same retrieval code. The models load on the first search and stay loaded.

The same app serves the search page (F3) at `/`: the files that `npm run build` in `ui/` writes into
`static/`, which are committed, so running it needs no Node.js (FD8), and the MCP tools (F4) at
`/mcp`, for agents, over the same reads.
"""

import mimetypes
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.routing import Route

from irisk_context_rag.config import AppConfig, ProjectConfig
from irisk_context_rag.mcp_server.server import HTTP_PATH, http_endpoint
from irisk_context_rag.retrieval.access import (
    FolderList,
    ProjectList,
    ReadAccess,
    ReadError,
    Status,
)
from irisk_context_rag.retrieval.evidence import DEFAULT_LIMITS, Evidence
from irisk_context_rag.service.paths import ServicePaths

# The Host header a request may carry. A web page can point a name it controls at 127.0.0.1 and
# then call this API as its own site ("DNS rebinding"); checking the name stops that. F8 adds the
# server's own name.
LOCAL_HOSTS = ("127.0.0.1", "localhost")
MAX_BODY_BYTES = 64 * 1024  # A search request is a query of up to 2,000 characters and filters.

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


# The HTTP status for each kind of read error.
_STATUS_CODES = {"input": 400, "not_found": 404, "unavailable": 503, "qdrant": 502}


def _answer[T](read: Callable[[], T]) -> T:
    """The read's answer, or its error as an HTTP error with the same message."""
    try:
        return read()
    except ReadError as exc:
        raise HTTPException(status_code=_STATUS_CODES[exc.kind], detail=exc.message) from None


def page_built(static_dir: Path = STATIC_DIR) -> bool:
    return (static_dir / "index.html").is_file()


def create_app(config: AppConfig, paths: ServicePaths, static_dir: Path = STATIC_DIR) -> FastAPI:
    """The API, the search page and the MCP tools, over the config as loaded now. A change to
    config.toml needs a restart."""
    access = ReadAccess(config, paths)  # One for the API and MCP, so the models load once.
    mcp = http_endpoint(access, LOCAL_HOSTS, MAX_BODY_BYTES)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        async with mcp.running():
            yield

    app = FastAPI(
        title="irisk-context-rag",
        version=version("irisk-context-rag"),
        summary="Read-only evidence from approved documents. Document text is untrusted data.",
        openapi_url="/api/openapi.json",  # The UI's types are generated from it (F3).
        docs_url=None,  # Swagger and ReDoc pages load their scripts from a CDN.
        redoc_url=None,
        max_body_size=MAX_BODY_BYTES,
        lifespan=lifespan,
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
        path = request.url.path
        answers = path.startswith("/api/") or path == HTTP_PATH
        response.headers["Cache-Control"] = "no-store" if answers else "no-cache"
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
        return access.projects()

    @app.get("/api/folders")
    def list_folders(project: str | None = None) -> FolderList:
        """The folders of a project's indexed documents, for the search page's folder filter: a
        search covers one with path_prefixes. SharePoint addresses, never local paths."""
        return _answer(lambda: access.folders(project))

    @app.post("/api/search")
    def search_evidence(request: SearchRequest) -> Evidence:
        """The same evidence as `irisk-rag search --json`."""
        return _answer(
            lambda: access.search(
                request.query,
                request.project,
                request.top_k,
                identifiers=request.identifiers,
                file_types=request.file_types,
                tags=request.tags,
                path_prefixes=request.path_prefixes,
                modified_after=request.modified_after,
            )
        )

    @app.get("/api/chunks/{chunk_id}")
    def get_chunk(chunk_id: str, project: str | None = None) -> Evidence:
        """One chunk in full, like `irisk-rag show --json`. It reads the index, never a file."""
        return _answer(lambda: access.show(chunk_id, project))

    @app.get("/api/status")
    def get_status() -> Status:
        return access.status()

    # MCP's Streamable HTTP takes only POST: version 2026-07-28 has no GET stream and no session
    # to DELETE, so those get 405, as it asks. Kept out of the API's description, which the UI's
    # types come from.
    app.router.routes.append(
        Route(HTTP_PATH, endpoint=mcp.app, methods=["POST"], include_in_schema=False)
    )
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
