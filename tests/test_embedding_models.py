"""Tests with the real embedding models. Run with: uv run pytest -m models

The first run downloads the models (about 67 MB) into .cache/test-models in this repo, using the
same code as `irisk-rag setup models`. Later runs reuse them and need no internet.
"""

import math
import tempfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.chunking.chunker import DEFAULT_SETTINGS, chunk_document
from irisk_context_rag.embedding.embedder import Embedder, load_embedder, load_tokenizer
from irisk_context_rag.models import ParsedDocument
from irisk_context_rag.parsing.markdown_parser import MarkdownParser
from irisk_context_rag.parsing.text_parser import TextParser
from tests.conftest import DEFAULT_MODELS, make_document

pytestmark = pytest.mark.models

runner = CliRunner()


@pytest.fixture(scope="module")
def embedder(ready_models: Path) -> Embedder:
    return load_embedder(ready_models, DEFAULT_MODELS)


def cosine(first: tuple[float, ...], second: tuple[float, ...]) -> float:
    dot = sum(a * b for a, b in zip(first, second, strict=True))
    return dot / (math.sqrt(sum(a * a for a in first)) * math.sqrt(sum(b * b for b in second)))


def parsed(text: str, file_type: str = ".md") -> ParsedDocument:
    document = make_document(text, file_type)
    parser = MarkdownParser() if file_type == ".md" else TextParser()
    return ParsedDocument(document.item, parser.parse(document.content).blocks)


def hard_document() -> str:
    """Synthetic text built to need more model tokens than the estimate predicts."""
    paragraph = " ".join(
        f"RetryJob.scheduleRetry() returned ERR-{4000 + n} for IRISK-{n} at /api/v1/retries/{n}."
        for n in range(60)
    )
    code_lines = "\n".join(f"int value{n} = compute({n}, MAX_RETRY_COUNT);" for n in range(300))
    code = f"```java\n{code_lines}\n```"
    rows = "\n".join(f"| app.retry.k{n} | {n} |" for n in range(300))
    table = f"| Key | Value |\n|---|---|\n{rows}"
    return "\n\n".join(
        [
            "# Payments",
            "## Retries",
            paragraph,
            code,
            "## Limits",
            table,
            "## Mixed scripts",
            "支付重试由作业调度。" * 120,
            "Ünïcödé àccents and emoji 🚀🔥 " * 80,
            "## One long word",
            "x" * 6000,
        ]
    )


class TestVectors:
    def test_dense_vectors_have_384_dimensions_and_unit_length(self, embedder: Embedder) -> None:
        vectors = embedder.embed_documents(["Payment retries are scheduled by RetryJob."])[0]
        assert embedder.dimensions == 384
        assert len(vectors.dense) == 384
        assert math.isclose(math.sqrt(sum(v * v for v in vectors.dense)), 1.0, rel_tol=1e-3)

    def test_a_related_sentence_scores_above_an_unrelated_one(self, embedder: Embedder) -> None:
        query = embedder.embed_query("How are failed card payments retried?")
        related, unrelated = embedder.embed_documents(
            [
                "When a card payment fails, the retry job tries it again every 15 minutes.",
                "The office kitchen closes at five and the dishwasher runs overnight.",
            ]
        )
        assert cosine(query.dense, related.dense) > cosine(query.dense, unrelated.dense) + 0.1

    def test_bm25_matches_shared_words(self, embedder: Embedder) -> None:
        query = embedder.embed_query("RetryJob schedule")
        matching, other = embedder.embed_documents(
            ["RetryJob schedules payment retries.", "Invoices are emailed monthly."]
        )
        assert set(query.sparse.indices) & set(matching.sparse.indices)
        assert not set(query.sparse.indices) & set(other.sparse.indices)
        assert len(matching.sparse.indices) == len(matching.sparse.values)

    def test_documents_come_back_in_order(self, embedder: Embedder) -> None:
        texts = [f"Document number {n} about topic {n}." for n in range(20)]
        together = embedder.embed_documents(texts)
        one_by_one = [embedder.embed_documents([text])[0] for text in texts]
        for joint, single in zip(together, one_by_one, strict=True):
            assert cosine(joint.dense, single.dense) > 0.999
            assert joint.sparse == single.sparse

    def test_no_texts_gives_no_vectors(self, embedder: Embedder) -> None:
        assert embedder.embed_documents([]) == []


