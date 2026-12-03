from pathlib import Path

import pytest
from platformdirs.macos import MacOS

from irisk_context_rag.config import (
    APP_NAME,
    HOME_ENV_VAR,
    AppConfig,
    ConfigError,
    ConfigNotFoundError,
    config_path,
    config_warnings,
    home_dir,
    load_config,
)
from tests.conftest import REPO_ROOT


def load_text(tmp_path: Path, text: str) -> AppConfig:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return load_config(path)


def problems_for(tmp_path: Path, text: str) -> str:
    with pytest.raises(ConfigError) as caught:
        load_text(tmp_path, text)
    assert not isinstance(caught.value, ConfigNotFoundError)
    return " | ".join([caught.value.message, *caught.value.problems])


def project_with(root_line: str) -> str:
    return f"[projects.demo]\n{root_line}\n"


class TestValidConfig:
    def test_example_config_is_valid(self) -> None:
        config = load_config(REPO_ROOT / "config.example.toml")
        assert list(config.projects) == ["example-project"]
        assert config.limits.allowed_extensions == [".md", ".txt", ".pdf", ".docx"]
        assert config.default_project == "example-project"
        assert (config.server.port, config.sync.enabled, config.sync.interval_minutes) == (
            8080,
            True,
            60,
        )

    def test_example_config_warns_about_its_placeholder_folders(self) -> None:
        warnings = config_warnings(load_config(REPO_ROOT / "config.example.toml"))
        assert len(warnings) == 2
        assert "projects.example-project.local_roots" in warnings[0]
        assert "projects.example-project.synced_folders" in warnings[1]

    def test_defaults_fill_optional_sections(self, tmp_path: Path, valid_config_text: str) -> None:
        config = load_text(tmp_path, valid_config_text)
        assert config.service.qdrant_port == 6333
        assert config.embedding.sparse_model == "Qdrant/bm25"
        assert config.limits.max_file_mb == 50

    def test_existing_root_gives_no_warning(self, tmp_path: Path, valid_config_text: str) -> None:
        assert config_warnings(load_text(tmp_path, valid_config_text)) == []

    def test_tilde_is_expanded(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        fake_home = tmp_path / "user"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))
        config = load_text(tmp_path, project_with('local_roots = ["~/docs"]'))
        assert config.projects["demo"].local_roots == [fake_home / "docs"]


class TestUnknownKeys:
    @pytest.mark.parametrize(
        ("text", "location"),
        [
            ("surprise = 1\n", "surprise"),
            ("[service]\nqdrant_prot = 6333\n", "service.qdrant_prot"),
            ('[limits]\nallowed_extension = [".md"]\n', "limits.allowed_extension"),
        ],
    )
    def test_are_rejected(
        self, tmp_path: Path, valid_config_text: str, text: str, location: str
    ) -> None:
        message = problems_for(tmp_path, text + valid_config_text)
        assert f"{location}: unknown setting" in message

    def test_are_rejected_inside_a_project(self, tmp_path: Path, valid_config_text: str) -> None:
        message = problems_for(tmp_path, valid_config_text + "local_root = 'typo'\n")
        assert "projects.demo.local_root: unknown setting" in message


class TestProjects:
    def test_missing_projects_section_is_rejected(self, tmp_path: Path) -> None:
        assert "projects: Field required" in problems_for(tmp_path, "[service]\n")

    def test_empty_projects_section_is_rejected(self, tmp_path: Path) -> None:
        assert "at least one project" in problems_for(tmp_path, "[projects]\n")

    def test_project_without_sources_is_rejected(self, tmp_path: Path) -> None:
        message = problems_for(tmp_path, '[projects.demo]\ndescription = "nothing approved"\n')
        assert "at least one local root, synced folder or SharePoint location" in message

    @pytest.mark.parametrize("name", ["My Project", "UPPER", "-leading", "dots.in.name"])
    def test_bad_project_names_are_rejected(
        self, tmp_path: Path, approved_root: Path, name: str
    ) -> None:
        text = f'[projects."{name}"]\nlocal_roots = ["{approved_root.as_posix()}"]\n'
        assert "project names may use only" in problems_for(tmp_path, text)


