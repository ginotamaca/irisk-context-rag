"""Embedding behaviour that needs no model files. The real models are tested in
test_embedding_models.py, which runs with: uv run pytest -m models"""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from irisk_context_rag.embedding import download
from irisk_context_rag.embedding.download import (
    HF_HOME_DIR_NAME,
    DownloadError,
    download_models,
    download_sizes_mb,
    folder_size_bytes,
    model_problems,
    worker_environment,
)
from irisk_context_rag.embedding.embedder import (
    READY_FILE_NAME,
    Embedder,
    ModelSet,
    ModelsNotReadyError,
    SparseVector,
    Vectors,
    check_ready,
    load_embedder,
    load_tokenizer,
    read_ready_file,
    write_ready_file,
)
from tests.conftest import DEFAULT_MODELS, make_file_link

OTHER_MODELS = ModelSet("BAAI/bge-base-en-v1.5", "Qdrant/bm25")


@pytest.fixture
def models_dir(tmp_path: Path) -> Path:
    return tmp_path / "models"


class TestReadyFile:
    def test_round_trip(self, models_dir: Path) -> None:
        models_dir.mkdir()
        write_ready_file(models_dir, DEFAULT_MODELS)
        assert read_ready_file(models_dir) == DEFAULT_MODELS
        assert [path.name for path in models_dir.iterdir()] == [READY_FILE_NAME]

    def test_missing_folder_means_not_ready(self, models_dir: Path) -> None:
        assert read_ready_file(models_dir) is None

    @pytest.mark.parametrize(
        "content",
        ["", "not json", "[]", '{"dense_model": "x"}', json.dumps({"sparse_model": "y"})],
    )
    def test_unusable_content_means_not_ready(self, models_dir: Path, content: str) -> None:
        models_dir.mkdir()
        (models_dir / READY_FILE_NAME).write_text(content, encoding="utf-8")
        assert read_ready_file(models_dir) is None


class TestCheckReady:
    def test_not_set_up_names_the_command(self, models_dir: Path) -> None:
        with pytest.raises(ModelsNotReadyError, match="Run: irisk-rag setup models"):
            check_ready(models_dir, DEFAULT_MODELS)

    def test_other_models_set_up_names_both(self, models_dir: Path) -> None:
        models_dir.mkdir()
        write_ready_file(models_dir, OTHER_MODELS)
        with pytest.raises(ModelsNotReadyError) as raised:
            check_ready(models_dir, DEFAULT_MODELS)
        message = str(raised.value)
        assert "bge-base-en-v1.5" in message
        assert "bge-small-en-v1.5" in message
        assert "irisk-rag setup models" in message

    def test_matching_models_pass(self, models_dir: Path) -> None:
        models_dir.mkdir()
        write_ready_file(models_dir, DEFAULT_MODELS)
        check_ready(models_dir, DEFAULT_MODELS)


class TestLoadingWithoutModels:
    """A missing model must give the setup command, never a download."""

    @pytest.mark.parametrize("load", [load_tokenizer, load_embedder])
    def test_not_set_up(self, models_dir: Path, no_network: list[str], load: object) -> None:
        with pytest.raises(ModelsNotReadyError, match="aren't set up yet"):
            load(models_dir, DEFAULT_MODELS)  # type: ignore[operator]
        assert no_network == []
        assert not models_dir.exists()

    @pytest.mark.parametrize("load", [load_tokenizer, load_embedder])
    def test_ready_file_but_no_model_files(
        self, models_dir: Path, no_network: list[str], load: object
    ) -> None:
        models_dir.mkdir()
        write_ready_file(models_dir, DEFAULT_MODELS)
        with pytest.raises(ModelsNotReadyError, match="missing or damaged"):
            load(models_dir, DEFAULT_MODELS)  # type: ignore[operator]
        assert no_network == []

    def test_damaged_model_file(self, models_dir: Path, no_network: list[str]) -> None:
        """An Embedder built straight from files that aren't a model reports them as damaged."""
        snapshot = models_dir / "models--Qdrant--bge-small-en-v1.5-onnx-Q" / "snapshots" / "abc"
        snapshot.mkdir(parents=True)
        (models_dir / "models--Qdrant--bge-small-en-v1.5-onnx-Q" / "refs").mkdir()
        (models_dir / "models--Qdrant--bge-small-en-v1.5-onnx-Q" / "refs" / "main").write_text(
            "abc", encoding="utf-8"
        )
        for name in ("model_optimized.onnx", "tokenizer.json", "tokenizer_config.json"):
            (snapshot / name).write_text("not a real model file", encoding="utf-8")
        with pytest.raises(ModelsNotReadyError, match="missing or damaged"):
            Embedder(models_dir, DEFAULT_MODELS)
        assert no_network == []


class TestModelChoice:
    def test_default_models_are_supported(self) -> None:
        assert model_problems(DEFAULT_MODELS) == []

    def test_names_are_matched_without_regard_to_case(self) -> None:
        assert model_problems(ModelSet("baai/BGE-small-en-v1.5", "qdrant/BM25")) == []

    def test_unknown_models_are_reported_by_setting(self) -> None:
        problems = model_problems(ModelSet("example/not-a-model", "example/not-sparse"))
        assert problems == [
            "embedding.dense_model: FastEmbed has no dense model 'example/not-a-model'",
            "embedding.sparse_model: FastEmbed has no sparse model 'example/not-sparse'",
        ]

    def test_download_sizes(self) -> None:
        assert download_sizes_mb(DEFAULT_MODELS) == {
            "BAAI/bge-small-en-v1.5": 67,
            "Qdrant/bm25": 10,
        }


