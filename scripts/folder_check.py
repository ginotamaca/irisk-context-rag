"""Check the search page's SharePoint folder list against the index on this computer.

The search page lists a project's folders from serve's /api/folders, and searches one with
path_prefixes. This script asks the API for the default project's list, checks that each
SharePoint folder's address lies under its approved folder's, and searches each folder to check
that every result is inside it. It prints counts, never folder names, file names, links or
document text, so an agent can run it in a Mac check.

Run it from the working folder while `irisk-rag serve` runs:

    uv run scripts/folder_check.py

The last line says whether everything was as expected. It exits with 1 if not.
"""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx2

from irisk_context_rag.config import ConfigError, config_path, load_config

QUERY = "document"  # Any words: the folder filter decides which passages can come back.
TOP_K = 20  # The most a search returns.
MAX_FOLDERS = 100  # Searched, to keep the check short on a large index.


class Api(Protocol):
    def get(self, url: str) -> Any: ...
    def post(self, url: str, *, json: Any) -> Any: ...


@dataclass
class Report:
    """What the check found: lines to print, and the problems among them."""

    lines: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    def add(self, line: str) -> None:
        self.lines.append(line)

    def problem(self, line: str) -> None:
        self.lines.append(f"Problem: {line}")
        self.problems.append(line)

    def text(self) -> str:
        if self.problems:
            ending = f"Result: {len(self.problems)} problem(s): " + "; ".join(self.problems)
        else:
            ending = "Result: as expected."
        return "\n".join([*self.lines, ending])


def _detail(response: Any) -> str:
    try:
        return str(response.json()["detail"])
    except (ValueError, KeyError, TypeError):
        return f"status {response.status_code}"


def _sources(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        source
        for result in evidence["results"]
        for source in [result["source"], *(copy["source"] for copy in result["also_in"])]
    ]


def _check_addresses(listing: dict[str, Any], report: Report) -> None:
    locations = listing["locations"]
    for number, folder in enumerate(listing["folders"], start=1):
        url, location = folder["url"], folder["location"]
        if url is None:
            continue
        base = locations[location]["url"] if location is not None else None
        if not base or not url.startswith(f"{base}/") or not url.startswith("https://"):
            report.problem(f"folder {number}'s address isn't under its approved folder's")


def _check_search(api: Api, number: int, folder: dict[str, Any], report: Report) -> bool:
    """Search one folder. True if every result is inside it."""
    body = {"query": QUERY, "top_k": TOP_K, "path_prefixes": [folder["path"]]}
    response = api.post("/api/search", json=body)
    if response.status_code != 200:
        report.problem(f"the search of folder {number} failed: {_detail(response)}")
        return False
    sources = _sources(response.json())
    paths = {source["path"] for source in sources}
    if not paths:
        report.problem(f"the search of folder {number} found nothing, though it lists documents")
        return False
    if any(not path.startswith(f"{folder['path']}/") for path in paths):
        report.problem(f"the search of folder {number} returned a document outside it")
        return False
    if len(paths) > folder["documents"]:
        report.problem(f"the search of folder {number} found more documents than it lists")
        return False
    if folder["url"] and any(
        not (source["url"] or "").startswith(f"{folder['url']}/") for source in sources
    ):
        report.problem(f"a link found in folder {number} isn't under the folder's address")
        return False
    return True


def check(api: Api) -> Report:
    report = Report()
    response = api.get("/api/folders")
    if response.status_code != 200:
        report.problem(f"/api/folders failed: {_detail(response)}")
        return report
    listing = response.json()
    locations = listing["locations"]
    sharepoint = [each for each in locations if each["url"]]
    other = sum(each["documents"] for each in locations if not each["url"])
    report.add(
        f"Approved folders with documents: {len(sharepoint)} in SharePoint "
        f"({sum(each['documents'] for each in sharepoint)} documents), "
        f"and {other} documents not from SharePoint"
    )
    folders = listing["folders"]
    in_sharepoint = sum(1 for each in folders if each["url"])
    several = sum(1 for each in folders if each["location"] is None)
    report.add(
        f"Folders: {len(folders)}, {in_sharepoint} with a SharePoint address, "
        f"{several} in more than one approved folder"
    )
    _check_addresses(listing, report)

    searched = folders[:MAX_FOLDERS]
    inside = sum(
        _check_search(api, number, folder, report)
        for number, folder in enumerate(searched, start=1)
    )
    report.add(
        f"Searched {len(searched)} of {len(folders)} folders: {inside} with every result inside"
    )
    return report


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(
        description="Check the search page's folder list and folder searches, printing no names."
    ).parse_args(argv)
    try:
        port = load_config(config_path()).server.port
    except ConfigError as exc:
        print(f"Can't read the config: {exc}", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{port}"
    # serve listens on this computer, so any proxy settings are ignored.
    with httpx2.Client(base_url=url, trust_env=False, timeout=120) as api:
        try:
            report = check(api)
        except httpx2.TransportError:
            report = Report()
            report.problem(f"serve isn't answering at {url}: start it with: uv run irisk-rag serve")
    print(report.text())
    return 1 if report.problems else 0


if __name__ == "__main__":
    sys.exit(main())
