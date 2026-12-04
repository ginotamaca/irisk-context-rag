"""The MCP tools against the real Qdrant binary, run as a throwaway instance. Run with:
uv run pytest -m qdrant

It proves what the in-memory Qdrant can't: the tools read with the read-only key, which the real
server refuses for writes (D10), and with Qdrant stopped they start nothing.
"""

import json
from typing import Any

import pytest
from typer.testing import CliRunner

from irisk_context_rag.cli import app as cli_app
from irisk_context_rag.config import load_config
from irisk_context_rag.index import reader, schema
from irisk_context_rag.mcp_server.server import create_server
from irisk_context_rag.retrieval import access
from irisk_context_rag.retrieval.access import ReadAccess
from irisk_context_rag.service.keys import READ_WRITE_KEY_FILE
from tests.conftest import DEFAULT_MODELS, Instance
from tests.test_mcp import answer, error
from tests.test_search import TARGET_TEXT
from tests.test_web_qdrant import indexed as indexed  # noqa: F401 (a fixture)

pytestmark = pytest.mark.qdrant
runner = CliRunner()


def server_for(instance: Instance) -> Any:
    config = load_config(instance.paths.home / "config.toml")
    return create_server(ReadAccess(config, instance.paths))


def test_search_matches_the_cli_on_the_real_server(indexed: Instance) -> None:
    arguments = {"query": "RetryJob", "project": "demo"}
    evidence = answer(server_for(indexed), "search_evidence", arguments)
    expected = runner.invoke(cli_app, ["search", "RetryJob", "--project", "demo", "--json"])
    assert evidence == json.loads(expected.output)
    assert evidence["results"][0]["text"] == TARGET_TEXT


def test_the_tools_connection_can_t_write(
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
            lambda: client.delete(
                collection, points_selector=models.FilterSelector(filter=models.Filter())
            ),
            lambda: client.delete_collection(collection),
        ):
            with pytest.raises(UnexpectedResponse) as caught:
                write_attempt()
            refused.append(caught.value.status_code or 0)
        return client

    monkeypatch.setattr(access, "open_reader", checked)
    server = server_for(indexed)
    assert answer(server, "search_evidence", {"query": "RetryJob", "project": "demo"})["results"]
    assert refused == [403, 403, 403]


def test_the_tools_need_only_the_read_only_key(indexed: Instance) -> None:
    (indexed.paths.state / READ_WRITE_KEY_FILE).unlink()
    server = server_for(indexed)
    evidence = answer(server, "search_evidence", {"query": "RetryJob", "project": "demo"})
    chunk_id = evidence["results"][0]["chunk_id"]
    shown = answer(server, "get_chunk", {"chunk_id": chunk_id, "project": "demo"})
    assert shown["results"][0]["text"] == TARGET_TEXT


def test_with_qdrant_stopped_the_tools_start_nothing(instance: Instance) -> None:
    server = server_for(instance)
    message = error(server, "search_evidence", {"query": "x", "project": "demo"})
    assert "The Qdrant service isn't running" in message
    assert answer(server, "service_status")["qdrant"] == "stopped"
    assert not instance.paths.run_file.exists()
