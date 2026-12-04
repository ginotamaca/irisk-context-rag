"""Enforce the module boundaries in the plan, so they hold by test rather than by convention."""

import ast
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT

PACKAGE = "irisk_context_rag"
SOURCE_ROOT = REPO_ROOT / "src"

READ_PATH_NEVER_USES = (
    "service.keys.read_write_key",
    "service.keys.load_keys",
    "service.setup",
    "service.qdrant_process.start_service",
    "service.qdrant_process.stop_service",
    # The read path may open the manifest only with open_manifest_read_only.
    "index.manifest.open_manifest",
)

NEVER_STARTS_OR_STOPS = (
    "service.setup",
    "service.qdrant_process.start_service",
    "service.qdrant_process.stop_service",
)

# Each key is a package, or a single module such as "index.reader".
FORBIDDEN_IMPORTS = {
    "connectors": (
        "parsing",
        "chunking",
        "embedding",
        "index",
        "ingest",
        "sync",
        "retrieval",
        "mcp_server",
        "web",
    ),
    "parsing": (
        "connectors",
        "chunking",
        "embedding",
        "index",
        "ingest",
        "sync",
        "retrieval",
        "mcp_server",
        "web",
    ),
    "chunking": (
        "connectors",
        "parsing",
        "embedding",
        "index",
        "ingest",
        "sync",
        "retrieval",
        "mcp_server",
        "web",
    ),
    # Embedding turns text into vectors. The pipeline passes its token counter to the chunker.
    "embedding": (
        "connectors",
        "parsing",
        "chunking",
        "index",
        "ingest",
        "sync",
        "retrieval",
        "mcp_server",
        "web",
    ),
    # The service only runs Qdrant. It knows nothing about documents or what the index holds.
    "service": (
        "connectors",
        "parsing",
        "chunking",
        "embedding",
        "index",
        "ingest",
        "sync",
        "retrieval",
        "mcp_server",
        "web",
    ),
    "index": ("connectors", "parsing", "chunking", "ingest", "sync", "retrieval", "mcp_server"),
    # Ingest writes to the index, but never installs, starts or stops Qdrant: Gino decides that.
    "ingest": ("sync", "retrieval", "mcp_server", "web", *NEVER_STARTS_OR_STOPS),
    # A sync is an ingest that also removes, so it has the same limits (future plan, section 4).
    "sync": ("retrieval", "mcp_server", "web", *NEVER_STARTS_OR_STOPS),
    # The read path holds only the read-only key (D10), and can't install, start or stop Qdrant.
    "index.reader": ("index.writer", *READ_PATH_NEVER_USES),
    # Retrieval may use chunking.identifiers on the query and index.reader, but no write path.
    "retrieval": (
        "connectors",
        "parsing",
        "ingest",
        "sync",
        "index.writer",
        *READ_PATH_NEVER_USES,
    ),
    # MCP reads through retrieval.access, as the API does, and the web app serves it at /mcp (F4).
    # So it has the web layer's limits, and can't reach the web layer itself.
    "mcp_server": (
        "connectors",
        "parsing",
        "chunking",
        "ingest",
        "sync",
        "index.writer",
        "web",
        "serve",
        "cli",
        *READ_PATH_NEVER_USES,
    ),
    # The API reads, like retrieval and MCP (future plan, sections 4 and 9). `serve` and the CLI
    # start Qdrant and the sync, so the web layer can't reach them either.
    "web": (
        "connectors",
        "parsing",
        "chunking",
        "ingest",
        "sync",
        "index.writer",
        "serve",
        "cli",
        *READ_PATH_NEVER_USES,
    ),
}


def imported_modules(path: Path, source_root: Path) -> set[str]:
    """Return every module a file imports, including lazy, relative and by-name imports."""
    module_parts = list(path.relative_to(source_root).with_suffix("").parts)
    imported: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = module_parts[: -node.level]
                prefix = ".".join([*base, node.module] if node.module else base)
            else:
                prefix = node.module or ""
            imported.add(prefix)
            imported.update(f"{prefix}.{alias.name}" for alias in node.names)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.startswith(f"{PACKAGE}.")
        ):
            imported.add(node.value)
    return imported


def files_of(source_root: Path, name: str) -> list[Path]:
    base = source_root / PACKAGE / Path(*name.split("."))
    module = base.with_suffix(".py")
    return [module] if module.is_file() else sorted(base.rglob("*.py"))


def find_violations(source_root: Path) -> list[str]:
    violations = []
    for package, forbidden in FORBIDDEN_IMPORTS.items():
        for path in files_of(source_root, package):
            for module in imported_modules(path, source_root):
                for name in forbidden:
                    target = f"{PACKAGE}.{name}"
                    if module == target or module.startswith(f"{target}."):
                        violations.append(f"{path.name} imports {module}")
    return violations


