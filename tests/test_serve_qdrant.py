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

import pytest

from irisk_context_rag.config import HOME_ENV_VAR
from irisk_context_rag.embedding.install import install_models_from
from tests.conftest import DEFAULT_MODELS, Instance, free_ports
from tests.index_helpers import write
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
            "Retries/payments.md"
        )
        assert "Done: 1 indexed, 0 unchanged, 0 failed." in (home / "logs" / "sync.log").read_text(
            encoding="utf-8"
        )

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
    assert "Opening" not in output
