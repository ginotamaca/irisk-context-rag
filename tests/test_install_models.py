"""`irisk-rag setup models --from`: install the models from a folder copied from another computer.

Offline tests use a stand-in for loading the models. The last tests copy the real models from
.cache/test-models, and run with: uv run pytest -m models
"""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app
from irisk_context_rag.embedding import download, install
from irisk_context_rag.embedding.embedder import (
    ModelSet,
    ModelsNotReadyError,
    SparseVector,
    Vectors,
    load_embedder,
    read_ready_file,
)
from irisk_context_rag.embedding.install import CopyError, install_models_from
from tests.conftest import DEFAULT_MODELS, block_network, make_dir_link, make_file_link

runner = CliRunner()
DENSE = "models--Qdrant--bge-small-en-v1.5-onnx-Q"
SPARSE = "models--Qdrant--bm25"
REVISION = "aa8f8b060edb00e03bfdd08813a2949946c8ba55"


def make_source(root: Path, *, version: str = "v1") -> Path:
    """A models folder as another computer's `setup models` leaves it, with stand-in files."""
    for folder in (DENSE, SPARSE):
        model = root / folder
        snapshot = model / "snapshots" / REVISION
        snapshot.mkdir(parents=True)
        (snapshot / "config.json").write_text(json.dumps({"version": version}), encoding="utf-8")
        (snapshot / "model.onnx").write_bytes(b"weights " + version.encode())
        (model / "refs").mkdir()
        (model / "refs" / "main").write_text(REVISION, encoding="utf-8")
        (model / "files_metadata.json").write_text("{}", encoding="utf-8")
        (model / "blobs").mkdir()
        (model / "blobs" / "duplicate").write_bytes(b"a second copy")
    (root / ".locks" / DENSE).mkdir(parents=True)
    (root / "ready.json").write_text("{}", encoding="utf-8")
    (root / "notes.txt").write_text("not a model", encoding="utf-8")
    return root


