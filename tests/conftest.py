import builtins
import io
import os
import shutil
import socket
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from irisk_context_rag.config import HOME_ENV_VAR, EmbeddingConfig
from irisk_context_rag.embedding.download import download_models
from irisk_context_rag.embedding.embedder import ModelSet, read_ready_file
from irisk_context_rag.models import FetchedDocument, ProjectScope, SourceItem
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import start_service, stop_service
from irisk_context_rag.service.setup import binary_intact, install_qdrant, this_machine_asset

REPO_ROOT = Path(__file__).resolve().parent.parent
ALL_EXTENSIONS = frozenset({".md", ".txt", ".pdf", ".docx"})
DEFAULT_MODELS = ModelSet(EmbeddingConfig().dense_model, EmbeddingConfig().sparse_model)
TEST_MODELS_DIR = REPO_ROOT / ".cache" / "test-models"  # Ignored by git.
TEST_QDRANT_DIR = REPO_ROOT / ".cache" / "test-qdrant"  # Ignored by git.


def make_document(content: str | bytes, file_type: str = ".md") -> FetchedDocument:
    """Wrap synthetic content as if a connector had fetched it."""
    data = content.encode("utf-8") if isinstance(content, str) else content
    item = SourceItem(
        source_type="local",
        source_key=f"/synthetic/doc{file_type}",
        locator=f"/synthetic/doc{file_type}",
        display_path=f"doc{file_type}",
        file_type=file_type,
        size_bytes=len(data),
        modified_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return FetchedDocument(item, data, "synthetic-hash")


def make_scope(
    *roots: Path,
    extensions: frozenset[str] = ALL_EXTENSIONS,
    max_file_bytes: int = 1024 * 1024,
) -> ProjectScope:
    return ProjectScope(
        project_id="demo",
        local_roots=roots,
        sharepoint_allow=(),
        allowed_extensions=extensions,
        max_file_bytes=max_file_bytes,
    )


def make_file_link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this machine refuses to create symlinks, so this runs on the Mac")


def make_dir_link(link: Path, target: Path) -> None:
    """Make a real symlink, or a Windows junction where symlinks need extra rights."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the tool at a home folder that doesn't exist, so no test sees real config or data."""
    home = tmp_path / "irisk-home"
    monkeypatch.setenv(HOME_ENV_VAR, str(home))
    return home


@pytest.fixture
def approved_root(tmp_path: Path) -> Path:
    root = tmp_path / "approved-docs"
    root.mkdir()
    return root


@pytest.fixture
def valid_config_text(approved_root: Path) -> str:
    return f"""
[projects.demo]
description = "Synthetic project"
local_roots = ["{approved_root.as_posix()}"]
"""


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    return block_network(monkeypatch)


def block_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make every attempt to look up or connect to a host fail, and record each attempt."""
    attempts: list[str] = []

    def refuse(*args: object, **_kwargs: object) -> None:
        attempts.append(repr(args[:2]))
        raise OSError("network blocked by the test")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    return attempts


@pytest.fixture(scope="session")
def ready_models() -> Path:
    """The real models, downloaded by the setup code the first time and reused after that."""
    if read_ready_file(TEST_MODELS_DIR) != DEFAULT_MODELS:
        download_models(TEST_MODELS_DIR, DEFAULT_MODELS)
    return TEST_MODELS_DIR


@pytest.fixture
def opened_paths(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every path opened from this point on, through any of Python's ways to open a file."""
    opened: list[str] = []
    real_io_open = io.open
    real_os_open = os.open

    def spy_io_open(file: object, *args: object, **kwargs: object) -> object:
        if not isinstance(file, int):  # A number wraps a file that os.open already recorded.
            opened.append(str(file))
        return real_io_open(file, *args, **kwargs)

    def spy_os_open(path: object, *args: object, **kwargs: object) -> int:
        opened.append(str(path))
        return real_os_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy_io_open)
    monkeypatch.setattr(io, "open", spy_io_open)
    monkeypatch.setattr(os, "open", spy_os_open)
    return opened


def free_ports(count: int = 2) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    for probe in sockets:
        probe.bind(("127.0.0.1", 0))
    ports = [probe.getsockname()[1] for probe in sockets]
    for probe in sockets:
        probe.close()
    return ports


@dataclass(frozen=True)
class Instance:
    """A throwaway Qdrant: a temporary home folder and free ports. Tests marked qdrant use it."""

    paths: ServicePaths
    rest_port: int
    grpc_port: int

    def start(self) -> int:
        return start_service(self.paths, self.rest_port, self.grpc_port).record.pid


@pytest.fixture(scope="session")
def qdrant_binary() -> ServicePaths:
    """The pinned binary, downloaded and checked by the setup code once, then reused."""
    paths = ServicePaths(TEST_QDRANT_DIR)
    if not binary_intact(paths):
        install_qdrant(paths, this_machine_asset())
    return paths


@pytest.fixture
def instance(
    monkeypatch: pytest.MonkeyPatch, valid_config_text: str, qdrant_binary: ServicePaths
) -> Iterator[Instance]:
    # A short home folder rather than pytest's: Qdrant's file paths inside a collection are long,
    # and under pytest's folder they pass the 260-character limit Windows has. macOS has none.
    home = Path(tempfile.mkdtemp(prefix="irq-"))
    monkeypatch.setenv(HOME_ENV_VAR, str(home))
    paths = ServicePaths(home)
    paths.bin.mkdir(parents=True)
    try:
        os.link(qdrant_binary.binary, paths.binary)  # Instant, and takes no extra space.
    except OSError:
        shutil.copy2(qdrant_binary.binary, paths.binary)
    shutil.copy2(qdrant_binary.binary_record, paths.binary_record)
    rest_port, grpc_port = free_ports()
    config = f"[service]\nqdrant_port = {rest_port}\nqdrant_grpc_port = {grpc_port}\n"
    (home / "config.toml").write_text(config + valid_config_text, encoding="utf-8")
    try:
        yield Instance(paths, rest_port, grpc_port)
    finally:
        stop_service(paths)
        shutil.rmtree(home, ignore_errors=True)