def test_source_respects_the_boundaries() -> None:
    assert find_violations(SOURCE_ROOT) == []


@pytest.mark.parametrize(
    ("package", "module"),
    [("connectors", "local.py"), ("parsing", "text_parser.py"), ("chunking", "chunker.py")],
)
def test_the_check_really_scans_each_built_package(package: str, module: str) -> None:
    assert f"{PACKAGE}.models" in imported_modules(
        SOURCE_ROOT / PACKAGE / package / module, SOURCE_ROOT
    )


@pytest.mark.parametrize(
    ("name", "imports"),
    [
        ("index.reader", f"{PACKAGE}.service.keys.read_only_key"),
        ("index.writer", f"{PACKAGE}.service.keys.read_write_key"),
        ("service", f"{PACKAGE}.service.paths.ServicePaths"),
        ("ingest", f"{PACKAGE}.index.writer.IndexWriter"),
        ("retrieval", f"{PACKAGE}.index.manifest.open_manifest_read_only"),
        ("sync", f"{PACKAGE}.ingest.pipeline.ingest_document"),
        ("retrieval", f"{PACKAGE}.index.reader.open_reader"),
        ("retrieval", f"{PACKAGE}.service.qdrant_process.service_status"),
        ("web", f"{PACKAGE}.retrieval.access.ReadAccess"),
        ("web", f"{PACKAGE}.mcp_server.server.http_endpoint"),
        ("mcp_server", f"{PACKAGE}.retrieval.access.ReadAccess"),
    ],
)
def test_the_check_really_scans_the_index_and_service(name: str, imports: str) -> None:
    files = files_of(SOURCE_ROOT, name)
    assert files
    assert any(imports in imported_modules(path, SOURCE_ROOT) for path in files)


def test_models_import_nothing_from_this_project() -> None:
    imported = imported_modules(SOURCE_ROOT / PACKAGE / "models.py", SOURCE_ROOT)
    assert [module for module in imported if module.startswith(PACKAGE)] == []