def files_in(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


class FakeEmbedder:
    """Loads only if both models' config.json files are there, and records where it loaded."""

    loaded: list[Path] = []
    working = True

    def __init__(self, models_dir: Path, models: ModelSet) -> None:
        for folder in (DENSE, SPARSE):
            if not (models_dir / folder / "snapshots" / REVISION / "config.json").is_file():
                raise ModelsNotReadyError("missing")
        FakeEmbedder.loaded.append(models_dir)
        self.dimensions = 2

    def embed_documents(self, texts: list[str]) -> list[Vectors]:
        sparse = SparseVector((1,), (1.0,)) if FakeEmbedder.working else SparseVector((), ())
        return [Vectors((0.5, 0.5), sparse) for _ in texts]


@pytest.fixture
def fake_loading(monkeypatch: pytest.MonkeyPatch) -> type[FakeEmbedder]:
    FakeEmbedder.loaded = []
    FakeEmbedder.working = True
    monkeypatch.setattr(download, "Embedder", FakeEmbedder)
    return FakeEmbedder


@pytest.fixture
def models_dir(tmp_path: Path) -> Path:
    return tmp_path / "home" / "models"


@pytest.mark.usefixtures("fake_loading")
class TestInstall:
    def test_copies_only_the_two_models_and_records_them_as_ready(
        self, tmp_path: Path, models_dir: Path
    ) -> None:
        source = make_source(tmp_path / "copied")
        before = files_in(source)

        install_models_from(source, models_dir, DEFAULT_MODELS)

        copied = files_in(models_dir)
        assert sorted(copied) == [
            f"{DENSE}/files_metadata.json",
            f"{DENSE}/refs/main",
            f"{DENSE}/snapshots/{REVISION}/config.json",
            f"{DENSE}/snapshots/{REVISION}/model.onnx",
            f"{SPARSE}/files_metadata.json",
            f"{SPARSE}/refs/main",
            f"{SPARSE}/snapshots/{REVISION}/config.json",
            f"{SPARSE}/snapshots/{REVISION}/model.onnx",
            "ready.json",
        ]
        assert read_ready_file(models_dir) == DEFAULT_MODELS
        assert files_in(source) == before  # The source is only read.
        assert not (models_dir.parent / "models.incoming").exists()

    def test_the_copies_are_checked_before_and_after_they_go_in_place(
        self, tmp_path: Path, models_dir: Path, fake_loading: type[FakeEmbedder]
    ) -> None:
        install_models_from(make_source(tmp_path / "copied"), models_dir, DEFAULT_MODELS)
        assert fake_loading.loaded == [models_dir.parent / "models.incoming", models_dir]

    def test_copies_that_don_t_work_leave_the_earlier_setup_untouched(
        self, tmp_path: Path, models_dir: Path, fake_loading: type[FakeEmbedder]
    ) -> None:
        install_models_from(make_source(tmp_path / "first"), models_dir, DEFAULT_MODELS)
        before = files_in(models_dir)
        fake_loading.working = False

        with pytest.raises(CopyError, match="were copied, but produced empty vectors"):
            install_models_from(
                make_source(tmp_path / "second", version="v2"), models_dir, DEFAULT_MODELS
            )

        assert files_in(models_dir) == before
        assert read_ready_file(models_dir) == DEFAULT_MODELS
        assert not (models_dir.parent / "models.incoming").exists()

    def test_a_newer_copy_replaces_the_old_one_and_other_files_stay(
        self, tmp_path: Path, models_dir: Path
    ) -> None:
        install_models_from(make_source(tmp_path / "first"), models_dir, DEFAULT_MODELS)
        stale = models_dir / DENSE / "snapshots" / "old-revision" / "stale.bin"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"stale")
        (models_dir / "huggingface").mkdir()
        (models_dir / "huggingface" / "keep.txt").write_text("kept", encoding="utf-8")

        install_models_from(
            make_source(tmp_path / "second", version="v2"), models_dir, DEFAULT_MODELS
        )

        config = models_dir / DENSE / "snapshots" / REVISION / "config.json"
        assert json.loads(config.read_text(encoding="utf-8")) == {"version": "v2"}
        assert not stale.exists()
        assert (models_dir / "huggingface" / "keep.txt").exists()
        assert not any(path.name.endswith(".old") for path in models_dir.iterdir())

    def test_a_folder_without_both_models_is_refused(
        self, tmp_path: Path, models_dir: Path
    ) -> None:
        source = make_source(tmp_path / "copied")
        shutil.rmtree(source / SPARSE)
        with pytest.raises(CopyError, match="doesn't hold Qdrant/bm25. Copy the whole models"):
            install_models_from(source, models_dir, DEFAULT_MODELS)
        assert not models_dir.exists()

    def test_something_that_isn_t_a_folder_is_refused(
        self, tmp_path: Path, models_dir: Path
    ) -> None:
        with pytest.raises(CopyError, match="isn't a folder"):
            install_models_from(tmp_path / "missing", models_dir, DEFAULT_MODELS)

    def test_the_models_folder_itself_is_refused(self, tmp_path: Path, models_dir: Path) -> None:
        install_models_from(make_source(tmp_path / "copied"), models_dir, DEFAULT_MODELS)
        for source in (models_dir, models_dir / DENSE):
            with pytest.raises(CopyError, match="this computer's own models folder"):
                install_models_from(source, models_dir, DEFAULT_MODELS)

    def test_a_copy_that_stops_part_way_leaves_the_models_folder_unchanged(
        self, tmp_path: Path, models_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        install_models_from(make_source(tmp_path / "first"), models_dir, DEFAULT_MODELS)
        before = files_in(models_dir)
        calls = []
        real = shutil.copyfile

        def fails_on_the_third(*args: object, **kwargs: object) -> object:
            calls.append(1)
            if len(calls) == 3:
                raise OSError(28, "No space left on device")
            return real(*args, **kwargs)

        monkeypatch.setattr(install.shutil, "copyfile", fails_on_the_third)
        with pytest.raises(CopyError, match="the copy failed: No space left on device"):
            install_models_from(make_source(tmp_path / "second"), models_dir, DEFAULT_MODELS)
        assert files_in(models_dir) == before
        assert not (models_dir.parent / "models.incoming").exists()

    def test_a_failure_while_swapping_in_leaves_the_models_not_ready(
        self, tmp_path: Path, models_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        install_models_from(make_source(tmp_path / "first"), models_dir, DEFAULT_MODELS)
        real = install._replace
        calls = []

        def second_fails(staged: Path, target: Path) -> None:
            calls.append(1)
            if len(calls) == 2:
                raise OSError(13, "Permission denied")
            real(staged, target)

        monkeypatch.setattr(install, "_replace", second_fails)
        with pytest.raises(CopyError, match="the copy failed: Permission denied"):
            install_models_from(make_source(tmp_path / "second"), models_dir, DEFAULT_MODELS)
        assert read_ready_file(models_dir) is None  # Half old, half new: not ready.

    def test_a_staging_folder_left_by_an_earlier_crash_is_cleared(
        self, tmp_path: Path, models_dir: Path
    ) -> None:
        leftover = models_dir.parent / "models.incoming" / "half-copied"
        leftover.mkdir(parents=True)
        install_models_from(make_source(tmp_path / "copied"), models_dir, DEFAULT_MODELS)
        assert not leftover.parent.exists()

    def test_uses_no_network(
        self, tmp_path: Path, models_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        attempts = block_network(monkeypatch)
        install_models_from(make_source(tmp_path / "copied"), models_dir, DEFAULT_MODELS)
        assert attempts == []

    def test_fastembed_s_file_list_gets_paths_that_work_on_every_system(
        self, tmp_path: Path, models_dir: Path
    ) -> None:
        """Windows writes the list with backslashes, which macOS reads as one file name (M9)."""
        source = make_source(tmp_path / "copied")
        listed = {
            f"snapshots\\{REVISION}\\config.json": {"size": 17, "blob_id": "a1"},
            f"snapshots/{REVISION}/model.onnx": {"size": 10, "blob_id": "b2"},
        }
        for folder in (DENSE, SPARSE):
            metadata = source / folder / install.FASTEMBED_METADATA_FILE
            metadata.write_text(json.dumps(listed), encoding="utf-8")

        install_models_from(source, models_dir, DEFAULT_MODELS)

        for folder in (DENSE, SPARSE):
            copied = models_dir / folder / install.FASTEMBED_METADATA_FILE
            assert json.loads(copied.read_text(encoding="utf-8")) == {
                f"snapshots/{REVISION}/config.json": {"size": 17, "blob_id": "a1"},
                f"snapshots/{REVISION}/model.onnx": {"size": 10, "blob_id": "b2"},
            }
            original = source / folder / install.FASTEMBED_METADATA_FILE
            assert json.loads(original.read_text(encoding="utf-8")) == listed  # Only read.

    @pytest.mark.parametrize(
        "content", [b"\xff not text", b"{not json", b'["snapshots\\\\a\\\\config.json"]']
    )
    def test_a_file_list_in_another_form_is_copied_as_it_is(
        self, tmp_path: Path, models_dir: Path, content: bytes
    ) -> None:
        """The load check that follows decides whether FastEmbed can use it."""
        source = make_source(tmp_path / "copied")
        (source / DENSE / install.FASTEMBED_METADATA_FILE).write_bytes(content)
        install_models_from(source, models_dir, DEFAULT_MODELS)
        assert (models_dir / DENSE / install.FASTEMBED_METADATA_FILE).read_bytes() == content


def test_the_file_list_is_the_one_fastembed_reads() -> None:
    from fastembed.common.model_management import ModelManagement

    assert install.FASTEMBED_METADATA_FILE == ModelManagement.METADATA_FILE


@pytest.mark.usefixtures("fake_loading")
class TestLinks:
    def test_a_link_to_a_file_in_the_same_model_is_copied_as_that_file(
        self, tmp_path: Path, models_dir: Path
    ) -> None:
        """How the Hugging Face cache stores files on macOS: snapshots link into blobs."""
        source = make_source(tmp_path / "copied")
        snapshot = source / DENSE / "snapshots" / REVISION
        (snapshot / "model.onnx").unlink()
        make_file_link(snapshot / "model.onnx", source / DENSE / "blobs" / "duplicate")
        install_models_from(source, models_dir, DEFAULT_MODELS)
        copied = models_dir / DENSE / "snapshots" / REVISION / "model.onnx"
        assert not copied.is_symlink()
        assert copied.read_bytes() == b"a second copy"

    def test_a_file_link_out_of_the_model_s_folder_is_refused(
        self, tmp_path: Path, models_dir: Path
    ) -> None:
        source = make_source(tmp_path / "copied")
        secret = tmp_path / "secret.txt"
        secret.write_text("private", encoding="utf-8")
        make_file_link(source / DENSE / "snapshots" / REVISION / "extra.json", secret)
        with pytest.raises(CopyError, match="link to something outside its model's folder"):
            install_models_from(source, models_dir, DEFAULT_MODELS)
        assert not models_dir.exists()

    def test_a_folder_link_is_refused(self, tmp_path: Path, models_dir: Path) -> None:
        source = make_source(tmp_path / "copied")
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        make_dir_link(source / DENSE / "snapshots" / "linked", elsewhere)
        with pytest.raises(CopyError, match="link to something outside its model's folder"):
            install_models_from(source, models_dir, DEFAULT_MODELS)


@pytest.fixture
def configured_home(isolated_home: Path) -> Path:
    isolated_home.mkdir()
    return isolated_home


class TestCommand:
    def test_copies_and_reports(
        self, tmp_path: Path, configured_home: Path, fake_loading: type[FakeEmbedder]
    ) -> None:
        source = make_source(tmp_path / "copied")
        result = runner.invoke(app, ["setup", "models", "--from", str(source)])
        assert result.exit_code == 0, result.output
        models_dir = configured_home / "models"
        assert f"Copying from {source} into {models_dir}, without the internet:" in result.output
        assert "  BAAI/bge-small-en-v1.5\n  Qdrant/bm25\n" in result.output
        assert "Done: both models load and work without the internet." in result.output
        assert f"To undo, delete that folder: {models_dir}" in result.output
        assert read_ready_file(models_dir) == DEFAULT_MODELS

    def test_never_downloads(
        self,
        tmp_path: Path,
        configured_home: Path,
        fake_loading: type[FakeEmbedder],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def refuse(*_args: object) -> None:
            raise AssertionError("downloaded")

        monkeypatch.setattr(cli, "download_models", refuse)
        source = make_source(tmp_path / "copied")
        assert runner.invoke(app, ["setup", "models", "--from", str(source)]).exit_code == 0

    def test_a_failure_says_why(self, tmp_path: Path, configured_home: Path) -> None:
        result = runner.invoke(app, ["setup", "models", "--from", str(tmp_path / "missing")])
        assert result.exit_code == 1
        assert "Setup failed:" in result.output
        assert "isn't a folder" in result.output

    def test_models_already_set_up_are_not_copied_again(
        self,
        tmp_path: Path,
        configured_home: Path,
        fake_loading: type[FakeEmbedder],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        source = make_source(tmp_path / "copied")
        runner.invoke(app, ["setup", "models", "--from", str(source)])
        monkeypatch.setattr(cli, "load_embedder", lambda _folder, _models: None)
        result = runner.invoke(app, ["setup", "models", "--from", str(source)])
        assert result.exit_code == 0
        assert "Already set up in" in result.output
        assert "Nothing was copied." in result.output


@pytest.mark.models
class TestRealModels:
    def test_the_models_copied_from_another_folder_work_offline(
        self, tmp_path: Path, ready_models: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        models_dir = tmp_path / "home" / "models"
        attempts = block_network(monkeypatch)

        install_models_from(ready_models, models_dir, DEFAULT_MODELS)

        assert attempts == []
        assert read_ready_file(models_dir) == DEFAULT_MODELS
        assert not (models_dir / ".locks").exists()
        vectors = load_embedder(models_dir, DEFAULT_MODELS).embed_documents(["RetryJob"])[0]
        assert len(vectors.dense) == 384 and vectors.sparse.indices
        # FastEmbed's own size check finds every listed file, on any system (M9).
        for folder in (DENSE, SPARSE):
            metadata = models_dir / folder / install.FASTEMBED_METADATA_FILE
            listed = json.loads(metadata.read_text(encoding="utf-8"))
            assert listed and not any("\\" in name for name in listed)
            for name, details in listed.items():
                assert (models_dir / folder / name).stat().st_size == details["size"]

    def test_through_the_command(
        self, tmp_path: Path, ready_models: Path, isolated_home: Path
    ) -> None:
        isolated_home.mkdir()
        result = runner.invoke(app, ["setup", "models", "--from", str(ready_models)])
        assert result.exit_code == 0, result.output
        assert "Done: both models load and work without the internet." in result.output
        load_embedder(isolated_home / "models", DEFAULT_MODELS)
