"""Read-only checks of this machine and the config. Nothing here changes anything."""

import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Literal

from irisk_context_rag.config import (
    ConfigError,
    ConfigNotFoundError,
    EmbeddingConfig,
    config_path,
    config_warnings,
    home_dir,
    load_config,
    models_dir,
)
from irisk_context_rag.embedding.embedder import SETUP_COMMAND, ModelSet, read_ready_file
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.setup import (
    QDRANT_VERSION,
    QdrantSetupError,
    installed_problem,
    read_binary_record,
    this_machine_asset,
)
from irisk_context_rag.service.setup import SETUP_COMMAND as QDRANT_SETUP_COMMAND

Status = Literal["ok", "info", "warn", "fail"]

MIN_MACOS_MAJOR = 14  # The newest onnxruntime Mac packages need macOS 14 or later.


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str


def python_check() -> Check:
    return Check("python", "ok", platform.python_version())


def platform_check(system: str, machine: str, mac_version: str) -> Check:
    if system == "darwin":
        label = f"macOS {mac_version} on {machine}"
        if machine != "arm64":
            return Check("platform", "warn", f"{label}: Apple Silicon is the supported target")
        major = mac_version.split(".")[0]
        if not major.isdigit() or int(major) < MIN_MACOS_MAJOR:
            return Check(
                "platform", "warn", f"{label}: macOS {MIN_MACOS_MAJOR} or later is the target"
            )
        return Check("platform", "ok", f"{label}: the supported target")
    if system == "win32":
        return Check("platform", "info", "Windows: development only, the tool runs on macOS")
    return Check("platform", "warn", f"{system}: not a supported platform, the tool runs on macOS")


def uv_check() -> Check:
    uv = shutil.which("uv")
    if uv is None:
        return Check("uv", "warn", "not found on PATH, and it's needed to install updates")
    try:
        result = subprocess.run(
            [uv, "--version"], capture_output=True, text=True, timeout=10, check=True
        )
    except (OSError, subprocess.SubprocessError):
        return Check("uv", "warn", "found on PATH, but it couldn't report its version")
    return Check("uv", "ok", result.stdout.strip())


def home_check() -> Check:
    try:
        home = home_dir()
    except ConfigError as exc:
        return Check("home", "fail", exc.message)
    state = "exists" if home.is_dir() else "not created yet"
    return Check("home", "info", f"{home} ({state})")


def config_check() -> Check:
    try:
        path = config_path()
        config = load_config(path)
    except ConfigNotFoundError as exc:
        return Check("config", "info", f"{exc.message}. Needed before ingesting documents.")
    except ConfigError as exc:
        return Check("config", "fail", f"{exc.message}. Run: irisk-rag config validate")
    projects = ", ".join(sorted(config.projects))
    warnings = config_warnings(config)
    if warnings:
        return Check(
            "config",
            "warn",
            f"valid, {len(warnings)} warning(s). Projects: {projects}. "
            "Run: irisk-rag config validate",
        )
    return Check("config", "ok", f"valid. Projects: {projects}")


def models_check() -> Check:
    """Report whether setup finished for the configured models. Reads the record, not the models."""
    try:
        folder = models_dir()
        embedding = load_config(config_path()).embedding
    except ConfigNotFoundError:
        embedding = EmbeddingConfig()
    except ConfigError:
        return Check("models", "info", "can't check until the config problem above is fixed")
    wanted = ModelSet(dense=embedding.dense_model, sparse=embedding.sparse_model)
    ready = read_ready_file(folder)
    if ready is None:
        return Check(
            "models", "info", f"not set up yet. Needed before indexing. Run: {SETUP_COMMAND}"
        )
    if ready != wanted:
        return Check(
            "models",
            "warn",
            f"set up for {ready.dense} and {ready.sparse}, but the config names "
            f"{wanted.dense} and {wanted.sparse}. Run: {SETUP_COMMAND}",
        )
    return Check("models", "ok", f"{ready.dense} and {ready.sparse}")


def qdrant_check() -> Check:
    """Report whether the pinned Qdrant binary is set up. Reads the record, not the binary."""
    try:
        paths = ServicePaths(home_dir())
    except ConfigError:
        return Check("qdrant", "info", "can't check until the home problem above is fixed")
    try:
        this_machine_asset()
    except QdrantSetupError as exc:
        return Check("qdrant", "warn", str(exc))
    problem = installed_problem(paths)
    if problem is None:
        return Check("qdrant", "ok", f"{QDRANT_VERSION} set up. For the service: irisk-rag status")
    if read_binary_record(paths) is None:
        return Check(
            "qdrant", "info", f"not set up yet. Needed before starting. Run: {QDRANT_SETUP_COMMAND}"
        )
    return Check("qdrant", "warn", problem)


def disk_encryption_check(system: str) -> Check | None:
    """Report FileVault status, because the index stores document text unencrypted."""
    if system != "darwin":
        return None
    unknown = Check("filevault", "warn", "couldn't read FileVault status")
    try:
        result = subprocess.run(
            ["fdesetup", "status"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return unknown
    if "FileVault is On" in result.stdout:
        return Check("filevault", "ok", "on")
    if "FileVault is Off" in result.stdout:
        return Check(
            "filevault",
            "warn",
            "off: indexed document text would sit unencrypted on disk. "
            "Turn it on in System Settings > Privacy & Security.",
        )
    return unknown


def run_checks() -> list[Check]:
    checks = [
        python_check(),
        platform_check(sys.platform, platform.machine(), platform.mac_ver()[0]),
        uv_check(),
        home_check(),
        config_check(),
        models_check(),
        qdrant_check(),
        disk_encryption_check(sys.platform),
    ]
    return [check for check in checks if check is not None]
