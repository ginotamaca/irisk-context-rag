"""scripts/mcp_check.py: the MCP check that stands in for an agent's client, for a Mac where the
organisation's Copilot policy turns MCP servers off. With the in-memory index of tests/test_web.py,
and the real `irisk-rag mcp` command where Qdrant is stopped.
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import anyio
import httpx2
import pytest
from mcp.client.streamable_http import streamable_http_client
from mcp.server import MCPServer

from irisk_context_rag.config import load_config
from irisk_context_rag.mcp_server.server import create_server
from irisk_context_rag.retrieval import search as retrieval
from irisk_context_rag.retrieval.access import ReadAccess
from irisk_context_rag.retrieval.evidence import EvidenceLimits
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.web import app as web
from tests.conftest import REPO_ROOT, free_ports
from tests.index_helpers import write
from tests.test_mcp import lifespan_of
from tests.test_search import TARGET_TEXT, Index
from tests.test_web import BASE_URL
from tests.test_web import home_config as home_config  # noqa: F401 (fixtures)
from tests.test_web import indexed as indexed  # noqa: F401


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "mcp_check", REPO_ROOT / "scripts" / "mcp_check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["mcp_check"] = module
    spec.loader.exec_module(module)
    return module


mcp_check = _load_script()
LINK = "https://example.sharepoint.com/sites/Demo/Shared%20Documents/Approved"


@pytest.fixture
def server(home_config: Path, isolated_home: Path) -> MCPServer:
    return create_server(ReadAccess(load_config(home_config), ServicePaths(isolated_home)))


def in_process(question: str, home_config: Path, isolated_home: Path, server: MCPServer) -> Any:
    """The check with the server in this process, as stdio, and the web app's /mcp, as HTTP."""
    app = web.create_app(load_config(home_config), ServicePaths(isolated_home))

    async def run() -> Any:
        async with lifespan_of(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url=BASE_URL
            ) as http:
                transport = streamable_http_client(f"{BASE_URL}/mcp", http_client=http)
                return await mcp_check.check(question, server, transport, "the app")

    return anyio.run(run)


def nowhere() -> str:
    """An address where nothing answers, as when serve isn't running."""
    (port,) = free_ports(1)
    return mcp_check.http_url(port)


def result(citation: str, path: str, url: str | None) -> dict[str, Any]:
    return {"citation": citation, "source": {"path": path, "url": url}}


class TestWhileServeRuns:
    @pytest.mark.usefixtures("indexed")
    def test_stdio_and_http_give_the_same_results(
        self, home_config: Path, isolated_home: Path, server: MCPServer
    ) -> None:
        report = in_process("RetryJob", home_config, isolated_home, server)
        text = report.text()
        assert (
            "Tools: search_evidence, get_chunk, list_projects, list_sources, service_status" in text
        )
        assert "Projects: 2; a default: yes" in text
        assert "Service: healthy yes; Qdrant running;" in text
        assert "Search: 2 results; citations E1, E2; file types: md 1, txt 1" in text
        assert "get_chunk: no passage was cut, so it wasn't needed." in text
        assert (
            "HTTP at the app: protocol 2026-07-28; 5 tools; the same results as stdio: yes" in text
        )
        # The synthetic folder isn't synced, so its results have no SharePoint link to check.
        assert report.problems == [
            "no .md, .txt or .docx result with a SharePoint link, to check ?web=1"
        ]

    @pytest.mark.usefixtures("indexed")
    def test_it_prints_no_document_text(
        self, home_config: Path, isolated_home: Path, server: MCPServer
    ) -> None:
        text = in_process("RetryJob", home_config, isolated_home, server).text()
        assert TARGET_TEXT not in text
        assert "Retries" not in text  # The passage's section.

    def test_a_cut_passage_comes_back_whole(
        self,
        indexed: Index,
        monkeypatch: pytest.MonkeyPatch,
        home_config: Path,
        isolated_home: Path,
        server: MCPServer,
    ) -> None:
        real = retrieval.SearchTarget  # As tests/test_search_cli.py does, but for search only.
        monkeypatch.setattr(
            retrieval,
            "SearchTarget",
            lambda *args: real(*args, EvidenceLimits(result_chars=200)),
        )
        write(indexed.root / "long.md", "# Long\n\n" + "word " * 100 + "\n")
        indexed.add()
        text = in_process("word", home_config, isolated_home, server).text()
        assert "get_chunk: E1 was cut, and came back whole: yes" in text

    @pytest.mark.usefixtures("indexed")
    def test_without_serve_http_is_a_problem(self, server: MCPServer) -> None:
        url = nowhere()
        report = anyio.run(mcp_check.check, "RetryJob", server, url, url)
        assert report.problems[-1] == (f"no answer over HTTP at {url}: is serve running?")


