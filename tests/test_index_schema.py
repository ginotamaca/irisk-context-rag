import pytest

from irisk_context_rag.embedding.embedder import ModelSet
from irisk_context_rag.index import schema
from tests.conftest import DEFAULT_MODELS


class TestCollectionName:
    def test_names_both_models_and_the_layout_version(self) -> None:
        assert schema.collection_name(DEFAULT_MODELS) == "irisk_chunks__bge_small_en_v1_5__bm25__v1"

    @pytest.mark.parametrize(
        "other",
        [
            ModelSet("BAAI/bge-base-en-v1.5", DEFAULT_MODELS.sparse),
            ModelSet(DEFAULT_MODELS.dense, "Qdrant/bm42-all-minilm-l6-v2-attentions"),
        ],
    )
    def test_other_models_get_another_collection(self, other: ModelSet) -> None:
        assert schema.collection_name(other) != schema.collection_name(DEFAULT_MODELS)


class TestIds:
    def test_a_document_id_never_changes(self) -> None:
        """Every indexed chunk depends on this. Changing it would leave them all as duplicates."""
        document = schema.document_id("demo", "local", "/Users/someone/docs/guide.md")
        assert document == "b340fbe6-02e7-57f3-887a-f3385f881674"

    @pytest.mark.parametrize(
        "parts",
        [
            ("other", "local", "/docs/guide.md"),
            ("demo", "sharepoint", "/docs/guide.md"),
            ("demo", "local", "/docs/Guide.md"),
        ],
    )
    def test_each_part_of_a_document_s_identity_counts(self, parts: tuple[str, str, str]) -> None:
        assert schema.document_id(*parts) != schema.document_id("demo", "local", "/docs/guide.md")

    def test_ids_are_uuids_as_qdrant_needs(self) -> None:
        import uuid

        document = schema.document_id("demo", "local", "/docs/guide.md")
        chunk = schema.chunk_id(document, "f" * 64, 0, "text")
        assert str(uuid.UUID(document)) == document
        assert str(uuid.UUID(chunk)) == chunk

    @pytest.mark.parametrize(
        "change",
        [
            {"document": "00000000-0000-5000-8000-000000000000"},
            {"fingerprint": "e" * 64},
            {"ordinal": 1},
            {"embedded_text": "Heading\n\ntext"},
        ],
    )
    def test_each_input_of_a_chunk_id_counts(self, change: dict[str, object]) -> None:
        base: dict[str, object] = {
            "document": schema.document_id("demo", "local", "/docs/guide.md"),
            "fingerprint": "f" * 64,
            "ordinal": 0,
            "embedded_text": "text",
        }
        assert schema.chunk_id(**{**base, **change}) != schema.chunk_id(**base)  # type: ignore[arg-type]
        assert schema.chunk_id(**base) == schema.chunk_id(**base)  # type: ignore[arg-type]


class TestPathParts:
    @pytest.mark.parametrize(
        ("path", "parts"),
        [
            ("guide.md", ["guide.md"]),
            ("docs/a/guide.md", ["docs", "docs/a", "docs/a/guide.md"]),
            ("/docs//guide.md", ["docs", "docs/guide.md"]),
        ],
    )
    def test_every_leading_part(self, path: str, parts: list[str]) -> None:
        assert schema.path_parts(path) == parts
