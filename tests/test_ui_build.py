"""The search page's build, committed under src/irisk_context_rag/web/static/ because the Mac and
the server have no Node.js (FD8). These checks need no Node.js either, so they run everywhere: they
fail when the committed build or the UI's copy of the API description has fallen behind.
"""

import hashlib
import json
import re
from pathlib import Path

from irisk_context_rag.retrieval.search import FILE_TYPES
from irisk_context_rag.web.app import STATIC_DIR, api_description

REPO_ROOT = Path(__file__).resolve().parent.parent
UI_DIR = REPO_ROOT / "ui"
REBUILD = "The committed UI build is out of date. Rebuild it: npm run build, in ui/"

# The same rule as sourceFingerprint() in ui/vite.config.ts: keep the two in step.
ROOT_FILES = (
    "index.html",
    "package-lock.json",
    "package.json",
    "postcss.config.cjs",
    "tsconfig.json",
    "vite.config.ts",
)
SOURCE_DIRS = ("public", "src")


def _files_under(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    found: list[Path] = []
    for entry in folder.iterdir():
        if entry.name.startswith("."):  # Such as the .DS_Store that Finder leaves.
            continue
        found.extend(_files_under(entry) if entry.is_dir() else [entry])
    return found


def source_fingerprint(ui_dir: Path = UI_DIR) -> str:
    paths = [ui_dir / name for name in ROOT_FILES]
    for name in SOURCE_DIRS:
        paths.extend(_files_under(ui_dir / name))
    lines = []
    for name in sorted(path.relative_to(ui_dir).as_posix() for path in paths):
        content = (ui_dir / name).read_bytes().replace(b"\r\n", b"\n")
        lines.append(f"{name}\n{hashlib.sha256(content).hexdigest()}\n")
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def test_the_build_is_made_from_the_current_sources() -> None:
    info = json.loads((STATIC_DIR / "build-info.json").read_text(encoding="utf-8"))
    assert info["source_sha256"] == source_fingerprint(), REBUILD


def test_the_ui_describes_the_current_api() -> None:
    saved = json.loads((UI_DIR / "src" / "api" / "openapi.json").read_text(encoding="utf-8"))
    current = json.loads(json.dumps(api_description()))
    assert saved == current, (
        "ui/src/api/openapi.json differs from the API. Update it with: "
        "uv run scripts/export_openapi.py, then npm run build, in ui/"
    )


def test_the_page_loads_only_its_own_files() -> None:
    page = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script\b[^>]*>", page)
    assert scripts == [
        '<script src="/assets/color-scheme.js">',  # Light or dark, before the page is drawn.
        '<script type="module" crossorigin src="/assets/index.js">',
    ]
    # No inline script, which the Content-Security-Policy would refuse.
    assert re.search(r"<script\b[^>]*>\s*(?!</script>)\S", page) is None
    for reference in re.findall(r'(?:src|href)="([^"]+)"', page):
        assert reference == "data:," or reference.startswith("/assets/"), reference
        if reference.startswith("/assets/"):
            assert (STATIC_DIR / reference.removeprefix("/")).is_file(), reference


def test_the_built_files_are_all_there() -> None:
    built = sorted(path.relative_to(STATIC_DIR).as_posix() for path in STATIC_DIR.rglob("*"))
    assert built == [
        "assets",
        "assets/color-scheme.js",
        "assets/index.css",
        "assets/index.js",
        "build-info.json",
        "index.html",
    ]


def test_the_fingerprint_ignores_line_endings_and_hidden_files(tmp_path: Path) -> None:
    for name in ROOT_FILES:
        (tmp_path / name).write_bytes(b"a\nb\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.tsx").write_bytes(b"x\n")
    before = source_fingerprint(tmp_path)
    (tmp_path / "src" / "main.tsx").write_bytes(b"x\r\n")
    (tmp_path / "src" / ".DS_Store").write_bytes(b"\0")
    assert source_fingerprint(tmp_path) == before
    (tmp_path / "src" / "main.tsx").write_bytes(b"y\n")
    assert source_fingerprint(tmp_path) != before
    (tmp_path / "src" / "main.tsx").write_bytes(b"x\n")
    (tmp_path / "src" / "extra.ts").write_bytes(b"")
    assert source_fingerprint(tmp_path) != before


def test_the_file_type_filter_offers_what_search_accepts() -> None:
    offered = json.loads((UI_DIR / "src" / "search" / "fileTypes.json").read_text("utf-8"))
    assert sorted(item["value"] for item in offered) == sorted(FILE_TYPES)
