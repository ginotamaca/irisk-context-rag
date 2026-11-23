"""Indexing against the real Qdrant binary, run as a throwaway instance. Run with:
uv run pytest -m qdrant

These use the stand-in embedder, apart from the last test, which also needs the real models.
"""

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app
from irisk_context_rag.embedding.embedder import load_embedder
from irisk_context_rag.index import schema
from irisk_context_rag.index.reader import open_reader
from irisk_context_rag.service.qdrant_process import find_running, stop_service
from tests.conftest import DEFAULT_MODELS, Instance
from tests.index_helpers import FakeEmbedder, long_document, points_of, write

pytestmark = pytest.mark.qdrant
runner = CliRunner()
COLLECTION = schema.collection_name(DEFAULT_MODELS)


@pytest.fixture
def fake_models(monkeypatch: pytest.MonkeyPatch) -> FakeEmbedder:
    embedder = FakeEmbedder()
    monkeypatch.setattr(cli, "check_ready", lambda _folder, _models: None)
    monkeypatch.setattr(cli, "load_embedder", lambda _folder, _models: embedder)
    return embedder


def ingest(*args: str) -> Any:
    result = runner.invoke(app, ["ingest", *args, "--project", "demo"])
    return result


def indexed(instance: Instance) -> dict[str, Any]:
    """Every point, read with the read-only key, as search will."""
    reader = open_reader(instance.paths)
    try:
        return points_of(reader, COLLECTION)
    finally:
        reader.close()


def by_path(points: dict[str, Any], name: str) -> dict[str, Any]:
    return {key: point for key, point in points.items() if point[0][schema.PATH] == name}


@pytest.mark.usefixtures("fake_models")
class TestIndexing:
    def test_index_skip_and_update_one_document(
        self, instance: Instance, approved_root: Path
    ) -> None:
        instance.start()
        guide = write(approved_root / "guide.md", long_document("Guide", 3))
        write(approved_root / "other.md", long_document("Other", 2))

        first = ingest(str(approved_root))
        assert first.exit_code == 0, first.output
        assert "Done: 2 indexed, 0 unchanged, 0 failed." in first.output
        points = indexed(instance)
        assert len(points) == 5

        second = ingest(str(approved_root))
        assert "Done: 0 indexed, 2 unchanged, 0 failed." in second.output
        assert indexed(instance) == points  # Nothing written, ingest times included.

        guide.write_text(long_document("Guide", 1), encoding="utf-8")
        third = ingest(str(approved_root))
        assert "Done: 1 indexed, 1 unchanged, 0 failed." in third.output
        after = indexed(instance)
        assert by_path(after, "other.md") == by_path(points, "other.md")
        assert len(by_path(after, "guide.md")) == 1

    def test_the_collection_has_its_settings_and_payload_indexes(
        self, instance: Instance, approved_root: Path
    ) -> None:
        from qdrant_client import models as qm

        instance.start()
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        assert ingest(str(approved_root)).exit_code == 0

        reader = open_reader(instance.paths)
        info = reader.get_collection(COLLECTION)
        reader.close()
        assert info.config.metadata == {
            schema.METADATA_DENSE_MODEL: DEFAULT_MODELS.dense,
            schema.METADATA_SPARSE_MODEL: DEFAULT_MODELS.sparse,
        }
        assert info.config.params.sparse_vectors[schema.SPARSE_VECTOR].modifier == qm.Modifier.IDF
        indexes = info.payload_schema
        expected = {schema.PROJECT_ID, *schema.KEYWORD_FIELDS, *schema.DATETIME_FIELDS}
        assert set(indexes) == expected
        assert indexes[schema.PROJECT_ID].params.is_tenant is True
        assert indexes[schema.MODIFIED_AT].data_type == qm.PayloadSchemaType.DATETIME
        assert indexes[schema.IDENTIFIERS].data_type == qm.PayloadSchemaType.KEYWORD

    def test_the_index_survives_a_stop_and_start(
        self, instance: Instance, approved_root: Path
    ) -> None:
        instance.start()
        write(approved_root / "guide.md", long_document("Guide", 2))
        write(approved_root / "notes.txt", "Plain notes.\n")
        assert ingest(str(approved_root)).exit_code == 0
        points = indexed(instance)
        assert stop_service(instance.paths).stopped is not None

        instance.start()
        assert indexed(instance) == points
        again = ingest(str(approved_root))
        assert "Done: 0 indexed, 2 unchanged, 0 failed." in again.output
        status = runner.invoke(app, ["status"])
        assert status.exit_code == 0, status.output
        assert "  documents: 2 in project demo" in status.output
        assert f"  chunks: 3 in collection {COLLECTION}" in status.output
        listed = runner.invoke(app, ["sources", "list", "--project", "demo"])
        assert "Project 'demo': 2 document(s), 3 chunk(s)" in listed.output

    def test_sources_remove_deletes_the_chunks_after_asking(
        self, instance: Instance, approved_root: Path
    ) -> None:
        instance.start()
        write(approved_root / "private.md", long_document("Private", 2))
        write(approved_root / "kept.md", "# Kept\n\nText.\n")
        assert ingest(str(approved_root)).exit_code == 0
        before = indexed(instance)
        private = by_path(before, "private.md")
        document_id = next(iter(private.values()))[0][schema.DOCUMENT_ID]

        declined = runner.invoke(
            app, ["sources", "remove", document_id, "--project", "demo"], input="n\n"
        )
        assert declined.exit_code == 1
        assert indexed(instance) == before

        removed = runner.invoke(
            app, ["sources", "remove", document_id, "--project", "demo"], input="y\n"
        )
        assert removed.exit_code == 0, removed.output
        after = indexed(instance)
        assert by_path(after, "private.md") == {}
        assert by_path(after, "kept.md") == by_path(before, "kept.md")

    def test_with_the_service_stopped_ingest_starts_nothing(
        self, instance: Instance, approved_root: Path
    ) -> None:
        write(approved_root / "guide.md", "# Guide\n\nText.\n")
        result = ingest(str(approved_root))
        assert result.exit_code == 1
        assert "isn't running" in result.output
        assert find_running(instance.paths) is None
        assert not instance.paths.qdrant.exists()


@pytest.mark.models
def test_real_models_and_real_qdrant_together(
    instance: Instance,
    approved_root: Path,
    ready_models: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real vectors fit the collection: 384 numbers, and BM25 terms Qdrant accepts."""
    monkeypatch.setattr(cli, "models_dir", lambda: ready_models)
    instance.start()
    write(
        approved_root / "payments.md",
        "# Payments\n\n## Retries\n\nRetryJob schedules a failed payment to be tried again.\n",
    )
    write(approved_root / "holidays.md", "# Holidays\n\nThe office closes over the new year.\n")

    result = ingest(str(approved_root))

    assert result.exit_code == 0, result.output
    reader = open_reader(instance.paths)
    try:
        points = points_of(reader, COLLECTION)
        for _payload, vectors in points.values():
            assert len(vectors[schema.DENSE_VECTOR]) == 384
            assert len(vectors[schema.SPARSE_VECTOR].indices) > 0
        query = load_embedder(ready_models, DEFAULT_MODELS).embed_query("how are payments retried")
        hits = reader.query_points(
            COLLECTION,
            query=list(query.dense),
            using=schema.DENSE_VECTOR,
            limit=1,
            with_payload=True,
        ).points
    finally:
        reader.close()
    assert hits[0].payload[schema.PATH] == "payments.md"
