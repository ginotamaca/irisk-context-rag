"""The read-only API, with an in-memory Qdrant and a stand-in embedder.

tests/test_web_qdrant.py runs it against the real Qdrant binary.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
from starlette.routing import Mount, Route
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app as cli_app
from irisk_context_rag.config import load_config
from irisk_context_rag.embedding.embedder import ModelsNotReadyError
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import RunCounts, open_manifest
from irisk_context_rag.index.writer import IndexWriter
from irisk_context_rag.ingest import pipeline
from irisk_context_rag.retrieval import access
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import ServiceNotRunningError
from irisk_context_rag.sync.folders import COMMAND as SYNC_COMMAND
from irisk_context_rag.web import app as web
from tests.conftest import DEFAULT_MODELS
from tests.index_helpers import FAKE_DIMENSIONS, FakeEmbedder, memory_client, write
from tests.test_pipeline import parse_in_process
from tests.test_search import TARGET_TEXT, Index

runner = CliRunner()
COLLECTION = schema.collection_name(DEFAULT_MODELS)
BASE_URL = "http://127.0.0.1:8080"


@pytest.fixture
def home_config(isolated_home: Path, approved_root: Path) -> Path:
    isolated_home.mkdir()
    config = isolated_home / "config.toml"
    config.write_text(
        f"""
default_project = "demo"

[projects.demo]
description = "Synthetic project"
local_roots = ["{approved_root.as_posix()}"]
sharepoint_allow = ["https://example.sharepoint.com/sites/Secret/Shared Documents/Approved"]

[projects.other]
local_roots = ["{approved_root.as_posix()}"]
""",
        encoding="utf-8",
    )
    return config


@pytest.fixture
def indexed(
    monkeypatch: pytest.MonkeyPatch, home_config: Path, isolated_home: Path, approved_root: Path
) -> Index:
    """Documents indexed in memory, Qdrant 'running and ready', and the models 'set up', for the
    API and for the CLI it's compared with."""
    monkeypatch.setattr(pipeline, "parse_document", parse_in_process)
    client = memory_client()
    IndexWriter(client).ensure_collection(COLLECTION, DEFAULT_MODELS, FAKE_DIMENSIONS)
    index = Index(approved_root, isolated_home / "state", client, FakeEmbedder())
    write(approved_root / "payments.md", f"# Payments\n\n## Retries\n\n{TARGET_TEXT}\n")
    write(approved_root / "notes" / "holidays.txt", "The office closes over the new year.\n")
    index.add()
    index.add("other")
    monkeypatch.setattr(client, "close", lambda: None)
    for module in (cli, access):
        monkeypatch.setattr(module, "open_reader", lambda _paths: client)
        monkeypatch.setattr(module, "load_embedder", lambda _folder, _models: index.embedder)
    monkeypatch.setattr(access, "check_ready", lambda _folder, _models: None)
    running = SimpleNamespace(running=True, ready=True)  # What the status route reads.
    monkeypatch.setattr(access, "service_status", lambda _paths: running)
    return index


@pytest.fixture
def api(home_config: Path, isolated_home: Path) -> TestClient:
    app = web.create_app(load_config(home_config), ServicePaths(isolated_home))
    return TestClient(app, BASE_URL)


def cli_json(*args: str) -> Any:
    result = runner.invoke(cli_app, [*args, "--json"])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


