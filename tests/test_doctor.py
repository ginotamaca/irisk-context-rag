import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from irisk_context_rag import doctor
from irisk_context_rag.doctor import disk_encryption_check, models_check, platform_check, uv_check
from irisk_context_rag.embedding.embedder import ModelSet, write_ready_file
from tests.conftest import DEFAULT_MODELS


class TestModelsCheck:
    def ready(self, home: Path, models: ModelSet) -> None:
        (home / "models").mkdir(parents=True)
        write_ready_file(home / "models", models)

    def test_not_set_up_names_the_command(self) -> None:
        check = models_check()
        assert check.status == "info"
        assert "Run: irisk-rag setup models" in check.detail

    def test_set_up_for_the_default_models(self, isolated_home: Path) -> None:
        self.ready(isolated_home, DEFAULT_MODELS)
        check = models_check()
        assert (check.status, check.detail) == ("ok", "BAAI/bge-small-en-v1.5 and Qdrant/bm25")

    def test_set_up_for_other_models_warns(
        self, isolated_home: Path, valid_config_text: str
    ) -> None:
        self.ready(isolated_home, DEFAULT_MODELS)
        (isolated_home / "config.toml").write_text(
            '[embedding]\ndense_model = "BAAI/bge-base-en-v1.5"\n' + valid_config_text,
            encoding="utf-8",
        )
        check = models_check()
        assert check.status == "warn"
        assert "bge-base-en-v1.5" in check.detail

    def test_invalid_config(self, isolated_home: Path) -> None:
        isolated_home.mkdir()
        (isolated_home / "config.toml").write_text("surprise = 1\n", encoding="utf-8")
        assert models_check().status == "info"

    def test_reads_only_the_record(self, isolated_home: Path, opened_paths: list[str]) -> None:
        self.ready(isolated_home, DEFAULT_MODELS)
        opened_paths.clear()
        models_check()
        assert [Path(path).name for path in opened_paths] == ["config.toml", "ready.json"]


class TestPlatformCheck:
    @pytest.mark.parametrize("mac_version", ["14.0", "15.5", "26.7.1"])
    def test_supported_mac(self, mac_version: str) -> None:
        assert platform_check("darwin", "arm64", mac_version).status == "ok"

    @pytest.mark.parametrize("mac_version", ["13.6", "", "unknown"])
    def test_old_or_unreadable_mac_version_warns(self, mac_version: str) -> None:
        assert platform_check("darwin", "arm64", mac_version).status == "warn"

    def test_intel_mac_warns(self) -> None:
        assert platform_check("darwin", "x86_64", "26.7.1").status == "warn"

    def test_windows_is_development_only(self) -> None:
        check = platform_check("win32", "AMD64", "")
        assert check.status == "info"
        assert "development only" in check.detail

    def test_other_systems_warn(self) -> None:
        assert platform_check("linux", "x86_64", "").status == "warn"


class TestUvCheck:
    def test_missing_uv_warns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(doctor.shutil, "which", lambda _name: None)
        assert uv_check().status == "warn"

    def test_failing_uv_warns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*_args: object, **_kwargs: object) -> None:
            raise subprocess.CalledProcessError(1, "uv")

        monkeypatch.setattr(doctor.shutil, "which", lambda _name: "uv")
        monkeypatch.setattr(doctor.subprocess, "run", fail)
        assert uv_check().status == "warn"

    def test_reports_the_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(doctor.shutil, "which", lambda _name: "uv")
        monkeypatch.setattr(
            doctor.subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout="uv 1.2.3\n")
        )
        check = uv_check()
        assert (check.status, check.detail) == ("ok", "uv 1.2.3")


class TestDiskEncryptionCheck:
    def fake_fdesetup(self, monkeypatch: pytest.MonkeyPatch, stdout: str) -> None:
        monkeypatch.setattr(
            doctor.subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=stdout)
        )

    def test_is_skipped_away_from_macos(self) -> None:
        assert disk_encryption_check("win32") is None

    def test_on(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fake_fdesetup(monkeypatch, "FileVault is On.\n")
        check = disk_encryption_check("darwin")
        assert check is not None
        assert check.status == "ok"

    def test_off_warns_and_explains(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fake_fdesetup(monkeypatch, "FileVault is Off.\n")
        check = disk_encryption_check("darwin")
        assert check is not None
        assert check.status == "warn"
        assert "unencrypted" in check.detail

    def test_unexpected_output_warns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fake_fdesetup(monkeypatch, "something else\n")
        check = disk_encryption_check("darwin")
        assert check is not None
        assert check.status == "warn"

    def test_missing_command_warns(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*_args: object, **_kwargs: object) -> None:
            raise FileNotFoundError("fdesetup")

        monkeypatch.setattr(doctor.subprocess, "run", fail)
        check = disk_encryption_check("darwin")
        assert check is not None
        assert check.status == "warn"
