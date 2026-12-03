"""scripts/mac_setup.py: config.toml from mac-setup.txt, so a new download needs one command."""

import importlib.util
import sys
import tomllib
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from irisk_context_rag.config import HOME_ENV_VAR, load_config
from tests.conftest import REPO_ROOT


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "mac_setup", REPO_ROOT / "scripts" / "mac_setup.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["mac_setup"] = module
    spec.loader.exec_module(module)
    return module


mac_setup = _load_script()
URL = "https://example.sharepoint.com/sites/Demo/Shared Documents/Approved"


def settings_file(synced: Path, **extra: str) -> str:
    lines = [
        "# A note",
        "",
        "project = demo",
        "description = The demo project",
        f'synced_folder = "{synced}"',
        f"sharepoint_url = {URL}",
        *(f"{name} = {value}" for name, value in extra.items()),
    ]
    return "\n".join(lines) + "\n"


class TestReadingSettings:
    def test_reads_every_setting(self, tmp_path: Path) -> None:
        text = settings_file(
            tmp_path / "Synced",
            local_folder=str(tmp_path / "Docs"),
            tags="architecture, payments ,",
            sharepoint_allow=URL,
            sync_interval_minutes="5",
            api_port="8090",
        )
        settings = mac_setup.parse_settings(text)
        assert settings == mac_setup.Settings(
            project="demo",
            description="The demo project",
            synced_folders=[(str(tmp_path / "Synced"), URL)],
            local_folders=[str(tmp_path / "Docs")],
            sharepoint_allow=[URL],
            tags=["architecture", "payments"],
            sync_interval_minutes=5,
            api_port=8090,
        )

    def test_defaults_and_several_folders(self) -> None:
        text = (
            "project = demo\nsynced_folder = /a\nsharepoint_url = https://x.example/s/a\n"
            "synced_folder = /b\nsharepoint_url = https://x.example/s/b\nlocal_folder =\n"
        )
        settings = mac_setup.parse_settings(text)
        assert settings.synced_folders == [
            ("/a", "https://x.example/s/a"),
            ("/b", "https://x.example/s/b"),
        ]
        assert settings.local_folders == []
        assert (settings.sync_interval_minutes, settings.api_port) == (60, 8080)

    @pytest.mark.parametrize(
        ("text", "problem"),
        [
            ("project = demo\nproject = other\n", "line 2: project is already set on line 1"),
            (
                "project = demo\ncolour = blue\n",
                "line 2: colour isn't one of this script's settings",
            ),
            (
                "project = demo\njust words\n",
                "line 2: needs a setting's name, then =, then its value",
            ),
            ("description = x\n", "project: missing. It's your project's ID, such as my-project"),
            ("project = Demo\n", "project: may use only lowercase letters, digits, '-' and '_', "),
            (
                "project = demo\nsynced_folder = /a\n",
                "synced_folder and sharepoint_url come in pairs",
            ),
            (
                "project = demo\napi_port = eighty\n",
                "api_port: must be a whole number, such as 8080",
            ),
            (
                "project = demo\ndescription = a\tb\n",
                "line 2: has a control character, such as a tab",
            ),
        ],
    )
    def test_problems(self, text: str, problem: str) -> None:
        with pytest.raises(mac_setup.SettingsError) as raised:
            mac_setup.parse_settings(text)
        assert any(found.startswith(problem) for found in raised.value.problems), raised.value

    def test_a_line_pasted_without_its_name_isn_t_echoed(self) -> None:
        with pytest.raises(mac_setup.SettingsError) as raised:
            mac_setup.parse_settings(f"project = demo\n{URL}?id=%2Fsites%2FSecret\n")
        assert raised.value.problems == ["line 2: needs a setting's name, then =, then its value"]


