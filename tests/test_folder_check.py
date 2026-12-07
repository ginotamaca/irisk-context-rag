"""scripts/folder_check.py: the Mac check of the search page's folder list, through the API, with
the synced and local folders of tests/test_web.py indexed in memory."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.conftest import REPO_ROOT, free_ports
from tests.test_web import LOCAL_FILES, SYNCED_FILES, SYNCED_LOCATION
from tests.test_web import two_folders as two_folders  # noqa: F401 (a fixture)


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "folder_check", REPO_ROOT / "scripts" / "folder_check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["folder_check"] = module
    spec.loader.exec_module(module)
    return module


folder_check = _load_script()


class Changed:
    """The API, with one answer changed, as a broken one would give it."""

    def __init__(self, api: TestClient, path: str, change: Any) -> None:
        self.api, self.path, self.change = api, path, change

    def get(self, url: str) -> Any:
        return self._changed(url, self.api.get(url))

    def post(self, url: str, *, json: Any) -> Any:
        return self._changed(url, self.api.post(url, json=json))

    def _changed(self, url: str, response: Any) -> Any:
        if url != self.path:
            return response
        body = response.json()
        self.change(body)
        return SimpleNamespace(status_code=response.status_code, json=lambda: body)


def test_the_folders_and_their_searches(two_folders: TestClient, tmp_path: Path) -> None:
    text = folder_check.check(two_folders).text()
    assert text.splitlines() == [
        "Approved folders with documents: 1 in SharePoint (4 documents), "
        "and 3 documents not from SharePoint",
        "Folders: 4, 2 with a SharePoint address, 1 in more than one approved folder",
        "Searched 4 of 4 folders: 4 with every result inside",
        "Result: as expected.",
    ]
    names = [part for path in [*SYNCED_FILES, *LOCAL_FILES] for part in path.split("/")]
    for name in [*names, "sharepoint.com", tmp_path.name]:
        assert name not in text


def _outside(body: dict[str, Any]) -> None:
    body["results"][0]["source"]["path"] = "elsewhere/file.md"


def _foreign_address(body: dict[str, Any]) -> None:
    body["folders"][0]["url"] = "https://example.sharepoint.com/sites/Other/Design"


def _foreign_link(body: dict[str, Any]) -> None:
    body["results"][0]["source"]["url"] = f"{SYNCED_LOCATION}/elsewhere/file.md"


@pytest.mark.parametrize(
    ("path", "change", "problem"),
    [
        ("/api/search", _outside, "returned a document outside it"),
        ("/api/search", lambda body: body.update(results=[]), "found nothing"),
        ("/api/folders", _foreign_address, "folder 1's address isn't under its approved folder's"),
        ("/api/search", _foreign_link, "isn't under the folder's address"),
    ],
)
def test_a_wrong_answer_is_a_problem(
    two_folders: TestClient, path: str, change: Any, problem: str
) -> None:
    report = folder_check.check(Changed(two_folders, path, change))
    assert report.problems
    assert problem in report.text()
    assert report.text().splitlines()[-1].startswith("Result: ")


def test_a_failed_list_is_a_problem() -> None:
    down = SimpleNamespace(
        get=lambda _url: SimpleNamespace(status_code=503, json=lambda: {"detail": "Down"})
    )
    assert folder_check.check(down).problems == ["/api/folders failed: Down"]


def test_serve_not_answering(
    isolated_home: Path, capsys: pytest.CaptureFixture[str], approved_root: Path
) -> None:
    (port,) = free_ports(1)
    isolated_home.mkdir()
    (isolated_home / "config.toml").write_text(
        f"""
[server]
port = {port}

[projects.demo]
local_roots = ["{approved_root.as_posix()}"]
""",
        encoding="utf-8",
    )
    assert folder_check.main([]) == 1
    output = capsys.readouterr().out
    assert f"serve isn't answering at http://127.0.0.1:{port}" in output
    assert output.splitlines()[-1].startswith("Result: 1 problem(s)")
