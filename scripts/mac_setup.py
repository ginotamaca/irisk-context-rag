"""Set up the Mac after a new download of the code is copied over the working folder.

Run it from the working folder, ~/irisk-context-rag:

    uv run scripts/mac_setup.py            set up
    uv run scripts/mac_setup.py --tests    set up, then run the three test suites

The settings are in mac-setup.txt, in the same folder. Git ignores it and downloads don't contain
it, so copying a new download over the folder keeps it. The first run writes it, filled in from the
config already on the Mac, and stops so it can be checked.

Every run after that:
1. writes config.toml in the tool's home folder from mac-setup.txt, keeping a copy of the old one
   when it changes,
2. sets up what's missing: the embedding models, copied from .cache/test-models without the
   internet, and Qdrant, downloaded from GitHub (about 30 MB) into the home folder,
3. runs `irisk-rag doctor`,
4. with --tests, runs pytest, -m models and -m qdrant, and prints the last line of each.

It uses the tool's default home folder, so no Terminal window needs an environment variable set.
`uv run` updates .venv first, so `uv sync` isn't needed either.
"""

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from irisk_context_rag.config import (
    CONFIG_FILE_NAME,
    HOME_ENV_VAR,
    MODELS_DIR_NAME,
    AppConfig,
    EmbeddingConfig,
    LimitsConfig,
    ServiceConfig,
    SharePointConfig,
    default_home_dir,
)
from irisk_context_rag.embedding.embedder import ModelSet, ModelsNotReadyError, check_ready
from irisk_context_rag.index.manifest import MANIFEST_FILE
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.setup import installed_problem

REPO = Path(__file__).resolve().parent.parent
SETTINGS_FILE = REPO / "mac-setup.txt"
TEST_MODELS = REPO / ".cache" / "test-models"
SHELL_FILES = (".zshrc", ".zprofile", ".zshenv", ".bash_profile", ".bashrc", ".profile")
# The home folder the core plan's Mac check (M9a) set with IRISK_RAG_HOME, relative to ~.
OLD_CHECK_HOME = Path("irisk-context-rag-check") / "home"

PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
SETTING_NAME = re.compile(r"^[a-z_]+$")
SINGLE = ("project", "description", "tags", "sync_interval_minutes", "api_port")
REPEATED = ("synced_folder", "sharepoint_url", "local_folder", "sharepoint_allow")
DEFAULT_INTERVAL = 60
DEFAULT_PORT = 8080

CONFIG_HEADER = """\
# Written by scripts/mac_setup.py from mac-setup.txt, in the code's folder. Change the settings
# there and run the script again: each run replaces this file, and keeps the old one if it changed.
"""

TEST_RUNS = (("pytest", ()), ("-m models", ("-m", "models")), ("-m qdrant", ("-m", "qdrant")))


class SettingsError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Settings:
    project: str
    description: str = ""
    synced_folders: list[tuple[str, str]] = field(default_factory=list)
    local_folders: list[str] = field(default_factory=list)
    sharepoint_allow: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    sync_interval_minutes: int = DEFAULT_INTERVAL
    api_port: int = DEFAULT_PORT


# Reading mac-setup.txt


