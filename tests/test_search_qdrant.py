"""Search against the real Qdrant binary, run as a throwaway instance. Run with:
uv run pytest -m qdrant

It proves what the in-memory Qdrant can't: the filter on each prefetch with RRF fusion in the real
server, its payload indexes, and searching with only the read-only key.
"""

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app
from irisk_context_rag.retrieval.evidence import Evidence
from irisk_context_rag.service.keys import READ_WRITE_KEY_FILE
from tests.conftest import Instance
from tests.index_helpers import FakeEmbedder, long_document, write
from tests.test_search import TARGET_TEXT

pytestmark = pytest.mark.qdrant
runner = CliRunner()


@pytest.fixture
def indexed(instance: Instance, approved_root: Path, monkeypatch: pytest.MonkeyPatch) -> Instance:
    """Two projects over the same documents, indexed with the stand-in embedder."""
    embedder = FakeEmbedder()
    monkeypatch.setattr(cli, "check_ready", lambda _folder, _models: None)
    monkeypatch.setattr(cli, "load_embedder", lambda _folder, _models: embedder)
    config = instance.paths.home / "config.toml"
    config.write_text(
        config.read_text(encoding="utf-8")
        + f'\n[projects.other]\nlocal_roots = ["{approved_root.as_posix()}"]\n',
        encoding="utf-8",
    )
    write(approved_root / "payments.md", f"# Payments\n\n## Retries\n\n{TARGET_TEXT}\n")
    write(approved_root / "guide.md", long_document("Guide", 4))
    old = write(approved_root / "notes" / "holidays.txt", "The office closes over the new year.\n")
    os.utime(old, (1_700_000_000, 1_700_000_000))  # 2023-11-14
    instance.start()
    for project in ("demo", "other"):
        args = ["ingest", str(approved_root), "--project", project]
        if project == "demo":
            args += ["--tag", "payments"]
        assert runner.invoke(app, args).exit_code == 0
    return instance


def search(*args: str, project: str = "demo") -> Evidence:
    result = runner.invoke(app, ["search", *args, "--project", project, "--json"])
    assert result.exit_code == 0, result.output
    return Evidence.model_validate_json(result.output)


def paths(evidence: Evidence) -> list[str]:
    return sorted(result.source.path for result in evidence.results)


def documents(evidence: Evidence) -> set[str]:
    return {result.document_id for result in evidence.results}


@pytest.mark.usefixtures("indexed")
class TestOnTheRealServer:
    def test_hybrid_query_with_an_identifier(self) -> None:
        evidence = search("RetryJob")
        assert evidence.results[0].text == TARGET_TEXT
        assert evidence.results[0].matched_identifiers == ["retryjob"]
        assert len(evidence.results) == 5  # 3 of guide.md's 4 chunks, and the other two.
        assert (evidence.index.documents, evidence.index.chunks) == (3, 6)

    def test_projects_stay_apart_in_every_candidate_list(self) -> None:
        demo, other = (
            search("RetryJob", "--top-k", "20"),
            search("RetryJob", "--top-k", "20", project="other"),
        )
        assert len(demo.results) == len(other.results) == 5
        assert not documents(demo) & documents(other)
        by_id = search("x", "--id", "RetryJob", project="other")
        assert documents(by_id) <= documents(other)

    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            (["--id", "RetryJob"], ["payments.md"]),
            (["--file-type", "txt"], ["notes/holidays.txt"]),
            (["--path-prefix", "notes"], ["notes/holidays.txt"]),
            (["--modified-after", "2024-01-01", "--file-type", "txt"], []),
            (["--modified-after", "2023-11-14", "--file-type", "txt"], ["notes/holidays.txt"]),
            (["--tag", "payments", "--file-type", "txt"], ["notes/holidays.txt"]),
        ],
    )
    def test_each_filter(self, args: list[str], expected: list[str]) -> None:
        assert paths(search("office", *args)) == expected

    def test_tags_belong_to_their_project(self) -> None:
        assert search("office", "--tag", "payments", project="other").results == []

    def test_show_a_chunk(self) -> None:
        chunk_id = search("RetryJob").results[0].chunk_id
        result = runner.invoke(app, ["show", chunk_id, "--project", "demo", "--json"])
        assert result.exit_code == 0, result.output
        assert Evidence.model_validate_json(result.output).results[0].text == TARGET_TEXT
        refused = runner.invoke(app, ["show", chunk_id, "--project", "other"])
        assert refused.exit_code == 1


def test_search_needs_only_the_read_only_key(indexed: Instance) -> None:
    """With the read-write key file gone, search still works: it never reads that key."""
    (indexed.paths.state / READ_WRITE_KEY_FILE).unlink()
    evidence = search("RetryJob")
    assert evidence.results[0].text == TARGET_TEXT


def test_with_the_service_stopped_search_starts_nothing(instance: Instance) -> None:
    result = runner.invoke(app, ["search", "RetryJob", "--project", "demo"])
    assert result.exit_code == 1
    assert "isn't running" in result.output
    assert not instance.paths.run_file.exists()