class TestTheCheckItself:
    """The packages it guards mostly don't exist yet, so prove it would catch a real violation."""

    def scan(self, tmp_path: Path, package: str, code: str) -> list[str]:
        folder = tmp_path / PACKAGE / package
        folder.mkdir(parents=True)
        (folder / "module.py").write_text(code, encoding="utf-8")
        return find_violations(tmp_path)

    @pytest.mark.parametrize(
        ("package", "code"),
        [
            ("connectors", f"import {PACKAGE}.parsing.pdf_parser\n"),
            ("connectors", f"from {PACKAGE}.index import writer\n"),
            ("connectors", f"from {PACKAGE} import parsing\n"),
            ("connectors", "from ..parsing import pdf_parser\n"),
            ("connectors", "from .. import index\n"),
            ("connectors", f"def lazy():\n    import {PACKAGE}.index.writer\n"),
            ("connectors", f"import importlib\nimportlib.import_module('{PACKAGE}.parsing')\n"),
            ("parsing", f"from {PACKAGE}.connectors.local import LocalConnector\n"),
            ("parsing", f"from {PACKAGE}.chunking.chunker import chunk_document\n"),
            ("chunking", f"from {PACKAGE}.parsing.base import ParseError\n"),
            ("chunking", f"from {PACKAGE}.connectors.base import SourceConnector\n"),
            ("embedding", f"from {PACKAGE}.chunking.chunker import chunk_document\n"),
            ("embedding", f"from {PACKAGE}.index.writer import IndexWriter\n"),
            ("retrieval", f"from {PACKAGE}.connectors import registry\n"),
            ("retrieval", f"from {PACKAGE}.index.writer import IndexWriter\n"),
            ("retrieval", f"from {PACKAGE}.ingest.pipeline import run\n"),
            ("mcp_server", f"from {PACKAGE}.index import writer\n"),
            ("mcp_server", f"from {PACKAGE}.parsing import pdf_parser\n"),
            ("mcp_server", f"from {PACKAGE}.service.keys import read_write_key\n"),
            ("mcp_server", f"from {PACKAGE}.service.qdrant_process import stop_service\n"),
            ("retrieval", f"from {PACKAGE}.service.keys import load_keys\n"),
            ("retrieval", f"from {PACKAGE}.service.setup import install_qdrant\n"),
            ("retrieval", f"from {PACKAGE}.service.qdrant_process import start_service\n"),
            ("service", f"from {PACKAGE}.index.reader import open_reader\n"),
            ("service", f"from {PACKAGE}.embedding.embedder import Embedder\n"),
            ("index", f"from {PACKAGE}.ingest.pipeline import prepare_chunks\n"),
            ("ingest", f"from {PACKAGE}.service.qdrant_process import start_service\n"),
            ("ingest", f"from {PACKAGE}.service.qdrant_process import stop_service\n"),
            ("ingest", f"from {PACKAGE}.service.setup import install_qdrant\n"),
            ("ingest", f"from {PACKAGE}.retrieval.search import search\n"),
            ("retrieval", f"from {PACKAGE}.index.manifest import open_manifest\n"),
            ("retrieval", f"from {PACKAGE}.index.writer import IndexWriter\n"),
            ("retrieval", f"from {PACKAGE}.ingest.pipeline import remove_document\n"),
            ("mcp_server", f"from {PACKAGE}.index.manifest import open_manifest\n"),
            ("sync", f"from {PACKAGE}.retrieval.search import search\n"),
            ("sync", f"from {PACKAGE}.service.qdrant_process import start_service\n"),
            ("sync", f"from {PACKAGE}.service.setup import install_qdrant\n"),
            ("sync", f"from {PACKAGE}.web import app\n"),
            ("ingest", f"from {PACKAGE}.sync.folders import run_sync\n"),
            ("retrieval", f"from {PACKAGE}.sync.folders import run_sync\n"),
            ("mcp_server", f"from {PACKAGE}.sync import folders\n"),
            ("connectors", f"from {PACKAGE}.sync.folders import plan_folder\n"),
            ("web", f"from {PACKAGE}.index.writer import IndexWriter\n"),
            ("web", f"from {PACKAGE}.service.keys import read_write_key\n"),
            ("web", f"from {PACKAGE}.service.keys import load_keys\n"),
            ("web", f"from {PACKAGE}.service.qdrant_process import start_service\n"),
            ("web", f"from {PACKAGE}.service.qdrant_process import stop_service\n"),
            ("web", f"from {PACKAGE}.service.setup import install_qdrant\n"),
            ("web", f"from {PACKAGE}.index.manifest import open_manifest\n"),
            ("web", f"from {PACKAGE}.ingest.pipeline import remove_document\n"),
            ("web", f"from {PACKAGE}.connectors.local import LocalConnector\n"),
            ("web", f"from {PACKAGE}.sync.schedule import SyncSchedule\n"),
            ("web", f"from {PACKAGE}.serve import SyncProcess\n"),
            ("web", f"from {PACKAGE} import cli\n"),
            ("web", f"def lazy():\n    import {PACKAGE}.parsing.pdf_parser\n"),
            ("sync", f"from {PACKAGE}.web.app import create_app\n"),
            ("mcp_server", f"from {PACKAGE}.web.app import create_app\n"),
            ("mcp_server", f"from {PACKAGE} import cli\n"),
            ("mcp_server", f"from {PACKAGE}.serve import api_server\n"),
            ("mcp_server", f"from {PACKAGE}.chunking.chunker import chunk_document\n"),
            ("mcp_server", f"from {PACKAGE}.service.keys import load_keys\n"),
            ("mcp_server", f"from {PACKAGE}.service.setup import install_qdrant\n"),
            ("mcp_server", f"from {PACKAGE}.connectors.local import LocalConnector\n"),
            ("mcp_server", f"from {PACKAGE}.ingest.pipeline import remove_document\n"),
            ("retrieval", f"from {PACKAGE}.service.qdrant_process import stop_service\n"),
        ],
    )
    def test_catches_violations(self, tmp_path: Path, package: str, code: str) -> None:
        assert self.scan(tmp_path, package, code) != []

    @pytest.mark.parametrize(
        "code",
        [
            f"from {PACKAGE}.service.keys import read_write_key\n",
            f"from {PACKAGE}.service.keys import load_keys\n",
            f"from {PACKAGE}.index.writer import open_writer\n",
            "from .writer import open_writer\n",
        ],
    )
    def test_catches_the_reader_using_the_write_key(self, tmp_path: Path, code: str) -> None:
        folder = tmp_path / PACKAGE / "index"
        folder.mkdir(parents=True)
        (folder / "reader.py").write_text(code, encoding="utf-8")
        assert find_violations(tmp_path) != []

    def test_the_writer_may_use_the_write_key(self, tmp_path: Path) -> None:
        folder = tmp_path / PACKAGE / "index"
        folder.mkdir(parents=True)
        code = f"from {PACKAGE}.service.keys import read_write_key\n"
        (folder / "writer.py").write_text(code, encoding="utf-8")
        assert find_violations(tmp_path) == []

    @pytest.mark.parametrize(
        ("package", "code"),
        [
            ("connectors", f"from {PACKAGE}.models import SourceItem\n"),
            ("connectors", "from .base import SourceRefusedError\n"),
            ("retrieval", f"from {PACKAGE}.index.reader import IndexReader\n"),
            ("retrieval", f"from {PACKAGE}.chunking.identifiers import extract\n"),
            ("retrieval", f"from {PACKAGE}.embedding.embedder import load_embedder\n"),
            ("mcp_server", f"from {PACKAGE}.retrieval.search import search\n"),
            ("mcp_server", f"from {PACKAGE}.service.qdrant_process import service_status\n"),
            ("mcp_server", f"from {PACKAGE}.index.reader import open_reader\n"),
            ("ingest", f"from {PACKAGE}.index.writer import IndexWriter\n"),
            ("ingest", f"from {PACKAGE}.connectors.registry import connector_for\n"),
            ("retrieval", f"from {PACKAGE}.index.manifest import open_manifest_read_only\n"),
            ("retrieval", f"from {PACKAGE}.index.schema import collection_name\n"),
            ("parsing", "import unicodedata\n"),
            ("sync", f"from {PACKAGE}.ingest.pipeline import ingest_document\n"),
            ("sync", f"from {PACKAGE}.connectors.local import LocalConnector\n"),
            ("web", f"from {PACKAGE}.retrieval.search import search\n"),
            ("web", f"from {PACKAGE}.index.reader import open_reader\n"),
            ("web", f"from {PACKAGE}.index.manifest import open_manifest_read_only\n"),
            ("web", f"from {PACKAGE}.service.qdrant_process import service_status\n"),
            ("web", f"from {PACKAGE}.embedding.embedder import load_embedder\n"),
            ("web", f"from {PACKAGE}.mcp_server.server import http_endpoint\n"),
            ("web", f"from {PACKAGE}.retrieval.access import ReadAccess\n"),
            ("mcp_server", f"from {PACKAGE}.retrieval.access import ReadAccess\n"),
            ("retrieval", f"from {PACKAGE}.service.qdrant_process import service_status\n"),
            ("retrieval", f"from {PACKAGE}.service.keys import KeysMissingError\n"),
        ],
    )
    def test_allows_legitimate_imports(self, tmp_path: Path, package: str, code: str) -> None:
        assert self.scan(tmp_path, package, code) == []