class TestLocalRoots:
    @pytest.mark.parametrize("root", ["docs/approved", "./docs", "docs"])
    def test_relative_roots_are_rejected(self, tmp_path: Path, root: str) -> None:
        message = problems_for(tmp_path, project_with(f'local_roots = ["{root}"]'))
        assert "must be an absolute path or start with ~" in message

    def test_parent_segments_are_rejected(self, tmp_path: Path) -> None:
        root = f"{tmp_path.as_posix()}/docs/../secrets"
        assert "must not contain '..'" in problems_for(
            tmp_path, project_with(f'local_roots = ["{root}"]')
        )

    def test_filesystem_root_is_too_broad(self, tmp_path: Path) -> None:
        root = Path(tmp_path.anchor).as_posix()
        assert "too broad" in problems_for(tmp_path, project_with(f'local_roots = ["{root}"]'))

    @pytest.mark.parametrize("root", ["~", "~/"])
    def test_home_folder_is_too_broad(self, tmp_path: Path, root: str) -> None:
        assert "too broad" in problems_for(tmp_path, project_with(f'local_roots = ["{root}"]'))

    def test_parent_of_home_folder_is_too_broad(self, tmp_path: Path) -> None:
        root = Path.home().parent.as_posix()
        assert "too broad" in problems_for(tmp_path, project_with(f'local_roots = ["{root}"]'))

    def test_wrong_type_is_rejected(self, tmp_path: Path) -> None:
        message = problems_for(tmp_path, project_with('local_roots = "not-a-list"'))
        assert "projects.demo.local_roots" in message


class TestSharePointAllowlist:
    def test_valid_prefix_with_spaces_is_accepted(self, tmp_path: Path) -> None:
        url = "https://example.sharepoint.com/sites/Demo/Shared Documents/Approved"
        config = load_text(tmp_path, project_with(f'sharepoint_allow = ["{url}"]'))
        assert config.projects["demo"].sharepoint_allow == [url]

    @pytest.mark.parametrize(
        ("url", "reason"),
        [
            ("http://example.sharepoint.com/sites/Demo", "must start with https://"),
            ("example.sharepoint.com/sites/Demo", "must start with https://"),
            ("https:///sites/Demo", "must include a host"),
            ("https://user:pw@example.sharepoint.com/sites/Demo", "user name or password"),
            ("https://example.sharepoint.com:8443/sites/Demo", "must not include a port"),
            ("https://example.sharepoint.com:port/sites/Demo", "not a valid URL"),
            ("https://example.sharepoint.com/sites/Demo?x=1", "query or fragment"),
            ("https://example.sharepoint.com/sites/Demo#top", "query or fragment"),
            ("https://192.0.2.10/sites/Demo", "not an IP address"),
            ("https://example.sharepoint.com/sites/../Other", "must not contain '..'"),
            ("https://example.sharepoint.com/sites/%2e%2e/Other", "must not contain '..'"),
            ("https://example.sharepoint.com", "must include a site path"),
            ("https://example.sharepoint.com/", "must include a site path"),
        ],
    )
    def test_bad_entries_are_rejected(self, tmp_path: Path, url: str, reason: str) -> None:
        message = problems_for(tmp_path, project_with(f'sharepoint_allow = ["{url}"]'))
        assert reason in message


def synced_folder(local: str, url: str = "https://example.sharepoint.com/sites/Demo/Docs") -> str:
    return (
        f'[projects.demo]\n[[projects.demo.synced_folders]]\nlocal = "{local}"\n'
        f'sharepoint_url = "{url}"\n'
    )