def _unquote(value: str) -> str:
    """Drop one pair of quotes around a value, which a pasted path or URL may bring."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1].strip()
    return value


def parse_settings(text: str) -> Settings:
    """Read mac-setup.txt, raising SettingsError with every problem found."""
    single: dict[str, tuple[int, str]] = {}
    repeated: dict[str, list[str]] = {name: [] for name in REPEATED}
    problems: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, equals, value = line.partition("=")
        name = name.strip()
        if not equals or not SETTING_NAME.fullmatch(name):
            problems.append(f"line {number}: needs a setting's name, then =, then its value")
            continue
        value = _unquote(value.strip())
        if any(ord(char) < 32 or ord(char) == 127 for char in value):
            problems.append(f"line {number}: has a control character, such as a tab")
            continue
        if name in REPEATED:
            if value:
                repeated[name].append(value)
        elif name in SINGLE:
            if name in single:
                problems.append(f"line {number}: {name} is already set on line {single[name][0]}")
            else:
                single[name] = (number, value)
        else:
            problems.append(f"line {number}: {name} isn't one of this script's settings")

    def value_of(name: str) -> str:
        return single.get(name, (0, ""))[1]

    project = value_of("project")
    if not project:
        problems.append("project: missing. It's your project's ID, such as my-project")
    elif not PROJECT_ID.fullmatch(project):
        problems.append(
            "project: may use only lowercase letters, digits, '-' and '_', "
            "and must start with a letter or digit"
        )
    folders, urls = repeated["synced_folder"], repeated["sharepoint_url"]
    if len(folders) != len(urls):
        problems.append(
            f"synced_folder and sharepoint_url come in pairs, but there are {len(folders)} "
            f"synced_folder line(s) and {len(urls)} sharepoint_url line(s)"
        )
    numbers: dict[str, int] = {}
    for name, default in (("sync_interval_minutes", DEFAULT_INTERVAL), ("api_port", DEFAULT_PORT)):
        raw_number = value_of(name)
        if not raw_number:
            numbers[name] = default
        elif raw_number.isdecimal():
            numbers[name] = int(raw_number)
        else:
            problems.append(f"{name}: must be a whole number, such as {default}")
    if problems:
        raise SettingsError(problems)
    return Settings(
        project=project,
        description=value_of("description"),
        synced_folders=list(zip(folders, urls, strict=True)),
        local_folders=repeated["local_folder"],
        sharepoint_allow=repeated["sharepoint_allow"],
        tags=[tag.strip() for tag in value_of("tags").split(",") if tag.strip()],
        sync_interval_minutes=numbers["sync_interval_minutes"],
        api_port=numbers["api_port"],
    )


# Writing config.toml


def _toml(value: str) -> str:
    # A JSON string is a valid TOML basic string: both escape quotes, backslashes and control
    # characters the same way, and parse_settings already refused the control characters.
    return json.dumps(value, ensure_ascii=False)


def _toml_list(values: list[str]) -> str:
    return "[" + ", ".join(_toml(value) for value in values) + "]"


def render_config(settings: Settings) -> str:
    """Return config.toml's text. parse_settings checked the project ID, so it's a bare key."""
    project = settings.project
    lines = [
        CONFIG_HEADER,
        f"default_project = {_toml(project)}",
        "",
        "[server]",
        f"port = {settings.api_port}",
        "",
        "[sync]",
        f"interval_minutes = {settings.sync_interval_minutes}",
        "",
        f"[projects.{project}]",
    ]
    if settings.description:
        lines.append(f"description = {_toml(settings.description)}")
    if settings.local_folders:
        lines.append(f"local_roots = {_toml_list(settings.local_folders)}")
    if settings.sharepoint_allow:
        lines.append(f"sharepoint_allow = {_toml_list(settings.sharepoint_allow)}")
    if settings.tags:
        lines.append(f"tags = {_toml_list(settings.tags)}")
    for local, url in settings.synced_folders:
        lines += [
            "",
            f"[[projects.{project}.synced_folders]]",
            f"local = {_toml(local)}",
            f"sharepoint_url = {_toml(url)}",
        ]
    return "\n".join(lines) + "\n"


def _setting_name(location: tuple[Any, ...]) -> str:
    """Name the line of mac-setup.txt that a problem in config.toml comes from."""
    match location:
        case ("server", "port"):
            return "api_port"
        case ("sync", "interval_minutes"):
            return "sync_interval_minutes"
        case ("projects", _, "synced_folders", int() as index, "local"):
            return f"synced_folder {index + 1}"
        case ("projects", _, "synced_folders", int() as index, "sharepoint_url"):
            return f"sharepoint_url {index + 1}"
        case ("projects", _, "local_roots", *_):
            return "local_folder"
        case ("projects", _, "sharepoint_allow", *_):
            return "sharepoint_allow"
        case ("projects", _, "tags", *_):
            return "tags"
        case ("projects", *_):
            return "project"
        case _:
            return "settings"


_PLAIN_MESSAGES = {
    "must list at least one local root, synced folder or SharePoint location": (
        "needs at least one synced_folder, local_folder or sharepoint_allow line"
    ),
    "server.port must differ from Qdrant's ports in [service]": (
        "api_port must differ from 6333 and 6334, which Qdrant uses"
    ),
}


def build_config(settings: Settings) -> tuple[str, AppConfig]:
    """Return config.toml's text and the config it gives, checked exactly as the tool checks it."""
    text = render_config(settings)
    try:
        return text, AppConfig.model_validate(tomllib.loads(text))
    except ValidationError as exc:
        problems = []
        # include_input=False keeps the values, which can be private, out of the messages.
        for error in exc.errors(include_input=False):
            message = error["msg"].removeprefix("Value error, ")
            plain = _PLAIN_MESSAGES.get(message, message)
            # A problem between settings, such as the port, comes with no location, and names them.
            problems.append(f"{_setting_name(error['loc'])}: {plain}" if error["loc"] else plain)
        raise SettingsError(problems) from None


