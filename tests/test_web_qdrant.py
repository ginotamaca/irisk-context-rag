"""The API against the real Qdrant binary, run as a throwaway instance. Run with:
uv run pytest -m qdrant

It proves what the in-memory Qdrant can't: the API's connection holds the read-only key, which the
real server refuses for writes (D10), and it needs no other key.
"""

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app as cli_app
from irisk_context_rag.config import load_config
from irisk_context_rag.index import reader, schema
from irisk_context_rag.retrieval import access
from irisk_context_rag.service.keys import READ_WRITE_KEY_FILE
from irisk_context_rag.web import app as web
from tests.conftest import DEFAULT_MODELS, Instance
from tests.index_helpers import FakeEmbedder, write
from tests.test_search import TARGET_TEXT

pytestmark = pytest.mark.qdrant
runner = CliRunner()


@pytest.fixture
def indexed(instance: Instance, approved_root: Path, monkeypatch: pytest.MonkeyPatch) -> Instance:
    embedder = FakeEmbedder()
    for module in (cli, access):
        monkeypatch.setattr(module, "check_ready", lambda _folder, _models: None)
        monkeypatch.setattr(module, "load_embedder", lambda _folder, _models: embedder)
    write(approved_root / "payments.md", f"# Payments\n\n## Retries\n\n{TARGET_TEXT}\n")
    write(approved_root / "notes" / "holidays.txt", "The office closes over the new year.\n")
    instance.start()
    result = runner.invoke(cli_app, ["ingest", str(approved_root), "--project", "demo"])
    assert result.exit_code == 0, result.output
    return instance


def api(instance: Instance) -> TestClient:
    config = load_config(instance.paths.home / "config.toml")
    return TestClient(web.create_app(config, instance.paths), "http://127.0.0.1")


def test_search_matches_the_cli_on_the_real_server(indexed: Instance) -> None:
    response = api(indexed).post("/api/search", json={"query": "RetryJob", "project": "demo"})
    assert response.status_code == 200, response.text
    expected = runner.invoke(cli_app, ["search", "RetryJob", "--project", "demo", "--json"])
    assert response.json() == json.loads(expected.output)
    assert response.json()["results"][0]["text"] == TARGET_TEXT


def test_the_api_s_connection_can_t_write(
    indexed: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdrant_client import models
    from qdrant_client.http.exceptions import UnexpectedResponse

    refused: list[int] = []
    real = reader.open_reader

    def checked(paths: Any) -> Any:
        client = real(paths)
        collection = schema.collection_name(DEFAULT_MODELS)
        for write_attempt in (
            lambda: client.create_collection(
                "intruder", vectors_config=models.VectorParams(size=4, distance=models.Distance.DOT)
            ),
            lambda: client.delete_collection(collection),
        ):
            with pytest.raises(UnexpectedResponse) as caught:
                write_attempt()
            refused.append(caught.value.status_code or 0)
        return client

    monkeypatch.setattr(access, "open_reader", checked)
    response = api(indexed).post("/api/search", json={"query": "RetryJob", "project": "demo"})
    assert response.status_code == 200
    assert refused == [403, 403]


def test_the_api_needs_only_the_read_only_key(indexed: Instance) -> None:
    (indexed.paths.state / READ_WRITE_KEY_FILE).unlink()
    client = api(indexed)
    evidence = client.post("/api/search", json={"query": "RetryJob", "project": "demo"}).json()
    assert evidence["results"][0]["text"] == TARGET_TEXT
    status = client.get("/api/status").json()
    assert status["qdrant"] == "running"
    assert status["projects"][0] == {"id": "demo", "documents": 2, "unfinished": 0, "chunks": 2}


def test_with_qdrant_stopped_the_api_starts_nothing(instance: Instance) -> None:
    response = api(instance).post("/api/search", json={"query": "x", "project": "demo"})
    assert response.status_code == 503
    assert not instance.paths.run_file.exists()