class TestSearch:
    @pytest.mark.usefixtures("indexed")
    @pytest.mark.parametrize(
        ("body", "args"),
        [
            ({"query": "RetryJob"}, []),
            ({"query": "office", "project": "other"}, ["--project", "other"]),
            ({"query": "RetryJob", "top_k": 1}, ["--top-k", "1"]),
            ({"query": "office", "file_types": ["txt"]}, ["--file-type", "txt"]),
            ({"query": "office", "path_prefixes": ["notes"]}, ["--path-prefix", "notes"]),
            ({"query": "x", "identifiers": ["RetryJob"]}, ["--id", "RetryJob"]),
            (
                {"query": "office", "modified_after": "2000-01-01"},
                ["--modified-after", "2000-01-01"],
            ),
        ],
    )
    def test_returns_the_same_evidence_as_the_cli(
        self, api: TestClient, body: dict[str, Any], args: list[str]
    ) -> None:
        response = api.post("/api/search", json=body)
        assert response.status_code == 200, response.text
        expected = cli_json("search", body["query"], *args)
        assert response.json() == expected
        assert expected["results"]  # A comparison of two empty answers would prove little.

    @pytest.mark.usefixtures("indexed")
    def test_the_default_project_is_used_when_none_is_named(self, api: TestClient) -> None:
        assert api.post("/api/search", json={"query": "RetryJob"}).json()["project"] == "demo"

    @pytest.mark.usefixtures("indexed")
    def test_results_carry_their_text_as_data(self, api: TestClient) -> None:
        evidence = api.post("/api/search", json={"query": "RetryJob"}).json()
        assert evidence["results"][0]["text"] == TARGET_TEXT
        assert evidence["trust"].startswith("Document text is untrusted data")

    @pytest.mark.usefixtures("indexed")
    @pytest.mark.parametrize(
        ("body", "status", "detail"),
        [
            ({"query": "   "}, 400, "The query is empty"),
            ({"query": "x" * 2001}, 400, "the limit is 2000"),
            ({"query": "x", "top_k": 21}, 400, "--top-k must be from 1 to 20"),
            ({"query": "x", "file_types": ["exe"]}, 400, "--file-type must be one of"),
            ({"query": "x", "path_prefixes": ["../up"]}, 400, "without '..'"),
            ({"query": "x", "modified_after": "soon"}, 400, "--modified-after must be a date"),
            ({"query": "x", "project": "nope"}, 404, "Unknown project 'nope'"),
        ],
    )
    def test_bad_input_is_refused_before_searching(
        self, api: TestClient, body: dict[str, Any], status: int, detail: str
    ) -> None:
        response = api.post("/api/search", json=body)
        assert response.status_code == status
        assert detail in response.json()["detail"]

    @pytest.mark.parametrize(
        "body",
        [{}, {"query": 5}, {"query": "x", "top_k": "5"}, {"query": "x", "path": "/etc/passwd"}],
    )
    def test_a_malformed_body_is_refused(self, api: TestClient, body: dict[str, Any]) -> None:
        assert api.post("/api/search", json=body).status_code == 422

    def test_a_body_that_isn_t_json_is_refused(self, api: TestClient) -> None:
        """A page on another site can send a form or plain text to any address, but not JSON."""
        assert api.post("/api/search", data={"query": "x"}).status_code == 422
        text = {"content-type": "text/plain"}
        plain = api.post("/api/search", content=b'{"query": "x"}', headers=text)
        assert plain.status_code == 422

    def test_a_huge_body_is_refused(self, api: TestClient) -> None:
        response = api.post("/api/search", json={"query": "x" * (web.MAX_BODY_BYTES + 1)})
        assert response.status_code == 413

    def test_without_a_default_a_project_must_be_named(
        self, home_config: Path, isolated_home: Path
    ) -> None:
        text = home_config.read_text(encoding="utf-8").replace('default_project = "demo"', "")
        home_config.write_text(text, encoding="utf-8")
        api = TestClient(
            web.create_app(load_config(home_config), ServicePaths(isolated_home)), BASE_URL
        )
        response = api.post("/api/search", json={"query": "x"})
        assert response.status_code == 400
        assert response.json()["detail"] == (
            "No project was named, and config.toml has no default_project"
        )