class TestWorkerEnvironment:
    def test_keeps_hugging_face_files_in_the_models_folder(self, models_dir: Path) -> None:
        environment = worker_environment(models_dir, {})
        assert environment["HF_HOME"] == str(models_dir / HF_HOME_DIR_NAME)
        assert environment["HF_HUB_DISABLE_XET"] == "1"
        assert environment["HF_HUB_DISABLE_TELEMETRY"] == "1"
        assert environment["HF_HUB_DISABLE_IMPLICIT_TOKEN"] == "1"

    def test_replaces_the_callers_hugging_face_settings(self, models_dir: Path) -> None:
        caller = {
            "HF_TOKEN": "synthetic-token",
            "HUGGING_FACE_HUB_TOKEN": "synthetic-token",
            "HF_HUB_CACHE": "/elsewhere",
            "HF_XET_CACHE": "/elsewhere",
            "HF_HUB_OFFLINE": "1",
            "huggingface_assets_cache": "/elsewhere",
            "PATH": "/usr/bin",
            "HTTPS_PROXY": "http://proxy.example:8080",
        }
        environment = worker_environment(models_dir, caller)
        assert "synthetic-token" not in environment.values()
        assert "/elsewhere" not in environment.values()
        assert "HF_HUB_OFFLINE" not in environment
        assert environment["PATH"] == "/usr/bin"
        assert environment["HTTPS_PROXY"] == "http://proxy.example:8080"

    def test_worker_ignores_the_current_folder(self, models_dir: Path) -> None:
        command = download._worker_command(models_dir, DEFAULT_MODELS)
        assert command[:4] == [sys.executable, "-I", "-m", "irisk_context_rag.embedding.download"]


class TestDownloadModels:
    def fake_worker(self, monkeypatch: pytest.MonkeyPatch, result: object) -> list[dict]:
        calls: list[dict] = []

        def run(command: list[str], **kwargs: object) -> object:
            calls.append({"command": command, **kwargs})
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(download.subprocess, "run", run)
        return calls

    def test_a_failed_download_leaves_the_models_not_ready(
        self, models_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models_dir.mkdir()
        write_ready_file(models_dir, DEFAULT_MODELS)
        calls = self.fake_worker(monkeypatch, SimpleNamespace(returncode=1))
        with pytest.raises(DownloadError, match="didn't finish"):
            download_models(models_dir, DEFAULT_MODELS)
        assert read_ready_file(models_dir) is None
        assert calls[0]["env"]["HF_HOME"] == str(models_dir / HF_HOME_DIR_NAME)

    def test_a_worker_that_can_t_start(
        self, models_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.fake_worker(monkeypatch, OSError("no python"))
        with pytest.raises(DownloadError, match="couldn't start"):
            download_models(models_dir, DEFAULT_MODELS)
        assert read_ready_file(models_dir) is None

    def test_files_that_don_t_load_after_download(
        self, models_dir: Path, monkeypatch: pytest.MonkeyPatch, no_network: list[str]
    ) -> None:
        self.fake_worker(monkeypatch, SimpleNamespace(returncode=0))
        with pytest.raises(DownloadError, match="couldn't be loaded"):
            download_models(models_dir, DEFAULT_MODELS)
        assert read_ready_file(models_dir) is None

    @pytest.mark.parametrize(
        ("dense", "indices"),
        [((), (1, 2)), ((0.1,) * 384, ())],
        ids=["no dense vector", "no sparse vector"],
    )
    def test_models_that_give_empty_vectors_are_not_recorded_as_ready(
        self,
        models_dir: Path,
        monkeypatch: pytest.MonkeyPatch,
        dense: tuple[float, ...],
        indices: tuple[int, ...],
    ) -> None:
        self.fake_worker(monkeypatch, SimpleNamespace(returncode=0))
        vectors = Vectors(dense, SparseVector(indices, tuple(1.0 for _ in indices)))
        fake = SimpleNamespace(dimensions=384, embed_documents=lambda _texts: [vectors])
        monkeypatch.setattr(download, "Embedder", lambda *_args: fake)
        with pytest.raises(DownloadError, match="empty vectors"):
            download_models(models_dir, DEFAULT_MODELS)
        assert read_ready_file(models_dir) is None

    def test_working_models_are_recorded_as_ready(
        self, models_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.fake_worker(monkeypatch, SimpleNamespace(returncode=0))
        vectors = Vectors((0.1,) * 384, SparseVector((1,), (1.0,)))
        fake = SimpleNamespace(dimensions=384, embed_documents=lambda _texts: [vectors])
        monkeypatch.setattr(download, "Embedder", lambda *_args: fake)
        download_models(models_dir, DEFAULT_MODELS)
        assert read_ready_file(models_dir) == DEFAULT_MODELS

    def test_the_worker_reports_a_failure_in_one_line(self, models_dir: Path) -> None:
        """Runs the real worker with a model name FastEmbed rejects before any download."""
        completed = subprocess.run(
            [*download._worker_command(models_dir, ModelSet("example/none", "Qdrant/bm25"))],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 1
        assert completed.stderr.startswith("Download failed:")
        assert "Traceback" not in completed.stderr


class TestFolderSize:
    def test_counts_files_in_subfolders(self, tmp_path: Path) -> None:
        (tmp_path / "a").mkdir()
        (tmp_path / "a" / "one.bin").write_bytes(b"x" * 10)
        (tmp_path / "two.bin").write_bytes(b"x" * 5)
        assert folder_size_bytes(tmp_path) == 15

    def test_links_are_not_counted_twice(self, tmp_path: Path) -> None:
        stored = tmp_path / "blob.bin"
        stored.write_bytes(b"x" * 10)
        make_file_link(tmp_path / "link.bin", stored)
        assert folder_size_bytes(tmp_path) == 10