class TestWritingTheConfig:
    def test_the_config_holds_the_settings(self, tmp_path: Path) -> None:
        synced = tmp_path / 'Folder "quoted" \\ Präsentation 日本語'
        text = settings_file(synced, local_folder=str(tmp_path / "Docs"), tags="a, b")
        written, config = mac_setup.build_config(mac_setup.parse_settings(text))
        path = tmp_path / "config.toml"
        path.write_text(written, encoding="utf-8")
        assert load_config(path) == config
        assert config.default_project == "demo"
        project = config.projects["demo"]
        assert project.synced_folders[0].local == synced
        assert project.synced_folders[0].sharepoint_url == URL
        assert project.local_roots == [tmp_path / "Docs"]
        assert project.tags == ["a", "b"]
        assert (config.server.port, config.sync.interval_minutes) == (8080, 60)
        assert written.startswith("# Written by scripts/mac_setup.py from mac-setup.txt")

    @pytest.mark.parametrize(
        ("change", "problem"),
        [
            ({"sharepoint_url": "http://example.com/sites/Demo"}, "sharepoint_url 1: must start"),
            ({"synced_folder": "relative/folder"}, "synced_folder 1: must be an absolute path"),
            ({"api_port": "6333"}, "api_port must differ from 6333 and 6334, which Qdrant uses"),
            ({"sync_interval_minutes": "2"}, "sync_interval_minutes: Input should be greater"),
            ({"tags": "Not A Tag"}, "tags: tags may use only lowercase letters"),
        ],
    )
    def test_problems_name_the_setting_without_its_value(
        self, tmp_path: Path, change: dict[str, str], problem: str
    ) -> None:
        text = settings_file(tmp_path / "Synced")
        for name, value in change.items():
            if f"\n{name} = " in text:
                start = text.index(f"\n{name} = ") + 1
                end = text.index("\n", start)
                text = text[:start] + f"{name} = {value}" + text[end:]
            else:
                text += f"{name} = {value}\n"
        with pytest.raises(mac_setup.SettingsError) as raised:
            mac_setup.build_config(mac_setup.parse_settings(text))
        problems = raised.value.problems
        assert any(found.startswith(problem) for found in problems), problems
        # Paths and links can be private. A port number or a tag isn't.
        private = [value for value in change.values() if "/" in value]
        assert not any(value in found for found in problems for value in private)

    def test_a_project_needs_a_source(self) -> None:
        with pytest.raises(mac_setup.SettingsError) as raised:
            mac_setup.build_config(mac_setup.parse_settings("project = demo\n"))
        assert raised.value.problems == [
            "project: needs at least one synced_folder, local_folder or sharepoint_allow line"
        ]

    def test_writes_only_when_it_changes_and_keeps_the_old_one(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        assert mac_setup.write_config(home, "first\n") == ("created", None)
        assert mac_setup.write_config(home, "first\n") == ("unchanged", None)
        outcome, backup = mac_setup.write_config(home, "second\n")
        assert outcome == "updated"
        assert backup is not None and backup.read_text(encoding="utf-8") == "first\n"
        assert (home / "config.toml").read_text(encoding="utf-8") == "second\n"
        assert not (home / "config.toml.new").exists()


class TestFillingInFromAnExistingConfig:
    def test_the_example_config_comes_back_the_same(self) -> None:
        data = tomllib.loads((REPO_ROOT / "config.example.toml").read_text(encoding="utf-8"))
        values, left_out = mac_setup.values_from_config(data)
        assert left_out == []
        settings = mac_setup.parse_settings(mac_setup.settings_text(values))
        _text, config = mac_setup.build_config(settings)
        example = load_config(REPO_ROOT / "config.example.toml")
        assert config.projects == example.projects
        assert config.default_project == example.default_project
        assert (config.server, config.sync) == (example.server, example.sync)

    def test_names_what_it_can_t_hold(self) -> None:
        data = {
            "default_project": "second",
            "limits": {"max_file_mb": 10},
            "service": {"qdrant_port": 6333},
            "sync": {"enabled": False, "interval_minutes": 15},
            "projects": {"first": {"local_roots": ["/a"]}, "second": {"local_roots": ["/b"]}},
        }
        values, left_out = mac_setup.values_from_config(data)
        assert values["project"] == "second"
        assert values["sync_interval_minutes"] == 15
        assert left_out == ["project first", "[limits]", "[sync] enabled = false"]

    def test_without_a_config_the_settings_are_blank(self) -> None:
        text = mac_setup.settings_text({})
        assert "\nproject = \n" in text
        assert "\nsynced_folder = \nsharepoint_url = \n" in text
        with pytest.raises(mac_setup.SettingsError) as raised:
            mac_setup.parse_settings(text)
        assert [problem.split(".")[0] for problem in raised.value.problems] == ["project: missing"]


@pytest.fixture
def mac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A pretend Mac: a user folder, a default home folder, and the tool's commands recorded."""
    user = tmp_path / "user"
    user.mkdir()
    home = user / "Library" / "Application Support" / "irisk-context-rag"
    test_models = tmp_path / "repo" / ".cache" / "test-models"
    test_models.mkdir(parents=True)
    synced = user / "Library" / "CloudStorage" / "Approved"
    synced.mkdir(parents=True)
    commands: list[tuple[str, ...]] = []

    def run_tool(*args: str) -> int:
        commands.append(args)
        return 0

    monkeypatch.delenv(HOME_ENV_VAR, raising=False)
    monkeypatch.setattr(mac_setup, "SETTINGS_FILE", tmp_path / "repo" / "mac-setup.txt")
    monkeypatch.setattr(mac_setup, "TEST_MODELS", test_models)
    monkeypatch.setattr(mac_setup, "default_home_dir", lambda: home)
    monkeypatch.setattr(mac_setup, "_user_home", lambda: user)
    monkeypatch.setattr(mac_setup, "run_tool", run_tool)
    return {"user": user, "home": home, "synced": synced, "commands": commands}


def existing_config(home: Path, synced: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(
        f'[projects.demo]\n[[projects.demo.synced_folders]]\nlocal = "{synced.as_posix()}"\n'
        f'sharepoint_url = "{URL}"\n',
        encoding="utf-8",
    )


class TestRunningIt:
    def test_the_first_run_fills_in_the_settings_and_stops(
        self, mac: dict[str, Any], capsys: pytest.CaptureFixture[str]
    ) -> None:
        existing_config(mac["home"], mac["synced"])
        before = (mac["home"] / "config.toml").read_bytes()
        assert mac_setup.main([]) == 0
        settings = mac_setup.parse_settings(mac_setup.SETTINGS_FILE.read_text(encoding="utf-8"))
        assert settings.project == "demo"
        assert settings.synced_folders == [(mac["synced"].as_posix(), URL)]
        output = capsys.readouterr().out
        assert (
            "It's filled in from ~/Library/Application Support/irisk-context-rag/config.toml."
            in (output)
        )
        assert "then run this again: uv run scripts/mac_setup.py" in output
        assert (mac["home"] / "config.toml").read_bytes() == before
        assert mac["commands"] == []

    def test_the_first_run_finds_the_old_check_s_home(
        self, mac: dict[str, Any], capsys: pytest.CaptureFixture[str]
    ) -> None:
        existing_config(mac["user"] / "irisk-context-rag-check" / "home", mac["synced"])
        assert mac_setup.main([]) == 0
        assert (
            "filled in from ~/irisk-context-rag-check/home/config.toml" in capsys.readouterr().out
        )
        assert "project = demo\n" in mac_setup.SETTINGS_FILE.read_text(encoding="utf-8")

    def test_sets_up_what_s_missing(
        self, mac: dict[str, Any], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mac_setup.SETTINGS_FILE.write_text(settings_file(mac["synced"]), encoding="utf-8")
        assert mac_setup.main([]) == 0
        assert load_config(mac["home"] / "config.toml").default_project == "demo"
        assert mac["commands"] == [
            ("setup", "models", "--from", str(mac_setup.TEST_MODELS)),
            ("setup", "qdrant"),
            ("doctor",),
        ]
        output = capsys.readouterr().out
        assert (
            "Config: created ~/Library/Application Support/irisk-context-rag/config.toml" in output
        )
        assert "Project: demo, which commands use when none is named." in output
        assert output.rstrip().endswith(
            "Ready.\nIn a new Terminal window, start with: cd ~/irisk-context-rag"
        )

    def test_a_second_run_changes_nothing_and_a_change_keeps_the_old_config(
        self, mac: dict[str, Any], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mac_setup.SETTINGS_FILE.write_text(settings_file(mac["synced"]), encoding="utf-8")
        mac_setup.main([])
        first = (mac["home"] / "config.toml").read_text(encoding="utf-8")
        capsys.readouterr()
        mac_setup.main([])
        assert "already has these settings" in capsys.readouterr().out
        mac_setup.SETTINGS_FILE.write_text(
            settings_file(mac["synced"], sync_interval_minutes="5"), encoding="utf-8"
        )
        mac_setup.main([])
        output = capsys.readouterr().out
        assert "Config: updated" in output
        (backup,) = mac["home"].glob("config-before-*.toml")
        assert backup.read_text(encoding="utf-8") == first
        assert load_config(mac["home"] / "config.toml").sync.interval_minutes == 5

    def test_settings_that_need_fixing_change_nothing(
        self, mac: dict[str, Any], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mac_setup.SETTINGS_FILE.write_text("project = demo\n", encoding="utf-8-sig")
        assert mac_setup.main([]) == 1
        assert "mac-setup.txt needs fixing. Nothing was changed:" in capsys.readouterr().out
        assert not mac["home"].exists()
        assert mac["commands"] == []

    def test_runs_the_tests_and_prints_their_last_lines(
        self,
        mac: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        runs: list[tuple[str, ...]] = []

        def run_pytest(*args: str) -> tuple[int, str]:
            runs.append(args)
            return (1, "1 failed, 9 passed in 1s") if args == ("-m", "qdrant") else (0, "ok")

        monkeypatch.setattr(mac_setup, "run_pytest", run_pytest)
        mac_setup.SETTINGS_FILE.write_text(settings_file(mac["synced"]), encoding="utf-8")
        assert mac_setup.main(["--tests"]) == 1
        assert runs == [(), ("-m", "models"), ("-m", "qdrant")]
        output = capsys.readouterr().out
        assert (
            "1. pytest, -m models, -m qdrant (last line of each):\n"
            "   pytest: ok\n   -m models: ok\n   -m qdrant: 1 failed, 9 passed in 1s\n"
        ) in output
        assert "Some of it didn't work: see above." in output

    def test_warns_about_irisk_rag_home(
        self,
        mac: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        old = mac["user"] / "irisk-context-rag-check" / "home"
        existing_config(old, mac["synced"])
        monkeypatch.setenv(HOME_ENV_VAR, str(old))
        (mac["user"] / ".zshrc").write_text(
            f"# export {HOME_ENV_VAR}=/x\nexport {HOME_ENV_VAR}={old}\n", encoding="utf-8"
        )
        mac_setup.SETTINGS_FILE.write_text(settings_file(mac["synced"]), encoding="utf-8")
        mac_setup.main([])
        output = capsys.readouterr().out
        assert f"Warning: {HOME_ENV_VAR} is set in this Terminal window" in output
        assert f"Run: unset {HOME_ENV_VAR}" in output
        assert f"Warning: ~/.zshrc, line 2 sets {HOME_ENV_VAR}" in output
        assert "Note: ~/irisk-context-rag-check/home is an older home folder (config)." in output


def test_the_tool_s_commands_ignore_irisk_rag_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(HOME_ENV_VAR, "/somewhere/else")
    environment = mac_setup._environment()
    assert HOME_ENV_VAR not in environment
    assert environment["PYTHONUTF8"] == "1"


def test_it_runs_the_tool_of_this_folder() -> None:
    assert mac_setup.run_tool("--version") == 0


def test_git_keeps_the_settings_off_github() -> None:
    lines = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/mac-setup.txt" in lines