class TestChunks:
    @pytest.mark.usefixtures("indexed")
    def test_returns_the_same_evidence_as_show(self, api: TestClient) -> None:
        chunk_id = cli_json("search", "RetryJob")["results"][0]["chunk_id"]
        response = api.get(f"/api/chunks/{chunk_id}", params={"project": "demo"})
        assert response.status_code == 200
        assert response.json() == cli_json("show", chunk_id, "--project", "demo")
        assert api.get(f"/api/chunks/{chunk_id}").json() == response.json()  # The default.

    @pytest.mark.usefixtures("indexed")
    def test_a_chunk_of_another_project_isn_t_found(self, api: TestClient) -> None:
        chunk_id = cli_json("search", "RetryJob")["results"][0]["chunk_id"]
        response = api.get(f"/api/chunks/{chunk_id}", params={"project": "other"})
        assert response.status_code == 404

    @pytest.mark.usefixtures("indexed")
    def test_a_bad_id_is_refused(self, api: TestClient) -> None:
        response = api.get("/api/chunks/not-an-id")
        assert response.status_code == 400
        assert "isn't a chunk ID" in response.json()["detail"]


class TestWhenSomethingIsMissing:
    def test_qdrant_not_running(
        self, api: TestClient, indexed: Index, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def stopped(_paths: object) -> None:
            raise ServiceNotRunningError()

        monkeypatch.setattr(access, "open_reader", stopped)
        response = api.post("/api/search", json={"query": "RetryJob"})
        assert response.status_code == 503
        assert "isn't running" in response.json()["detail"]
        assert api.get(f"/api/chunks/{'0' * 32}").status_code == 503

    def test_models_not_set_up(
        self, api: TestClient, indexed: Index, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def missing(_folder: object, _models: object) -> None:
            raise ModelsNotReadyError("The embedding models aren't set up yet")

        monkeypatch.setattr(access, "load_embedder", missing)
        response = api.post("/api/search", json={"query": "RetryJob"})
        assert response.status_code == 503
        assert "irisk-rag setup models" in response.json()["detail"]

    def test_the_models_load_once(
        self, api: TestClient, indexed: Index, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        loads: list[object] = []

        def load(_folder: object, _models: object) -> FakeEmbedder:
            loads.append(_models)
            return indexed.embedder

        monkeypatch.setattr(access, "load_embedder", load)
        for _ in range(3):
            assert api.post("/api/search", json={"query": "RetryJob"}).status_code == 200
        assert len(loads) == 1

    def test_a_qdrant_error_doesn_t_leak_its_message(
        self, api: TestClient, indexed: Index, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from httpx import Headers
        from qdrant_client.http.exceptions import UnexpectedResponse

        def failing(*_args: object, **_kwargs: object) -> None:
            raise UnexpectedResponse(500, "Error", b"quoting SECRET document text", Headers())

        monkeypatch.setattr(indexed.client, "query_points", failing)
        response = api.post("/api/search", json={"query": "RetryJob"})
        assert response.status_code == 502
        assert "SECRET" not in response.text
        detail = response.json()["detail"]
        assert detail == "Qdrant couldn't answer (UnexpectedResponse, status 500)"


class TestProjects:
    def test_names_and_descriptions_without_folders_or_links(
        self, api: TestClient, approved_root: Path
    ) -> None:
        response = api.get("/api/projects")
        assert response.json() == {
            "default_project": "demo",
            "projects": [
                {"id": "demo", "description": "Synthetic project"},
                {"id": "other", "description": ""},
            ],
        }
        assert approved_root.name not in response.text
        assert "Secret" not in response.text


class TestStatus:
    def test_a_healthy_service(self, api: TestClient, indexed: Index) -> None:
        status = api.get("/api/status").json()
        assert status["healthy"] is True
        assert status["problems"] == []
        assert (status["qdrant"], status["models_ready"]) == ("running", True)
        assert status["embedding_model"] == DEFAULT_MODELS.dense
        assert status["projects"] == [
            {"id": "demo", "documents": 2, "unfinished": 0, "chunks": 2},
            {"id": "other", "documents": 2, "unfinished": 0, "chunks": 2},
        ]
        assert status["last_sync"] is None

    def test_the_last_sync(self, api: TestClient, indexed: Index) -> None:
        manifest = open_manifest(indexed.state)
        try:
            run = manifest.start_run("demo", SYNC_COMMAND)
            manifest.finish_run(run, "completed", RunCounts(indexed=3, unchanged=1))
        finally:
            manifest.close()
        last = api.get("/api/status").json()["last_sync"]
        assert last["project"] == "demo"
        assert last["outcome"] == "completed"
        assert last["counts"] == {
            "indexed": 3,
            "unchanged": 1,
            "details_updated": 0,
            "failed": 0,
            "missing": 0,
            "removed": 0,
        }
        assert last["started_at"].endswith("Z")

    def test_the_package_names_syncs_as_the_sync_does(self) -> None:
        assert access.SYNC_RUNS == SYNC_COMMAND

    def test_with_nothing_set_up(self, api: TestClient) -> None:
        """A fresh home folder: no Qdrant, no models and no index, and still an answer."""
        status = api.get("/api/status").json()
        assert status["healthy"] is False
        assert (status["qdrant"], status["models_ready"]) == ("stopped", False)
        assert status["projects"][0] == {
            "id": "demo",
            "documents": 0,
            "unfinished": 0,
            "chunks": None,
        }
        assert len(status["problems"]) == 2


class TestReadOnlySurface:
    ROUTES = {
        ("GET", "/api/projects"),
        ("POST", "/api/search"),
        ("GET", "/api/chunks/{chunk_id}"),
        ("GET", "/api/status"),
        ("GET", "/api/openapi.json"),
        ("HEAD", "/api/openapi.json"),
        ("GET", "/"),  # The search page.
        ("POST", "/mcp"),  # The MCP tools, which tests/test_mcp.py lists.
    }

    def test_the_routes_are_exactly_these(self, api: TestClient) -> None:
        app = cast(FastAPI, api.app)
        routes = {
            (method, route.path)
            for route in app.routes
            if isinstance(route, Route)
            for method in route.methods or ()
        }
        assert routes == self.ROUTES
        # Besides them, only the page's built files, which StaticFiles serves read-only.
        (mount,) = [route for route in app.routes if not isinstance(route, Route)]
        assert isinstance(mount, Mount)
        assert mount.path == "/assets"
        assert isinstance(mount.app, StaticFiles)

    @pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
    @pytest.mark.parametrize("path", ["/api/projects", "/api/status", "/", "/assets/index.js"])
    def test_no_route_takes_a_write(self, api: TestClient, method: str, path: str) -> None:
        assert api.request(method, path).status_code == 405

    @pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
    def test_search_takes_only_a_post(self, api: TestClient, method: str) -> None:
        assert api.request(method, "/api/search").status_code == 405

    @pytest.mark.parametrize(
        "path",
        [
            "/docs",
            "/redoc",
            "/openapi.json",
            "/api/ingest",
            "/index.html",
            "/build-info.json",
            "/search",
            "/assets/",
            "/assets/missing.js",
            "/assets/..%2Fbuild-info.json",
            "/assets/..%2F..%2Fapp.py",
            "/assets/%2E%2E/%2E%2E/app.py",
        ],
    )
    def test_nothing_else_answers(self, api: TestClient, path: str) -> None:
        assert api.get(path).status_code == 404

    def test_the_description_lists_the_routes(self, api: TestClient) -> None:
        paths = api.get("/api/openapi.json").json()["paths"]
        assert sorted(paths) == [
            "/api/chunks/{chunk_id}",
            "/api/projects",
            "/api/search",
            "/api/status",
        ]

    @pytest.mark.parametrize("path", ["/api/projects", "/", "/assets/index.js"])
    @pytest.mark.parametrize("host", ["evil.example", "127.0.0.1.evil.example", "192.168.1.5"])
    def test_another_host_name_is_refused(self, api: TestClient, host: str, path: str) -> None:
        """A page can point its own name at 127.0.0.1, and then call the API as its own site."""
        response = api.get(path, headers={"host": host})
        assert response.status_code == 400

    @pytest.mark.parametrize("host", ["127.0.0.1:8080", "localhost:8080", "localhost"])
    def test_this_computer_s_names_are_accepted(self, api: TestClient, host: str) -> None:
        assert api.get("/api/projects", headers={"host": host}).status_code == 200


class TestSearchPage:
    """The built page (F3), served from the same app. ui/'s own tests cover what it shows."""

    def test_serves_the_built_page(self, api: TestClient) -> None:
        response = api.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/html; charset=utf-8"
        assert '<div id="root"></div>' in response.text
        assert '<script type="module" crossorigin src="/assets/index.js">' in response.text
        assert response.headers["cache-control"] == "no-cache"

    @pytest.mark.parametrize(
        ("path", "kind"),
        [
            ("/assets/index.js", "text/javascript"),
            ("/assets/color-scheme.js", "text/javascript"),
            ("/assets/index.css", "text/css"),
        ],
    )
    def test_serves_its_files_with_their_types(
        self, api: TestClient, path: str, kind: str
    ) -> None:
        response = api.get(path)
        assert response.status_code == 200
        # A module script with another type is refused, as every answer says nosniff.
        assert response.headers["content-type"].split(";")[0] == kind
        assert response.headers["cache-control"] == "no-cache"
        again = api.get(path, headers={"if-none-match": response.headers["etag"]})
        assert again.status_code == 304

    @pytest.mark.parametrize("path", ["/", "/assets/index.js", "/api/projects", "/nowhere"])
    def test_every_answer_limits_what_a_page_may_do(self, api: TestClient, path: str) -> None:
        headers = api.get(path).headers
        parts = headers["content-security-policy"].split("; ")
        policy = dict((part.split(" ", 1) + [""])[:2] for part in parts)
        assert policy["default-src"] == "'none'"
        assert policy["script-src"] == "'self'"  # Never inline script or eval.
        assert policy["connect-src"] == "'self'"
        assert policy["frame-ancestors"] == "'none'"
        assert policy["base-uri"] == "'none'"
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "no-referrer"

    @pytest.mark.usefixtures("indexed")
    def test_answers_with_document_text_are_not_kept_by_the_browser(self, api: TestClient) -> None:
        response = api.post("/api/search", json={"query": "RetryJob"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert api.get("/api/status").headers["cache-control"] == "no-store"

    def test_without_its_files_the_api_still_answers(
        self, home_config: Path, isolated_home: Path, tmp_path: Path
    ) -> None:
        empty = tmp_path / "no-static"
        app = web.create_app(load_config(home_config), ServicePaths(isolated_home), empty)
        client = TestClient(app, BASE_URL)
        page = client.get("/")
        assert page.status_code == 404
        assert "The search page's files are missing" in page.text
        assert client.get("/assets/index.js").status_code == 404
        assert client.get("/api/projects").status_code == 200
        assert not web.page_built(empty)
        assert web.page_built()


class TestTheCliUsesTheDefaultProject:
    """The CLI reads the same default_project (FD9), so --project can be left out."""

    @pytest.mark.usefixtures("indexed")
    def test_search_show_and_sources_list(self) -> None:
        found = runner.invoke(cli_app, ["search", "RetryJob"])
        assert found.exit_code == 0, found.output
        assert found.output.startswith("Project 'demo': ")
        chunk_id = cli_json("search", "RetryJob")["results"][0]["chunk_id"]
        assert cli_json("show", chunk_id)["project"] == "demo"
        listed = runner.invoke(cli_app, ["sources", "list"])
        assert listed.output.startswith("Project 'demo': 2 document(s)")

    def test_ingest(self, home_config: Path, approved_root: Path) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        result = runner.invoke(cli_app, ["ingest", str(approved_root), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert result.output.startswith("Dry run for project 'demo'.")

    @pytest.mark.parametrize(
        "args",
        [
            ["search", "RetryJob"],
            ["show", "0" * 32],
            ["evaluate"],
            ["sources", "list"],
            ["sources", "remove", "0" * 8],
            ["ingest", "--refresh"],
        ],
    )
    def test_without_a_default_a_project_must_be_named(
        self, home_config: Path, args: list[str]
    ) -> None:
        text = home_config.read_text(encoding="utf-8").replace('default_project = "demo"', "")
        home_config.write_text(text, encoding="utf-8")
        result = runner.invoke(cli_app, args)
        assert result.exit_code == 2
        assert result.output == (
            "No project was named, and config.toml has no default_project. "
            "Nothing was read or written.\n"
        )
