"""Checks that keep the project runnable on macOS while it's developed on Windows."""

import ast
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.conftest import REPO_ROOT

DRIVE_PATH = re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]")
# Two characters on each side, so a regular expression like [^\w\s] isn't mistaken for a path.
BACKSLASH_PATH = re.compile(r"[\w.-]{2,}\\[\w.-]{2,}")
PLATFORM_SCRIPT_SUFFIXES = {".ps1", ".bat", ".cmd", ".sh"}
# Folders git ignores, filled by tools. node_modules holds npm's own .cmd and .sh launchers.
PRUNED_FOLDERS = {".git", ".venv", ".pytest_cache", ".ruff_cache", "__pycache__", "node_modules"}


def hard_coded_paths(text: str) -> list[str]:
    return DRIVE_PATH.findall(text) + BACKSLASH_PATH.findall(text)


def python_string_values(path: Path) -> list[str]:
    """Return the real value of each string, so "\\n" in source isn't mistaken for a path."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


class TestHardCodedPathDetector:
    @pytest.mark.parametrize(
        "text", ["C:\\Users\\gino", "c:/data", "docs\\notes.md", "see D:/x for more"]
    )
    def test_finds_windows_paths(self, text: str) -> None:
        assert hard_coded_paths(text)

    @pytest.mark.parametrize(
        "text",
        ["https://example.sharepoint.com/sites", "~/docs/notes.md", "a line\nanother", "key: /x"],
    )
    def test_ignores_everything_else(self, text: str) -> None:
        assert not hard_coded_paths(text)


class TestSourceIsPortable:
    @pytest.mark.parametrize(
        "path", sorted((REPO_ROOT / "src").rglob("*.py")), ids=lambda path: path.name
    )
    def test_python_strings_have_no_windows_paths(self, path: Path) -> None:
        found = [value for value in python_string_values(path) if hard_coded_paths(value)]
        assert found == []

    @pytest.mark.parametrize("name", ["config.example.toml", "pyproject.toml"])
    def test_project_files_have_no_windows_paths(self, name: str) -> None:
        assert hard_coded_paths((REPO_ROOT / name).read_text(encoding="utf-8")) == []

    def test_there_are_no_platform_specific_scripts(self) -> None:
        found = []
        for _folder, subfolders, files in os.walk(REPO_ROOT):
            subfolders[:] = [name for name in subfolders if name not in PRUNED_FOLDERS]
            for name in files:
                if Path(name).suffix.lower() in PLATFORM_SCRIPT_SUFFIXES:
                    found.append(name)
        assert found == []


@pytest.mark.network
class TestMacPackages:
    """Prove every locked dependency has a prebuilt package for the target Mac."""

    def resolve_for_mac(self, requirements: Path, output: Path) -> subprocess.CompletedProcess[str]:
        uv = shutil.which("uv")
        assert uv is not None
        return subprocess.run(
            [
                uv,
                "pip",
                "compile",
                str(requirements),
                "--python-version",
                "3.13",
                "--python-platform",
                "aarch64-apple-darwin",
                "--only-binary",
                ":all:",
                "--quiet",
                "--output-file",
                str(output),
            ],
            cwd=REPO_ROOT,
            # uv assumes an older macOS unless told otherwise, and that hides newer packages.
            env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": "14.0"},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_locked_dependencies_resolve(self, tmp_path: Path) -> None:
        uv = shutil.which("uv")
        assert uv is not None
        locked = tmp_path / "locked.txt"
        subprocess.run(
            [
                uv,
                "export",
                "--frozen",
                "--no-hashes",
                "--no-emit-project",
                "--quiet",
                "--output-file",
                str(locked),
            ],
            cwd=REPO_ROOT,
            check=True,
        )
        output = tmp_path / "mac.txt"
        result = self.resolve_for_mac(locked, output)
        assert result.returncode == 0, result.stderr
        resolved = output.read_text(encoding="utf-8")
        for package in (
            "typer==",
            "pydantic==",
            "platformdirs==",
            "pytest==",
            "fastembed==",
            "onnxruntime==",
            "tokenizers==",
            "qdrant-client==",
            "grpcio==",
            "psutil==",
            "fastapi==",
            "uvicorn==",
            "mcp==",
            "rpds-py==",  # Compiled, through jsonschema, which mcp needs.
        ):
            assert package in resolved
        assert "pywin32==" not in resolved  # mcp needs it on Windows only.

    def test_the_check_fails_for_a_package_with_no_prebuilt_build(self, tmp_path: Path) -> None:
        """Guards the check itself: pyspark publishes source only, so this must fail."""
        requirements = tmp_path / "source-only.txt"
        requirements.write_text("pyspark==3.5.1\n", encoding="utf-8")
        result = self.resolve_for_mac(requirements, tmp_path / "mac.txt")
        assert result.returncode != 0
