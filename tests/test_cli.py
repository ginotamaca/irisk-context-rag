from importlib.metadata import version
from pathlib import Path

from typer.testing import CliRunner

from irisk_context_rag.cli import app
from tests.conftest import REPO_ROOT

runner = CliRunner()


def write_home_config(home: Path, text: str) -> None:
    home.mkdir()
    (home / "config.toml").write_text(text, encoding="utf-8")


class TestVersion:
    def test_prints_the_package_version(self) -> None:
        result = runner.invoke(app, ["--version"])
        assert result.exit_code == 0
        assert result.output.strip() == f"irisk-rag {version('irisk-context-rag')}"


class TestHelp:
    def test_no_arguments_lists_the_commands(self) -> None:
        output = runner.invoke(app, []).output
        assert "doctor" in output
        assert "config" in output


class TestConfigValidate:
    def test_example_config_passes_with_a_warning(self) -> None:
        result = runner.invoke(
            app, ["config", "validate", "--file", str(REPO_ROOT / "config.example.toml")]
        )
        assert result.exit_code == 0
        assert "Config OK" in result.output
        assert "example-project" in result.output
        assert "Warning: projects.example-project.local_roots" in result.output

    def test_home_config_is_used_by_default(
        self, isolated_home: Path, valid_config_text: str
    ) -> None:
        write_home_config(isolated_home, valid_config_text)
        result = runner.invoke(app, ["config", "validate"])
        assert result.exit_code == 0
        assert "Projects: demo" in result.output

    def test_missing_config_explains_what_to_do_and_creates_nothing(
        self, isolated_home: Path
    ) -> None:
        result = runner.invoke(app, ["config", "validate"])
        assert result.exit_code == 1
        assert "No config file" in result.output
        assert "config.example.toml" in result.output
        assert not isolated_home.exists()

    def test_unknown_key_fails(self, tmp_path: Path, valid_config_text: str) -> None:
        path = tmp_path / "bad.toml"
        path.write_text("surprise = 1\n" + valid_config_text, encoding="utf-8")
        result = runner.invoke(app, ["config", "validate", "--file", str(path)])
        assert result.exit_code == 1
        assert "surprise: unknown setting" in result.output

    def test_missing_project_fails(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.toml"
        path.write_text("[service]\n", encoding="utf-8")
        result = runner.invoke(app, ["config", "validate", "--file", str(path)])
        assert result.exit_code == 1
        assert "projects: Field required" in result.output

    def test_relative_root_fails(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.toml"
        path.write_text('[projects.demo]\nlocal_roots = ["docs/approved"]\n', encoding="utf-8")
        result = runner.invoke(app, ["config", "validate", "--file", str(path)])
        assert result.exit_code == 1
        assert "must be an absolute path" in result.output

    def test_rejected_values_are_not_echoed(self, tmp_path: Path) -> None:
        path = tmp_path / "bad.toml"
        path.write_text(
            '[projects.demo]\nlocal_roots = ["zebra-client-folder"]\n'
            'sharepoint_allow = ["http://zebra-client.example/sites/Quokka"]\n'
            'unknown_setting = "zebra-value"\n',
            encoding="utf-8",
        )
        output = runner.invoke(app, ["config", "validate", "--file", str(path)]).output
        assert "unknown setting" in output
        assert "zebra" not in output
        assert "Quokka" not in output


class TestDoctor:
    def test_fresh_machine_passes_and_creates_nothing(self, isolated_home: Path) -> None:
        result = runner.invoke(app, ["doctor"])
        assert result.exit_code == 0
        assert "[ok  ] python:" in result.output
        assert "not created yet" in result.output
        assert "No config file" in result.output
        assert not isolated_home.exists()

    def test_valid_config_is_reported(self, isolated_home: Path, valid_config_text: str) -> None:
        write_home_config(isolated_home, valid_config_text)
        result = runner.invoke(app, ["doctor"])
        assert result.exit_code == 0
        assert "[ok  ] config: valid. Projects: demo" in result.output

    def test_missing_root_is_a_warning_not_a_failure(self, isolated_home: Path) -> None:
        write_home_config(isolated_home, '[projects.demo]\nlocal_roots = ["~/no-such-folder-x"]\n')
        result = runner.invoke(app, ["doctor"])
        assert result.exit_code == 0
        assert "[warn] config: valid, 1 warning(s)" in result.output

    def test_invalid_config_fails(self, isolated_home: Path) -> None:
        write_home_config(isolated_home, "surprise = 1\n")
        result = runner.invoke(app, ["doctor"])
        assert result.exit_code == 1
        assert "[fail] config:" in result.output