def write_config(home: Path, text: str) -> tuple[str, Path | None]:
    """Write config.toml if it changes. Returns created, updated or unchanged, and the backup."""
    config = home / CONFIG_FILE_NAME
    new = text.encode("utf-8")
    old = config.read_bytes() if config.is_file() else None
    if old == new:
        return "unchanged", None
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = None
    if old is not None:
        backup = home / f"config-before-{datetime.now():%Y-%m-%d-%H%M%S}.toml"
        shutil.copy2(config, backup)
    partial = config.with_name(config.name + ".new")
    partial.write_bytes(new)
    os.replace(partial, config)
    return ("updated" if old is not None else "created"), backup


# The first run: mac-setup.txt from the config already on this Mac


def _same_as_default(value: Any, default: BaseModel) -> bool:
    try:
        given = type(default).model_validate(value).model_dump()
    except ValidationError:
        return False
    expected = default.model_dump()
    for dumped in (given, expected):
        for key, item in dumped.items():
            if isinstance(item, list):
                dumped[key] = sorted(map(str, item))
    return given == expected


def values_from_config(data: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Read the settings mac-setup.txt holds from an existing config, and name what it can't."""
    projects = data.get("projects")
    if not isinstance(projects, dict) or not projects:
        return {}, []
    default = data.get("default_project")
    named = isinstance(default, str) and default in projects
    project_id = default if named else next(iter(projects))
    project = projects[project_id] if isinstance(projects[project_id], dict) else {}

    def strings(value: Any) -> list[str]:
        return [str(item) for item in value] if isinstance(value, list) else []

    def section(name: str) -> dict[str, Any]:
        value = data.get(name)
        return value if isinstance(value, dict) else {}

    values = {
        "project": project_id,
        "description": str(project.get("description", "")),
        "synced_folders": [
            (str(folder.get("local", "")), str(folder.get("sharepoint_url", "")))
            for folder in project.get("synced_folders", [])
            if isinstance(folder, dict)
        ],
        "local_folders": strings(project.get("local_roots")),
        "sharepoint_allow": strings(project.get("sharepoint_allow")),
        "tags": strings(project.get("tags")),
        "sync_interval_minutes": section("sync").get("interval_minutes", DEFAULT_INTERVAL),
        "api_port": section("server").get("port", DEFAULT_PORT),
    }
    left_out = [f"project {other}" for other in projects if other != project_id]
    defaults: dict[str, BaseModel] = {
        "service": ServiceConfig(),
        "embedding": EmbeddingConfig(),
        "limits": LimitsConfig(),
        "sharepoint": SharePointConfig(),
    }
    for name, default_section in defaults.items():
        if name in data and not _same_as_default(data[name], default_section):
            left_out.append(f"[{name}]")
    if section("sync").get("enabled", True) is not True:
        left_out.append("[sync] enabled = false")
    return values, left_out


def settings_text(values: dict[str, Any]) -> str:
    """Return mac-setup.txt, filled in with the values given and blank where there are none."""

    def lines_for(name: str, items: list[str], example: str) -> str:
        if items:
            return "\n".join(f"{name} = {item}" for item in items)
        return f"# {name} = {example}"

    folders = values.get("synced_folders") or [("", "")]
    pairs = "\n\n".join(
        f"synced_folder = {local}\nsharepoint_url = {url}" for local, url in folders
    )
    local_folders = lines_for(
        "local_folder", values.get("local_folders") or [], "/Users/you/Documents/approved"
    )
    tags = values.get("tags") or []
    tags_line = f"tags = {', '.join(tags)}" if tags else "# tags = architecture, payments"
    allowed = lines_for(
        "sharepoint_allow",
        values.get("sharepoint_allow") or [],
        "https://tenant.sharepoint.com/sites/Site/Shared Documents/Approved",
    )
    return f"""\
# Settings for scripts/mac_setup.py. Each run writes the tool's config.toml from them, so change
# them here rather than in config.toml. One setting per line, as name = value, with no quotes.
# Lines that start with # are notes. Git ignores this file, so it stays on this Mac.

# Your project's ID: lowercase letters, digits, - and _. Commands and the API use this project
# when none is named.
project = {values.get("project", "")}

# A few words on what the project covers. Optional.
description = {values.get("description", "")}

# A folder the OneDrive app syncs from SharePoint: in Finder, right-click it, hold Option and
# choose Copy "..." as Pathname. On the line after it, sharepoint_url is the same folder in
# SharePoint, as step 5 of docs/guides/f1-mac-check.md explains. For more folders, repeat the pair.
{pairs}

# Optional. A folder of approved documents for `irisk-rag ingest`, one line per folder.
{local_folders}

# Optional. Tags on every document of the project, separated by commas.
{tags_line}

# Optional. A SharePoint location approved for a later milestone (F5), one line per location.
{allowed}

# Minutes from the end of one scheduled sync to the start of the next, while `irisk-rag serve`
# runs: 5 to 1440.
sync_interval_minutes = {values.get("sync_interval_minutes", DEFAULT_INTERVAL)}

# The port of the API that `irisk-rag serve` runs, on this Mac only.
api_port = {values.get("api_port", DEFAULT_PORT)}
"""


# Finding home folders and IRISK_RAG_HOME


def _user_home() -> Path:
    return Path.home()


def shown(path: Path) -> str:
    """A path as it's easiest to read, with ~ for the user's home folder."""
    try:
        return "~/" + path.relative_to(_user_home()).as_posix()
    except ValueError:
        return str(path)


def other_homes(default: Path) -> list[Path]:
    """Home folders this Mac may have used before, other than the default one."""
    candidates = []
    variable = os.environ.get(HOME_ENV_VAR, "").strip()
    if variable:
        candidates.append(Path(variable).expanduser())
    candidates.append(_user_home() / OLD_CHECK_HOME)
    found: list[Path] = []
    for path in candidates:
        if path.resolve() != default.resolve() and path.is_dir() and path not in found:
            found.append(path)
    return found


def home_contents(home: Path) -> list[str]:
    present = {
        "config": (home / CONFIG_FILE_NAME).is_file(),
        "models": (home / MODELS_DIR_NAME).is_dir(),
        "Qdrant": ServicePaths(home).binary.is_file(),
        "index": (ServicePaths(home).state / MANIFEST_FILE).is_file(),
    }
    return [name for name, there in present.items() if there]


def shell_files_setting_home() -> list[str]:
    """The lines of shell startup files that set IRISK_RAG_HOME for every new window."""
    found = []
    for name in SHELL_FILES:
        try:
            text = (_user_home() / name).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if HOME_ENV_VAR in line and not line.lstrip().startswith("#"):
                found.append(f"~/{name}, line {number}")
    return found


def home_variable_warnings(default: Path) -> list[str]:
    warnings = []
    variable = os.environ.get(HOME_ENV_VAR, "").strip()
    if variable:
        warnings.append(
            f"{HOME_ENV_VAR} is set in this Terminal window, so irisk-rag commands typed here use "
            f"{variable} instead of {shown(default)}. Run: unset {HOME_ENV_VAR}"
        )
    for place in shell_files_setting_home():
        warnings.append(
            f"{place} sets {HOME_ENV_VAR}, so every new Terminal window does too. "
            "Delete that line, or put # in front of it."
        )
    return warnings


# Running the tool and the tests


def _environment() -> dict[str, str]:
    """This environment, without IRISK_RAG_HOME, so the tool uses its default home folder."""
    environment = {key: value for key, value in os.environ.items() if key != HOME_ENV_VAR}
    environment["PYTHONUTF8"] = "1"
    return environment


def run_tool(*args: str) -> int:
    command = [sys.executable, "-m", "irisk_context_rag", *args]
    return subprocess.run(command, cwd=REPO, env=_environment(), check=False).returncode


def run_pytest(*args: str) -> tuple[int, str]:
    """Run pytest, showing its output as it comes, and return its exit code and last line."""
    process = subprocess.Popen(
        [sys.executable, "-m", "pytest", *args],
        cwd=REPO,
        env=_environment(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    last = ""
    assert process.stdout is not None
    for line in process.stdout:
        print(line, end="", flush=True)
        if line.strip():
            last = line.strip()
    return process.wait(), last


def set_up_models(home: Path, models: ModelSet) -> bool:
    try:
        check_ready(home / MODELS_DIR_NAME, models)
    except ModelsNotReadyError:
        pass
    else:
        print("Models: set up.")
        return True
    if not TEST_MODELS.is_dir():
        print(
            "Models: not set up, and there's no .cache/test-models to copy them from. Copy a "
            "models folder from another computer, then run: "
            "uv run irisk-rag setup models --from <that folder>"
        )
        return False
    print("Models: not set up, so copying them from .cache/test-models, without the internet.")
    return run_tool("setup", "models", "--from", str(TEST_MODELS)) == 0


def set_up_qdrant(home: Path) -> bool:
    if installed_problem(ServicePaths(home)) is None:
        print("Qdrant: set up.")
        return True
    print(
        "Qdrant: not set up, or not the version this code uses, so downloading it from GitHub "
        f"(about 30 MB) into {shown(home / 'bin')}."
    )
    return run_tool("setup", "qdrant") == 0


# The two kinds of run


def first_run(home: Path) -> int:
    """Write mac-setup.txt from the config already on this Mac, and stop for it to be checked."""
    # The folder this window already uses comes first, then the default, then the M9a check's.
    variable = os.environ.get(HOME_ENV_VAR, "").strip()
    sources = [Path(variable).expanduser()] if variable else []
    sources += [home, _user_home() / OLD_CHECK_HOME]
    values: dict[str, Any] = {}
    left_out: list[str] = []
    source = None
    for candidate in sources:
        try:
            data = tomllib.loads((candidate / CONFIG_FILE_NAME).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        values, left_out = values_from_config(data)
        if values:
            source = candidate / CONFIG_FILE_NAME
            break
    SETTINGS_FILE.write_text(settings_text(values), encoding="utf-8")
    print(f"Wrote {shown(SETTINGS_FILE)}, for your settings.")
    if source is not None:
        print(f"It's filled in from {shown(source)}.")
        if left_out:
            print(
                "That config also has these, which mac-setup.txt doesn't hold, so the config this "
                f"script writes won't have them: {', '.join(left_out)}."
            )
    else:
        print("No config was found to fill it in from: fill in project, synced_folder and")
        print("sharepoint_url.")
    print("Check it in a text editor, then run this again: uv run scripts/mac_setup.py")
    return 0


def setup_run(home: Path, run_tests: bool) -> int:
    try:
        # utf-8-sig drops the byte-order mark some editors add at the start.
        settings = parse_settings(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
        text, config = build_config(settings)
    except (OSError, UnicodeDecodeError) as exc:
        print(f"Can't read {shown(SETTINGS_FILE)}: {exc}. Nothing was changed.")
        return 1
    except SettingsError as exc:
        print(f"{shown(SETTINGS_FILE)} needs fixing. Nothing was changed:")
        for problem in exc.problems:
            print(f"  - {problem}")
        return 1

    outcome, backup = write_config(home, text)
    config_file = shown(home / CONFIG_FILE_NAME)
    if outcome == "unchanged":
        print(f"Config: {config_file} already has these settings.")
    else:
        print(f"Config: {outcome} {config_file} from {SETTINGS_FILE.name}.")
        if backup is not None:
            print(f"  The old one is kept as {shown(backup)}.")
            print("  If irisk-rag serve is running, stop it with Ctrl+C and start it again.")

    models = ModelSet(config.embedding.dense_model, config.embedding.sparse_model)
    ready = set_up_models(home, models)
    ready = set_up_qdrant(home) and ready
    print("\nirisk-rag doctor:")
    run_tool("doctor")

    results = []
    if run_tests:
        for label, args in TEST_RUNS:
            print(f"\nuv run pytest {' '.join(args)}".rstrip() + ":")
            code, last = run_pytest(*args)
            results.append((label, code, last))

    print()
    for place in other_homes(home):
        contents = home_contents(place)
        if contents:
            print(
                f"Note: {shown(place)} is an older home folder ({', '.join(contents)}). This "
                "script doesn't use it. Delete it once you no longer need it."
            )
    for warning in home_variable_warnings(home):
        print(f"Warning: {warning}")
    print(f"Home folder: {shown(home)}")
    print(f"Project: {settings.project}, which commands use when none is named.")
    print(
        f"Synced folders: {len(settings.synced_folders)}. "
        f"Local folders: {len(settings.local_folders)}. "
        f"Scheduled sync: {settings.sync_interval_minutes} min. API port: {settings.api_port}."
    )
    if results:
        print("\nFor the check's results:")
        print("1. pytest, -m models, -m qdrant (last line of each):")
        for label, _code, last in results:
            print(f"   {label}: {last}")
    failed = not ready or any(code != 0 for _label, code, _last in results)
    print("\nSome of it didn't work: see above." if failed else "\nReady.")
    print("In a new Terminal window, start with: cd ~/irisk-context-rag")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="uv run scripts/mac_setup.py",
        description="Set up the Mac from mac-setup.txt after a new download of the code.",
    )
    parser.add_argument(
        "--tests",
        action="store_true",
        help="then run pytest, -m models and -m qdrant, and print the last line of each",
    )
    args = parser.parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        # Each line goes out at once, so it stays in order with the tool's and pytest's output.
        sys.stdout.reconfigure(line_buffering=True)
    home = default_home_dir()
    if not SETTINGS_FILE.exists():
        return first_run(home)
    return setup_run(home, args.tests)


if __name__ == "__main__":
    sys.exit(main())
