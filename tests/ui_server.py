"""A stand-in for `irisk-rag serve`, for the search page's end-to-end test in ui/e2e/.

It serves the real app with the built page, over synthetic documents that a real sync indexed into
an in-memory Qdrant with the stand-in embedder, so it needs no Qdrant, models or network. Playwright
starts it from the repo root, and ends it after the test:

    uv run python -m tests.ui_server 8765

Its files go in .cache/ui-e2e, which each start clears.
"""

import os
import shutil
import sys
import threading
import warnings
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import uvicorn

from irisk_context_rag.config import HOME_ENV_VAR, load_config
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import open_manifest
from irisk_context_rag.index.writer import IndexWriter
from irisk_context_rag.ingest import pipeline
from irisk_context_rag.ingest.pipeline import IndexTarget
from irisk_context_rag.retrieval import access
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.sync.folders import outermost_folders, plan_folder, run_sync
from irisk_context_rag.web.app import create_app
from tests.conftest import DEFAULT_MODELS
from tests.index_helpers import FAKE_DIMENSIONS, FakeEmbedder, memory_client, write
from tests.test_pipeline import parse_in_process

REPO_ROOT = Path(__file__).resolve().parent.parent
WORK = REPO_ROOT / ".cache" / "ui-e2e"
FOLDER_URL = "https://example.sharepoint.com/sites/Demo/Shared Documents/Approved"
COLLECTION = schema.collection_name(DEFAULT_MODELS)

# What ui/e2e/search.spec.ts searches for and expects back.
DOCUMENTS = {
    "Retries/payments.md": (
        "# Payments\n\n## Retries\n\n"
        "RetryJob is called when a card payment fails. It tries again after five minutes.\n"
    ),
    "Templates/markup.txt": (
        "The welcome template holds <img src=x onerror=\"document.title='hacked'\">"
        "<script>document.title='hacked'</script> as plain words.\n"
    ),
}


class _OneCallAtATime:
    """The in-memory Qdrant, for one request at a time: the page asks for several things at once."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._lock = threading.Lock()

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._client, name)
        if not callable(attribute):
            return attribute

        def locked(*args: Any, **kwargs: Any) -> Any:
            with self._lock:
                return attribute(*args, **kwargs)

        return locked

    def close(self) -> None:
        pass  # Each request closes its reader; this one stays open for the next.


def build_app() -> Any:
    """Sync the synthetic folder into memory, then return the app that reads it."""
    shutil.rmtree(WORK, ignore_errors=True)
    folder = WORK / "CloudStorage" / "Demo - Approved"
    for name, text in DOCUMENTS.items():
        write(folder / name, text)
    home = WORK / "home"
    home.mkdir(parents=True)
    os.environ[HOME_ENV_VAR] = str(home)
    config_file = home / "config.toml"
    config_file.write_text(
        f"""
default_project = "demo"

[projects.demo]
description = "Synthetic documents for the end-to-end test"
[[projects.demo.synced_folders]]
local = "{folder.as_posix()}"
sharepoint_url = "{FOLDER_URL}"
""",
        encoding="utf-8",
    )
    config = load_config(config_file)
    paths = ServicePaths(home)

    # Stand-ins, as tests/test_web.py uses: parsing in this process, and Qdrant and the models.
    pipeline.parse_document = parse_in_process
    client = memory_client()
    embedder = FakeEmbedder()
    writer = IndexWriter(client)
    writer.ensure_collection(COLLECTION, DEFAULT_MODELS, FAKE_DIMENSIONS)
    manifest = open_manifest(paths.state)
    try:
        scope = config.scope_for("demo")
        records = manifest.documents(COLLECTION, "demo")
        plans = [plan_folder(each, scope, records) for each in outermost_folders(scope)]
        target = IndexTarget(writer, manifest, COLLECTION, DEFAULT_MODELS, embedder, 60)
        run_sync(plans, scope, target, (), lambda _result: None)
    finally:
        manifest.close()

    shared = _OneCallAtATime(client)
    running = SimpleNamespace(running=True, ready=True)
    access.open_reader = lambda _paths: shared
    access.load_embedder = lambda _folder, _models: embedder
    access.check_ready = lambda _folder, _models: None
    access.service_status = lambda _paths: running
    return create_app(config, paths)


def main() -> None:
    port = int(sys.argv[1])
    # As in pyproject.toml's pytest settings: the in-memory Qdrant has no payload indexes.
    warnings.filterwarnings("ignore", "Payload indexes have no effect in the local Qdrant")
    uvicorn.run(build_app(), host="127.0.0.1", port=port, log_level="warning", access_log=False)


if __name__ == "__main__":
    main()