class TestSyncedFolders:
    def test_a_project_can_have_only_synced_folders(self, tmp_path: Path) -> None:
        folder = tmp_path / "OneDrive" / "Demo - Docs"
        folder.mkdir(parents=True)
        url = "https://example.sharepoint.com/sites/Demo/Shared Documents/Approved"
        config = load_text(tmp_path, synced_folder(folder.as_posix(), url))
        [synced] = config.projects["demo"].synced_folders
        assert (synced.local, synced.sharepoint_url) == (folder, url)
        assert config_warnings(config) == []
        scope = config.scope_for("demo")
        assert [(item.local, item.sharepoint_url) for item in scope.synced_folders] == [
            (folder, url)
        ]

    def test_the_folder_follows_the_rules_for_local_roots(self, tmp_path: Path) -> None:
        assert "must be an absolute path" in problems_for(tmp_path, synced_folder("docs"))
        assert "must not contain '..'" in problems_for(
            tmp_path, synced_folder(f"{tmp_path.as_posix()}/a/../b")
        )
        assert "too broad" in problems_for(tmp_path, synced_folder("~"))

    @pytest.mark.parametrize(
        ("url", "reason"),
        [
            ("http://example.sharepoint.com/sites/Demo", "must start with https://"),
            ("https://example.sharepoint.com", "must include a site path"),
            ("https://example.sharepoint.com/sites/Demo?web=1", "query or fragment"),
            ("https://192.0.2.10/sites/Demo", "not an IP address"),
        ],
    )
    def test_the_url_follows_the_rules_for_sharepoint_entries(
        self, tmp_path: Path, url: str, reason: str
    ) -> None:
        message = problems_for(tmp_path, synced_folder(tmp_path.as_posix(), url))
        assert "projects.demo.synced_folders.0.sharepoint_url" in message
        assert reason in message

    def test_unknown_or_missing_keys_are_rejected(self, tmp_path: Path) -> None:
        text = (
            f'[projects.demo]\n[[projects.demo.synced_folders]]\nlocal = "{tmp_path.as_posix()}"\n'
            'url = "https://example.sharepoint.com/sites/Demo"\n'
        )
        message = problems_for(tmp_path, text)
        assert "projects.demo.synced_folders.0.url: unknown setting" in message
        assert "projects.demo.synced_folders.0.sharepoint_url: Field required" in message

    def test_a_folder_not_synced_yet_gives_a_warning(self, tmp_path: Path) -> None:
        missing = tmp_path / "not-synced-yet"
        config = load_text(tmp_path, synced_folder(missing.as_posix()))
        [warning] = config_warnings(config)
        assert warning.startswith("projects.demo.synced_folders: folder not found")
        assert "OneDrive" in warning


class TestOtherSettings:
    @pytest.mark.parametrize(
        "section",
        [
            "[service]\nqdrant_port = 80\n",
            "[service]\nqdrant_port = 70000\n",
            '[service]\nqdrant_port = "6333"\n',
            "[service]\nqdrant_port = 6334\n",
        ],
    )
    def test_bad_ports_are_rejected(
        self, tmp_path: Path, valid_config_text: str, section: str
    ) -> None:
        assert "service" in problems_for(tmp_path, section + valid_config_text)

    @pytest.mark.parametrize("values", ['[".exe"]', '[".MD"]', "[]"])
    def test_bad_extensions_are_rejected(
        self, tmp_path: Path, valid_config_text: str, values: str
    ) -> None:
        section = f"[limits]\nallowed_extensions = {values}\n"
        assert "limits.allowed_extensions" in problems_for(tmp_path, section + valid_config_text)

    def test_parse_time_limit_has_a_default(self, tmp_path: Path, valid_config_text: str) -> None:
        assert load_text(tmp_path, valid_config_text).limits.parse_timeout_seconds == 300

    @pytest.mark.parametrize("seconds", [0, -1, 7200])
    def test_bad_parse_time_limits_are_rejected(
        self, tmp_path: Path, valid_config_text: str, seconds: int
    ) -> None:
        section = f"[limits]\nparse_timeout_seconds = {seconds}\n"
        assert "limits.parse_timeout_seconds" in problems_for(
            tmp_path, section + valid_config_text
        )

    def test_extensions_can_be_narrowed(self, tmp_path: Path, valid_config_text: str) -> None:
        section = '[limits]\nallowed_extensions = [".md"]\n'
        config = load_text(tmp_path, section + valid_config_text)
        assert config.limits.allowed_extensions == [".md"]

    @pytest.mark.parametrize("size", [0, -1, 2000])
    def test_bad_file_limits_are_rejected(
        self, tmp_path: Path, valid_config_text: str, size: int
    ) -> None:
        section = f"[limits]\nmax_file_mb = {size}\n"
        assert "limits.max_file_mb" in problems_for(tmp_path, section + valid_config_text)


