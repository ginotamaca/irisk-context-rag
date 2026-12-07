"""`irisk-rag serve` end to end, as a real command: it starts a throwaway Qdrant, runs the first
scheduled sync as its own process with the real models, answers through the API and serves the
search page. Run with:
uv run pytest -m qdrant

It also needs the models from -m models, which the first run downloads.
"""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import anyio
import httpx2
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from irisk_context_rag.config import HOME_ENV_VAR
from irisk_context_rag.embedding.install import install_models_from
from tests.conftest import DEFAULT_MODELS, Instance, free_ports
from tests.index_helpers import write
from tests.test_mcp_check import mcp_check
from tests.test_search import TARGET_TEXT

pytestmark = pytest.mark.qdrant
FOLDER_URL = "https://example.sharepoint.com/sites/Demo/Shared Documents/Approved"
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(port: int, path: str, body: dict[str, Any] | None = None) -> Any:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=data, headers={"Content-Type": "application/json"}
    )
    with _DIRECT.open(request, timeout=30) as response:
        return json.loads(response.read())


def mcp_search(server: str | StdioServerParameters, arguments: dict[str, Any]) -> Any:
    """search_evidence through the MCP SDK's client, as an agent's client calls it."""

    async def run() -> Any:
        if isinstance(server, str):  # Without proxy settings, as the other calls here.
            http = httpx2.AsyncClient(trust_env=False, timeout=60)
            transport: Any = streamable_http_client(server, http_client=http)
        else:
            transport = server
        async with Client(transport, read_timeout_seconds=120) as client:
            result = await client.call_tool("search_evidence", arguments)
        assert not result.is_error, result.content
        return result.structured_content

    return anyio.run(run)


def test_serve_syncs_on_schedule_and_answers(
    instance: Instance, ready_models: Path, tmp_path: Path
) -> None:
    home = instance.paths.home
    synced = tmp_path / "CloudStorage" / "Demo - Approved"
    write(synced / "Retries" / "payments.md", f"# Payments\n\n## Retries\n\n{TARGET_TEXT}\n")
    port = free_ports(1)[0]
    config = home / "config.toml"
    config.write_text(
        f'default_project = "demo"\n[server]\nport = {port}\n[sync]\ninterval_minutes = 5\n'
        + config.read_text(encoding="utf-8")
        + f'\n[[projects.demo.synced_folders]]\nlocal = "{synced.as_posix()}"\n'
        f'sharepoint_url = "{FOLDER_URL}"\n',
        encoding="utf-8",
    )
    install_models_from(ready_models, home / "models", DEFAULT_MODELS)

    process = subprocess.Popen(
        [sys.executable, "-m", "irisk_context_rag", "serve", "--no-browser"],
        env={**os.environ, HOME_ENV_VAR: str(home), "PYTHONUTF8": "1"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
    )
    lines: list[str] = []
    reader = threading.Thread(target=lambda: lines.extend(process.stdout or ()), daemon=True)
    reader.start()

    def printed(text: str) -> bool:
        return any(text in line for line in list(lines))

    try:
        deadline = time.monotonic() + 240
        while not printed("Scheduled sync from"):
            assert process.poll() is None, "".join(lines)
            assert time.monotonic() < deadline, "".join(lines)
            time.sleep(0.2)

        status = call(port, "/api/status")
        assert status["healthy"] is True, status
        assert status["projects"][0]["documents"] == 1
        assert status["last_sync"]["outcome"] == "completed"
        assert status["last_sync"]["counts"]["indexed"] == 1

        evidence = call(port, "/api/search", {"query": "When is RetryJob called?"})
        assert evidence["project"] == "demo"
        top = evidence["results"][0]
        assert top["text"] == TARGET_TEXT
        assert top["source"]["url"] == (
            "https://example.sharepoint.com/sites/Demo/Shared%20Documents/Approved/"
            "Retries/payments.md?web=1"
        )
        assert "Done: 1 indexed, 0 unchanged, 0 failed." in (home / "logs" / "sync.log").read_text(
            encoding="utf-8"
        )

        # The same search through MCP, as agents make it: over HTTP from serve, and over stdio
        # from `irisk-rag mcp`, which loads the real models in its own process.
        query = {"query": "When is RetryJob called?"}
        http = mcp_search(f"http://127.0.0.1:{port}/mcp", query)
        stdio = mcp_search(
            StdioServerParameters(
                command=sys.executable,
                args=["-m", "irisk_context_rag", "mcp"],
                env={**os.environ, HOME_ENV_VAR: str(home), "PYTHONUTF8": "1"},
            ),
            query,
        )
        assert http == evidence
        assert stdio == evidence

        # scripts/mcp_check.py, as the Mac check runs it where Copilot may not use MCP.
        url = f"http://127.0.0.1:{port}/mcp"
        command = mcp_check.stdio_server()
        command.env = {**(command.env or {}), HOME_ENV_VAR: str(home), "PYTHONUTF8": "1"}
        report = anyio.run(mcp_check.check, query["query"], command, url, url)
        text = report.text()
        assert report.problems == [], text
        assert f"Open this md link (E1): {top['source']['url']}" in text
        assert f"HTTP at {url}: protocol 2026-07-28; 5 tools; the same results as stdio: yes" in (
            text
        )
        assert TARGET_TEXT not in text

        with _DIRECT.open(f"http://127.0.0.1:{port}/", timeout=30) as response:
            page = response.read().decode("utf-8")
        assert '<script type="module" crossorigin src="/assets/index.js">' in page
        with _DIRECT.open(f"http://127.0.0.1:{port}/assets/index.js", timeout=30) as response:
            assert response.headers["Content-Type"].startswith("text/javascript")
    finally:
        process.terminate()
        process.wait(30)
        reader.join(10)

    output = "".join(lines)
    assert "Started Qdrant" in output
    assert "Scheduled sync: now, then 5 min after each run ends, for project(s) demo." in output
    assert ": done, after " in output
    assert f"The search page is at http://127.0.0.1:{port}/ and the API at" in output
    assert f"MCP for AI agents is at http://127.0.0.1:{port}/mcp." in output
    assert "Opening" not in output