FILE_CHANGING_CALLS = frozenset(
    {
        "write_text", "write_bytes", "unlink", "rmdir", "rename", "touch", "mkdir", "makedirs",
        "rmtree", "truncate", "remove", "symlink_to", "hardlink_to", "chmod", "utime",
    }
)  # fmt: skip


def file_changes(path: Path) -> list[str]:
    """Calls in a file that could change a file or folder: the ones above, and any open() with a
    mode or flags other than reading."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name in FILE_CHANGING_CALLS:
            found.append(f"{path.name}: {name}()")
        if name not in ("open", "fdopen"):
            continue
        mode = node.args[1] if len(node.args) > 1 else None
        mode = next((kw.value for kw in node.keywords if kw.arg in ("mode", "flags")), mode)
        reads = (
            mode is None
            or (isinstance(mode, ast.Constant) and mode.value in ("r", "rb"))
            or (isinstance(mode, ast.Name) and mode.id == "READ_FLAGS")
        )
        if not reads:
            found.append(f"{path.name}: {name}() that may write")
    return found


class TestSyncedFoldersAreOnlyRead:
    """The OneDrive app syncs both ways, so a write to a synced folder would reach SharePoint."""

    def test_the_connector_opens_files_read_only(self) -> None:
        import os

        from irisk_context_rag.connectors.local import READ_FLAGS

        writing = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
        assert READ_FLAGS & writing == 0

    @pytest.mark.parametrize("package", ["sync", "connectors"])
    def test_code_that_reads_documents_changes_no_file(self, package: str) -> None:
        files = files_of(SOURCE_ROOT, package)
        assert files
        assert [change for path in files for change in file_changes(path)] == []

    @pytest.mark.parametrize(
        "code",
        [
            "open(path, 'w')\n",
            "path.open(mode='a')\n",
            "os.open(path, os.O_WRONLY)\n",
            "os.fdopen(descriptor, 'r+b')\n",
            "path.write_bytes(data)\n",
            "path.unlink()\n",
            "shutil.rmtree(folder)\n",
        ],
    )
    def test_the_check_catches_a_write(self, tmp_path: Path, code: str) -> None:
        module = tmp_path / "module.py"
        module.write_text(code, encoding="utf-8")
        assert file_changes(module) != []

    @pytest.mark.parametrize(
        "code",
        [
            "open(path)\n",
            "path.open('rb')\n",
            "os.open(path, READ_FLAGS)\n",
            "text.replace('a', 'b')\n",
        ],
    )
    def test_the_check_allows_reading(self, tmp_path: Path, code: str) -> None:
        module = tmp_path / "module.py"
        module.write_text(code, encoding="utf-8")
        assert file_changes(module) == []
