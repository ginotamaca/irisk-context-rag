from pathlib import Path

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app
from irisk_context_rag.embedding.download import DownloadError
from irisk_context_rag.embedding.embedder import ModelSet, read_ready_file, write_ready_file
from tests.conftest import DEFAULT_MODELS, block_network

runner = CliRunner()


@pytest.fixture
def downloads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, ModelSet]]:
    """Replace the real download with one that writes a small file and the ready record."""
    calls: list[tuple[Path, ModelSet]] = []

    def fake_download(folder: Path, models: ModelSet) -> None:
        calls.append((folder, models))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "model.bin").write_bytes(b"x" * 2048)
        write_ready_file(folder, models)

    monkeypatch.setattr(cli, "download_models", fake_download)
    return calls


def write_config(home: Path, text: str) -> None:
    home.mkdir(exist_ok=True)
    (home / "config.toml").write_text(text, encoding="utf-8")


class TestSetupModels:
    def test_without_a_config_the_default_models_are_downloaded(
        self, isolated_home: Path, downloads: list[tuple[Path, ModelSet]]
    ) -> None:
        result = runner.invoke(app, ["setup", "models"])

        assert result.exit_code == 0, result.output
        folder = isolated_home / "models"
        assert downloads == [(folder, DEFAULT_MODELS)]
        assert f"Downloading from Hugging Face into {folder}" in result.output
        assert "BAAI/bge-small-en-v1.5, about 67 MB" in result.output
        assert "Qdrant/bm25, about 10 MB" in result.output
        assert "load and work without the internet" in result.output
        assert f"To undo, delete that folder: {folder}" in result.output
        assert sorted(path.name for path in isolated_home.iterdir()) == ["models"]

    def test_the_configured_models_are_used(
        self,
        isolated_home: Path,
        valid_config_text: str,
        downloads: list[tuple[Path, ModelSet]],
    ) -> None:
        write_config(
            isolated_home,
            '[embedding]\ndense_model = "BAAI/bge-base-en-v1.5"\n' + valid_config_text,
        )
        result = runner.invoke(app, ["setup", "models"])
        assert result.exit_code == 0, result.output
        assert downloads[0][1] == ModelSet("BAAI/bge-base-en-v1.5", "Qdrant/bm25")

    def test_an_unknown_model_downloads_nothing(
        self,
        isolated_home: Path,
        valid_config_text: str,
        downloads: list[tuple[Path, ModelSet]],
    ) -> None:
        write_config(
            isolated_home, '[embedding]\ndense_model = "example/nothing"\n' + valid_config_text
        )
        result = runner.invoke(app, ["setup", "models"])
        assert result.exit_code == 1
        assert "FastEmbed has no dense model 'example/nothing'" in result.output
        assert "Nothing was downloaded" in result.output
        assert downloads == []
        assert not (isolated_home / "models").exists()

    def test_an_invalid_config_downloads_nothing(
        self, isolated_home: Path, downloads: list[tuple[Path, ModelSet]]
    ) -> None:
        write_config(isolated_home, "surprise = 1\n")
        result = runner.invoke(app, ["setup", "models"])
        assert result.exit_code == 1
        assert "surprise: unknown setting" in result.output
        assert downloads == []

    def test_models_already_set_up_are_not_downloaded_again(
        self,
        isolated_home: Path,
        downloads: list[tuple[Path, ModelSet]],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        folder = isolated_home / "models"
        folder.mkdir(parents=True)
        write_ready_file(folder, DEFAULT_MODELS)
        monkeypatch.setattr(cli, "load_embedder", lambda *_args: object())
        result = runner.invoke(app, ["setup", "models"])
        assert result.exit_code == 0
        assert "Already set up" in result.output
        assert downloads == []

    def test_damaged_models_are_downloaded_again(
        self, isolated_home: Path, downloads: list[tuple[Path, ModelSet]]
    ) -> None:
        folder = isolated_home / "models"
        folder.mkdir(parents=True)
        write_ready_file(folder, DEFAULT_MODELS)  # A record, but no model files.
        result = runner.invoke(app, ["setup", "models"])
        assert result.exit_code == 0, result.output
        assert "missing or damaged, so they'll be downloaded again" in result.output
        assert len(downloads) == 1

    def test_other_models_set_up_are_replaced(
        self, isolated_home: Path, downloads: list[tuple[Path, ModelSet]]
    ) -> None:
        folder = isolated_home / "models"
        folder.mkdir(parents=True)
        write_ready_file(folder, ModelSet("BAAI/bge-base-en-v1.5", "Qdrant/bm25"))
        result = runner.invoke(app, ["setup", "models"])
        assert result.exit_code == 0
        assert read_ready_file(folder) == DEFAULT_MODELS

    def test_a_failed_download_exits_with_1(
        self, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fail(_folder: Path, _models: ModelSet) -> None:
            raise DownloadError("the download didn't finish")

        monkeypatch.setattr(cli, "download_models", fail)
        result = runner.invoke(app, ["setup", "models"])
        assert result.exit_code == 1
        assert "Setup failed: the download didn't finish." in result.output
        assert "Done" not in result.output

    def test_setup_alone_shows_help(self) -> None:
        result = runner.invoke(app, ["setup"])
        assert "models" in result.output


@pytest.mark.network
def test_real_download_writes_only_into_the_models_folder(
    isolated_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Downloads about 67 MB into a throwaway home, then proves the models work offline."""
    temp = tmp_path / "temp"
    temp.mkdir()
    for name in ("TEMP", "TMP", "TMPDIR"):
        monkeypatch.setenv(name, str(temp))
    hugging_face_cache = Path.home() / ".cache" / "huggingface"
    before = sorted(hugging_face_cache.rglob("*")) if hugging_face_cache.exists() else None

    result = runner.invoke(app, ["setup", "models"])

    assert result.exit_code == 0, result.output
    assert sorted(path.name for path in isolated_home.iterdir()) == ["models"]
    assert read_ready_file(isolated_home / "models") == DEFAULT_MODELS
    assert list(temp.iterdir()) == []
    after = sorted(hugging_face_cache.rglob("*")) if hugging_face_cache.exists() else None
    assert after == before

    attempts = block_network(monkeypatch)
    again = runner.invoke(app, ["setup", "models"])  # Loads the models to confirm they work.
    assert "Already set up" in again.output
    assert attempts == []