class TestTokenizer:
    def test_limit_leaves_room_for_the_tokens_the_model_adds(self, embedder: Embedder) -> None:
        assert embedder.tokenizer.max_text_tokens == 510
        assert DEFAULT_SETTINGS.max_tokens <= embedder.tokenizer.max_text_tokens

    def test_counts_match_fastembed_without_its_two_added_tokens(
        self, embedder: Embedder
    ) -> None:
        for text in ["", "RetryJob", "Payment retries are scheduled by RetryJob. " * 20]:
            fastembed_count = embedder._dense.token_count(text)
            assert embedder.tokenizer.count(text) == fastembed_count - 2

    def test_long_text_is_counted_in_full(self, embedder: Embedder) -> None:
        """FastEmbed's own count stops at 512, which would hide an oversized chunk."""
        text = "Payment retries are scheduled by RetryJob. " * 200
        assert embedder.tokenizer.count(text) > 1500
        assert embedder._dense.token_count(text) == 512

    def test_tokenizer_alone_counts_the_same(self, ready_models: Path, embedder: Embedder) -> None:
        tokenizer = load_tokenizer(ready_models, DEFAULT_MODELS)
        text = hard_document()[:5000]
        assert tokenizer.count(text) == embedder.tokenizer.count(text)
        assert tokenizer.max_text_tokens == embedder.tokenizer.max_text_tokens

    def test_text_over_the_limit_is_refused_without_quoting_it(self, embedder: Embedder) -> None:
        secret = "PRIVATEWORD " * 600
        with pytest.raises(ValueError, match="text 2 has") as raised:
            embedder.embed_documents(["short text", secret])
        assert "PRIVATEWORD" not in str(raised.value)


class TestEveryChunkFits:
    @pytest.mark.parametrize("file_type", [".md", ".txt"])
    def test_hard_text_chunks_fit_and_embed(self, embedder: Embedder, file_type: str) -> None:
        count = embedder.tokenizer.count
        chunks = chunk_document(parsed(hard_document(), file_type), count_tokens=count)
        assert len(chunks) > 10
        for chunk in chunks:
            assert count(chunk.embed_text) <= DEFAULT_SETTINGS.max_tokens
            assert chunk.token_count == count(chunk.embed_text)
        vectors = embedder.embed_documents([chunk.embed_text for chunk in chunks])
        assert len(vectors) == len(chunks)

    def test_the_estimate_alone_would_have_overflowed(self, embedder: Embedder) -> None:
        """Proves the test text is hard: chunks sized by the estimate exceed the model's limit."""
        count = embedder.tokenizer.count
        chunks = chunk_document(parsed(hard_document()))
        assert max(count(chunk.embed_text) for chunk in chunks) > DEFAULT_SETTINGS.max_tokens


class TestOffline:
    def test_loading_and_embedding_use_no_network(
        self, ready_models: Path, no_network: list[str]
    ) -> None:
        embedder = load_embedder(ready_models, DEFAULT_MODELS)
        embedder.embed_documents(["Offline text."])
        embedder.embed_query("offline query")
        load_tokenizer(ready_models, DEFAULT_MODELS).count("offline")
        assert no_network == []

    def test_nothing_is_written_to_the_temp_folder_or_the_hugging_face_cache(
        self, ready_models: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        temp = tmp_path / "temp"
        temp.mkdir()
        for name in ("TEMP", "TMP", "TMPDIR"):
            monkeypatch.setenv(name, str(temp))
        monkeypatch.setattr(tempfile, "tempdir", str(temp))
        hugging_face_cache = Path.home() / ".cache" / "huggingface"
        before = sorted(hugging_face_cache.rglob("*")) if hugging_face_cache.exists() else None
        models_before = sorted(ready_models.rglob("*"))

        embedder = load_embedder(ready_models, DEFAULT_MODELS)
        embedder.embed_documents(["Text that stays local."])
        load_tokenizer(ready_models, DEFAULT_MODELS)

        assert list(temp.iterdir()) == []
        after = sorted(hugging_face_cache.rglob("*")) if hugging_face_cache.exists() else None
        assert after == before
        assert sorted(ready_models.rglob("*")) == models_before


class TestShowChunksWithModels:
    def test_counts_are_exact(
        self,
        ready_models: Path,
        isolated_home: Path,
        valid_config_text: str,
        approved_root: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        isolated_home.mkdir()
        (isolated_home / "config.toml").write_text(valid_config_text, encoding="utf-8")
        (approved_root / "guide.md").write_text("# Guide\n\nRetryJob text.\n", encoding="utf-8")
        monkeypatch.setattr(cli, "models_dir", lambda: ready_models)

        result = runner.invoke(
            cli.app,
            ["ingest", str(approved_root), "--project", "demo", "--dry-run", "--show-chunks"],
        )

        assert result.exit_code == 0, result.output
        assert "estimates" not in result.output
        assert "about" not in result.output
        expected = load_tokenizer(ready_models, DEFAULT_MODELS).count("Guide\n\nRetryJob text.")
        assert f"lines 3-3, {expected} tokens" in result.output