class TestLinks:
    def check(self, *results: dict[str, Any], viewer: tuple[dict[str, Any], ...] = ()) -> Any:
        report = mcp_check.Report()
        mcp_check.check_links(results, viewer, report)
        return report

    def test_web_1_only_on_md_txt_and_docx(self) -> None:
        report = self.check(
            result("E1", "Specs/Design.pdf", f"{LINK}/Specs/Design.pdf"),
            result("E2", "Notes/Plan.MD", f"{LINK}/Notes/Plan.MD?web=1"),
            result("E3", "Notes/Log.txt", f"{LINK}/Notes/Log.txt?web=1"),
            result("E4", "Specs/Rules.docx", f"{LINK}/Specs/Rules.docx?web=1"),
        )
        assert report.problems == []
        assert report.lines == [
            "Links: 3 to .md, .txt or .docx files, 1 to other files; "
            "?web=1 exactly on the .md, .txt and .docx ones: yes",
            f"Open this md link (E2): {LINK}/Notes/Plan.MD?web=1",
            f"Open this pdf link (E1): {LINK}/Specs/Design.pdf",
        ]

    def test_a_wrong_ending_is_a_problem(self) -> None:
        report = self.check(
            result("E1", "Specs/Design.pdf", f"{LINK}/Specs/Design.pdf?web=1"),
            result("E2", "Specs/Rules.docx", f"{LINK}/Specs/Rules.docx"),
        )
        assert report.problems == [
            "docx link of E2 has the wrong ending",
            "pdf link of E1 has the wrong ending",
        ]

    def test_the_search_for_md_txt_and_docx_gives_the_link(self) -> None:
        found = result("E1 of the search for md, txt and docx", "a.txt", f"{LINK}/a.txt?web=1")
        report = self.check(result("E1", "b.pdf", f"{LINK}/b.pdf"), viewer=(found,))
        assert report.problems == []
        assert report.lines[1] == (
            f"Open this txt link (E1 of the search for md, txt and docx): {LINK}/a.txt?web=1"
        )

    def test_no_link_to_check_is_a_problem(self) -> None:
        report = self.check(result("E1", "b.pdf", None), result("E2", "a.md", None))
        assert report.problems == [
            "no .md, .txt or .docx result with a SharePoint link, to check ?web=1"
        ]
        assert report.lines[-1] == "No result links to another file type."


class TestWithQdrantStopped:
    @pytest.mark.usefixtures("home_config")
    def test_the_real_command_refuses_and_starts_nothing(self, isolated_home: Path) -> None:
        url = nowhere()
        report = anyio.run(mcp_check.check, "RetryJob", mcp_check.stdio_server(), url, url)
        text = report.text()
        assert report.problems == [], text
        assert "Service: healthy no; Qdrant stopped; documents 0; chunks -; last sync none" in text
        assert "The Qdrant service isn't running." in text
        assert "Don't start it yourself" in text
        assert "Qdrant after the search: stopped" in text
        assert f"HTTP at {url}: no answer, as expected while serve is stopped." in text
        assert text.endswith("Result: as expected.")
        assert not ServicePaths(isolated_home).run_file.exists()


class TestMain:
    def test_without_a_config_it_says_why(self, capsys: pytest.CaptureFixture[str]) -> None:
        assert mcp_check.main(["a question"]) == 1
        assert "Can't read the config: No config file at" in capsys.readouterr().err

    @pytest.mark.usefixtures("home_config")
    def test_the_url_is_serve_s(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[str] = []

        async def fake(question: str, stdio: Any, http: Any, label: str) -> Any:
            seen.extend([question, http, label])
            return mcp_check.Report()

        monkeypatch.setattr(mcp_check, "check", fake)
        assert mcp_check.main(["a question"]) == 0
        assert seen == ["a question", "http://127.0.0.1:8080/mcp", "http://127.0.0.1:8080/mcp"]
