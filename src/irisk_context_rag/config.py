"""Locate, load and validate config.toml.

Nothing here creates files or folders. Validation errors name the setting but never echo its
value, because config can hold private paths and URLs that shouldn't end up in logs or transcripts.
"""

import ipaddress
import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import unquote, urlsplit

from platformdirs import user_data_dir
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from irisk_context_rag.models import ProjectScope, SyncedFolder

APP_NAME = "irisk-context-rag"
HOME_ENV_VAR = "IRISK_RAG_HOME"
CONFIG_FILE_NAME = "config.toml"
MODELS_DIR_NAME = "models"
SUPPORTED_EXTENSIONS = frozenset({".md", ".txt", ".pdf", ".docx"})

_PROJECT_ID = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_TAG = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
TAG_RULE = (
    "tags may use only lowercase letters, digits, '-' and '_', must start with a letter or digit, "
    "and have at most 64 characters"
)


class ConfigError(Exception):
    """The config can't be used. `problems` lists each issue in plain language."""

    def __init__(self, message: str, problems: list[str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.problems = problems or []


class ConfigNotFoundError(ConfigError):
    """No config file exists yet, which is normal on a fresh machine."""


def _check_local_root(value: str) -> Path:
    """Return an approved folder as an absolute path, refusing anything vague or too broad."""
    raw = Path(value)
    if ".." in raw.parts:
        raise ValueError("must not contain '..'")
    try:
        expanded = raw.expanduser()
    except RuntimeError:
        raise ValueError("uses a ~ home folder that can't be found") from None
    if not expanded.is_absolute():
        raise ValueError("must be an absolute path or start with ~")
    # A root that contains the home folder would approve every personal file on the machine.
    if Path.home().resolve().is_relative_to(expanded.resolve()):
        raise ValueError("is too broad: it contains your whole home folder")
    return expanded


def check_tag(value: str) -> str:
    """Return a tag if it's valid. Search filters match tags exactly, so there's one spelling."""
    if not _TAG.fullmatch(value):
        raise ValueError(TAG_RULE)
    return value


def _check_sharepoint_prefix(value: str) -> str:
    """Refuse allowlist entries that are malformed or too broad. M10 adds the full URL matching."""
    if any(ord(char) < 32 for char in value):
        raise ValueError("must not contain control characters")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ValueError("is not a valid URL") from None
    if parts.scheme != "https":
        raise ValueError("must start with https://")
    if not parts.hostname:
        raise ValueError("must include a host")
    if parts.username or parts.password:
        raise ValueError("must not include a user name or password")
    if port is not None:
        raise ValueError("must not include a port")
    if parts.query or parts.fragment:
        raise ValueError("must not include a query or fragment")
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        pass
    else:
        raise ValueError("must use a host name, not an IP address")
    if ".." in unquote(parts.path).split("/"):
        raise ValueError("must not contain '..'")
    if not parts.path.strip("/"):
        raise ValueError("is too broad: it must include a site path")
    return value


class _StrictModel(BaseModel):
    # extra="forbid" makes unknown keys errors; strict stops "6333" being accepted as a number.
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ServiceConfig(_StrictModel):
    qdrant_port: Annotated[int, Field(ge=1024, le=65535)] = 6333
    qdrant_grpc_port: Annotated[int, Field(ge=1024, le=65535)] = 6334

    @model_validator(mode="after")
    def _ports_differ(self) -> "ServiceConfig":
        if self.qdrant_port == self.qdrant_grpc_port:
            raise ValueError("qdrant_port and qdrant_grpc_port must be different")
        return self


class EmbeddingConfig(_StrictModel):
    dense_model: Annotated[str, Field(min_length=1)] = "BAAI/bge-small-en-v1.5"
    sparse_model: Annotated[str, Field(min_length=1)] = "Qdrant/bm25"


class LimitsConfig(_StrictModel):
    max_file_mb: Annotated[int, Field(gt=0, le=1024)] = 50
    parse_timeout_seconds: Annotated[int, Field(gt=0, le=3600)] = 300
    allowed_extensions: list[str] = sorted(SUPPORTED_EXTENSIONS)

    @field_validator("allowed_extensions")
    @classmethod
    def _extensions_supported(cls, values: list[str]) -> list[str]:
        if not values:
            raise ValueError("must list at least one extension")
        unsupported = sorted(set(values) - SUPPORTED_EXTENSIONS)
        if unsupported:
            supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
            raise ValueError(f"supports only {supported} (lowercase)")
        return values


class SyncedFolderConfig(_StrictModel):
    """A folder the OneDrive app syncs from SharePoint, and the SharePoint folder it mirrors."""

    local: Path
    sharepoint_url: str

    @field_validator("local", mode="before")
    @classmethod
    def _validate_local(cls, value: Any) -> Any:
        return _check_local_root(value) if isinstance(value, str) else value

    @field_validator("sharepoint_url")
    @classmethod
    def _validate_sharepoint_url(cls, value: str) -> str:
        return _check_sharepoint_prefix(value)


class ProjectConfig(_StrictModel):
    description: str = ""
    local_roots: list[Path] = []
    synced_folders: list[SyncedFolderConfig] = []
    sharepoint_allow: list[str] = []
    tags: list[str] = []

    @field_validator("local_roots", mode="before")
    @classmethod
    def _validate_local_roots(cls, values: Any) -> Any:
        if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
            return values  # Let the type check report it.
        return [_check_local_root(value) for value in values]

    @field_validator("sharepoint_allow")
    @classmethod
    def _validate_sharepoint_allow(cls, values: list[str]) -> list[str]:
        return [_check_sharepoint_prefix(value) for value in values]

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, values: list[str]) -> list[str]:
        return [check_tag(value) for value in values]

    @model_validator(mode="after")
    def _has_a_source(self) -> "ProjectConfig":
        if not self.local_roots and not self.synced_folders and not self.sharepoint_allow:
            raise ValueError(
                "must list at least one local root, synced folder or SharePoint location"
            )
        return self


class SharePointConfig(_StrictModel):
    tenant_id: str = ""
    client_id: str = ""


class ServerConfig(_StrictModel):
    """`irisk-rag serve`. It listens on 127.0.0.1 only: the address isn't a setting."""

    port: Annotated[int, Field(ge=1024, le=65535)] = 8080


class SyncConfig(_StrictModel):
    """The sync that `irisk-rag serve` runs on a schedule, for projects with synced folders."""

    enabled: bool = True
    # At least 5 minutes: each run loads the models and checks every file in the folders.
    interval_minutes: Annotated[int, Field(ge=5, le=1440)] = 60


class AppConfig(_StrictModel):
    default_project: str | None = None  # Used when a command or API call names no project.
    service: ServiceConfig = ServiceConfig()
    server: ServerConfig = ServerConfig()
    sync: SyncConfig = SyncConfig()
    embedding: EmbeddingConfig = EmbeddingConfig()
    limits: LimitsConfig = LimitsConfig()
    sharepoint: SharePointConfig = SharePointConfig()
    projects: dict[str, ProjectConfig]

    @field_validator("projects")
    @classmethod
    def _validate_projects(cls, projects: dict[str, ProjectConfig]) -> dict[str, ProjectConfig]:
        if not projects:
            raise ValueError("must define at least one project")
        for name in projects:
            if not _PROJECT_ID.fullmatch(name):
                raise ValueError(
                    "project names may use only lowercase letters, digits, '-' and '_', "
                    "and must start with a letter or digit"
                )
        return projects

    @model_validator(mode="after")
    def _defaults_fit(self) -> "AppConfig":
        if self.default_project is not None and self.default_project not in self.projects:
            raise ValueError("default_project must be one of the projects in this file")
        if self.server.port in (self.service.qdrant_port, self.service.qdrant_grpc_port):
            raise ValueError("server.port must differ from Qdrant's ports in [service]")
        return self

    def resolve_project(self, project_id: str | None) -> str:
        """Return the project asked for or, when none is, default_project. Raises ConfigError
        when there's neither. An unknown project is returned as is, for the caller to check."""
        if project_id is not None:
            return project_id
        if self.default_project is None:
            raise ConfigError("No project was named, and config.toml has no default_project")
        return self.default_project

    def scope_for(self, project_id: str) -> ProjectScope:
        """Return what a project may ingest, raising ConfigError for an unknown project."""
        project = self.projects.get(project_id)
        if project is None:
            known = ", ".join(sorted(self.projects))
            raise ConfigError(f"Unknown project '{project_id}'. Configured projects: {known}")
        return ProjectScope(
            project_id=project_id,
            local_roots=tuple(project.local_roots),
            sharepoint_allow=tuple(project.sharepoint_allow),
            allowed_extensions=frozenset(self.limits.allowed_extensions),
            max_file_bytes=self.limits.max_file_mb * 1024 * 1024,
            synced_folders=tuple(
                SyncedFolder(folder.local, folder.sharepoint_url)
                for folder in project.synced_folders
            ),
        )


def default_home_dir() -> Path:
    """Return the operating system's app-data folder for this tool, used without IRISK_RAG_HOME."""
    return Path(user_data_dir(APP_NAME, appauthor=False, roaming=False))


def home_dir() -> Path:
    """Return the folder for config and data, without creating it."""
    override = os.environ.get(HOME_ENV_VAR, "").strip()
    if not override:
        return default_home_dir()
    try:
        path = Path(override).expanduser()
    except RuntimeError:
        raise ConfigError(f"{HOME_ENV_VAR} uses a ~ home folder that can't be found") from None
    if not path.is_absolute():
        raise ConfigError(f"{HOME_ENV_VAR} must be an absolute path or start with ~")
    return path


def config_path() -> Path:
    return home_dir() / CONFIG_FILE_NAME


def models_dir() -> Path:
    """Return the folder for the embedding models, without creating it."""
    return home_dir() / MODELS_DIR_NAME


def _describe(error: Mapping[str, Any]) -> str:
    location = ".".join(str(part) for part in error["loc"]) or "config"
    if error["type"] == "extra_forbidden":
        return f"{location}: unknown setting"
    return f"{location}: {error['msg'].removeprefix('Value error, ')}"


def load_config(path: Path) -> AppConfig:
    """Read and validate a config file, raising ConfigError with every problem found."""
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        raise ConfigNotFoundError(f"No config file at {path}") from None
    except OSError as exc:
        raise ConfigError(f"Can't read {path}: {exc.strerror}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path} is not valid UTF-8 text") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from None

    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        # include_input=False keeps config values out of the errors shown to the user.
        problems = [_describe(error) for error in exc.errors(include_input=False)]
        raise ConfigError(f"Invalid config in {path}", problems) from None


def config_warnings(config: AppConfig) -> list[str]:
    """Return problems that don't make the config invalid, such as a folder not created yet."""
    missing_roots = [
        f"projects.{name}.local_roots: folder doesn't exist yet: {root}"
        for name, project in config.projects.items()
        for root in project.local_roots
        if not root.is_dir()
    ]
    missing_synced = [
        f"projects.{name}.synced_folders: folder not found, so check the OneDrive app syncs it: "
        f"{folder.local}"
        for name, project in config.projects.items()
        for folder in project.synced_folders
        if not folder.local.is_dir()
    ]
    return missing_roots + missing_synced