class TestServeSettings:
    """default_project, [server] and [sync], added for `irisk-rag serve` (F2)."""

    def test_defaults(self, tmp_path: Path, valid_config_text: str) -> None:
        config = load_text(tmp_path, valid_config_text)
        assert config.default_project is None
        assert config.server.port == 8080
        assert (config.sync.enabled, config.sync.interval_minutes) == (True, 60)

    def test_settings_are_read(self, tmp_path: Path, valid_config_text: str) -> None:
        config = load_text(
            tmp_path,
            'default_project = "demo"\n[server]\nport = 9000\n'
            "[sync]\nenabled = false\ninterval_minutes = 15\n" + valid_config_text,
        )
        assert config.default_project == "demo"
        assert config.server.port == 9000
        assert (config.sync.enabled, config.sync.interval_minutes) == (False, 15)

    def test_default_project_must_be_configured(
        self, tmp_path: Path, valid_config_text: str
    ) -> None:
        problems = problems_for(tmp_path, 'default_project = "other"\n' + valid_config_text)
        assert "default_project must be one of the projects in this file" in problems

    @pytest.mark.parametrize(
        ("section", "expected"),
        [
            ("[server]\nport = 80\n", "server.port: Input should be greater than or equal to 1024"),
            ("[server]\nport = 6333\n", "server.port must differ from Qdrant's ports"),
            ("[server]\nport = 6334\n", "server.port must differ from Qdrant's ports"),
            ('[server]\nport = "8080"\n', "server.port: Input should be a valid integer"),
            ('[server]\nhost = "0.0.0.0"\n', "server.host: unknown setting"),
            ("[sync]\ninterval_minutes = 1\n", "greater than or equal to 5"),
            ("[sync]\ninterval_minutes = 2000\n", "less than or equal to 1440"),
            ('[sync]\nenabled = "yes"\n', "sync.enabled: Input should be a valid boolean"),
        ],
    )
    def test_bad_values_are_rejected(
        self, tmp_path: Path, valid_config_text: str, section: str, expected: str
    ) -> None:
        assert expected in problems_for(tmp_path, section + valid_config_text)

    def test_a_named_project_wins_over_the_default(
        self, tmp_path: Path, valid_config_text: str
    ) -> None:
        config = load_text(tmp_path, 'default_project = "demo"\n' + valid_config_text)
        assert config.resolve_project("other") == "other"  # Callers check it exists.
        assert config.resolve_project(None) == "demo"

    def test_no_project_and_no_default(self, tmp_path: Path, valid_config_text: str) -> None:
        config = load_text(tmp_path, valid_config_text)
        with pytest.raises(ConfigError, match="no default_project"):
            config.resolve_project(None)


class TestReadingTheFile:
    def test_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigNotFoundError):
            load_config(tmp_path / "absent.toml")

    def test_invalid_toml(self, tmp_path: Path) -> None:
        assert "not valid TOML" in problems_for(tmp_path, "[projects\n")

    def test_non_utf8_file(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_bytes(b'[projects.demo]\ndescription = "\xff\xfe"\n')
        with pytest.raises(ConfigError) as caught:
            load_config(path)
        assert not isinstance(caught.value, ConfigNotFoundError)

    def test_every_problem_is_reported_at_once(self, tmp_path: Path) -> None:
        text = 'surprise = 1\n[service]\nqdrant_port = 80\n[projects.demo]\nlocal_roots = ["x"]\n'
        with pytest.raises(ConfigError) as caught:
            load_text(tmp_path, text)
        assert len(caught.value.problems) == 3


class TestProjectScope:
    def test_combines_project_and_limit_settings(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        text = (
            '[limits]\nmax_file_mb = 2\nallowed_extensions = [".md"]\n'
            f'[projects.demo]\nlocal_roots = ["{approved_root.as_posix()}"]\n'
            'sharepoint_allow = ["https://example.sharepoint.com/sites/Demo"]\n'
        )
        scope = load_text(tmp_path, text).scope_for("demo")
        assert scope.project_id == "demo"
        assert scope.local_roots == (approved_root,)
        assert scope.sharepoint_allow == ("https://example.sharepoint.com/sites/Demo",)
        assert scope.allowed_extensions == {".md"}
        assert scope.max_file_bytes == 2 * 1024 * 1024

    def test_unknown_project_names_the_configured_ones(
        self, tmp_path: Path, valid_config_text: str
    ) -> None:
        config = load_text(tmp_path, valid_config_text)
        with pytest.raises(ConfigError, match="Unknown project 'other'.*demo"):
            config.scope_for("other")


class TestHomeFolder:
    def test_override_is_used(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path / "custom"))
        assert home_dir() == tmp_path / "custom"
        assert config_path() == tmp_path / "custom" / "config.toml"

    def test_relative_override_is_rejected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(HOME_ENV_VAR, "relative/folder")
        with pytest.raises(ConfigError, match="absolute path"):
            home_dir()

    def test_blank_override_means_the_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(HOME_ENV_VAR, "  ")
        assert home_dir().name == APP_NAME

    def test_lookup_creates_nothing(self, isolated_home: Path) -> None:
        home_dir()
        assert not isolated_home.exists()

    def test_macos_default_matches_the_plan(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        folder = MacOS(APP_NAME, appauthor=False, roaming=False).user_data_dir
        assert Path(folder).as_posix().endswith(f"Library/Application Support/{APP_NAME}")
