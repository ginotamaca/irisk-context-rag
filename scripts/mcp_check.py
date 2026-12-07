"""Check the MCP server on this computer as an AI agent's client uses it, when the agent can't.

An organisation's Copilot policy can turn MCP servers off, as it does on Gino's Mac (F4's Mac
check, 2026-12-07). This script stands in for the agent's client: it talks to the real index
through the MCP SDK's own client, over stdio as the config entry in docs/agent-usage.md starts
`irisk-rag mcp`, and over HTTP at serve's /mcp. It prints counts, citations, file types and links,
never document text, and needs no agent and no MCP setting. Copilot can run it in the terminal.

Run it from the working folder, with a question one of the documents answers:

    uv run scripts/mcp_check.py "the question"

While `irisk-rag serve` runs, it lists the tools, the projects and the service's status, searches
with the question, gets a cut passage whole with get_chunk, checks that .md, .txt and .docx links
end in ?web=1 and prints one to open, and checks that HTTP gives the same results as stdio.

With Qdrant stopped, it searches over stdio, prints the tool's message, and checks that the
search started nothing.

The last line says whether everything was as expected. It exits with 1 if not.
"""

import argparse
import os
import sys
from collections import Counter
from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anyio
import httpx2
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent

from irisk_context_rag.config import ConfigError, config_path, load_config

TOOLS = ("search_evidence", "get_chunk", "list_projects", "list_sources", "service_status")
# The file types whose SharePoint links open in the browser with ?web=1 (connectors/local.py).
VIEWER_TYPES = ("md", "txt", "docx")
WEB = "?web=1"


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


class ToolFailed(Exception):
    def __init__(self, tool: str, message: str) -> None:
        super().__init__(f"{tool} failed: {message}")
        self.message = message


def stdio_server() -> StdioServerParameters:
    """`irisk-rag mcp` from this folder's .venv, as an agent's config entry starts it, with this
    terminal's environment, so it reads the same config."""
    name = "irisk-rag.exe" if os.name == "nt" else "irisk-rag"
    command = Path(sys.executable).with_name(name)
    return StdioServerParameters(command=str(command), args=["mcp"], env=dict(os.environ))


def http_url(port: int) -> str:
    return f"http://127.0.0.1:{port}/mcp"


@asynccontextmanager
async def _http_client(http: Any) -> AsyncGenerator[Client]:
    """A client of serve's /mcp. A URL is reached directly, ignoring any proxy settings, since
    serve listens on this computer. Anything else is a transport, from the tests."""
    if not isinstance(http, str):
        async with Client(http) as client:
            yield client
        return
    async with httpx2.AsyncClient(trust_env=False, timeout=120) as direct:
        async with Client(streamable_http_client(http, http_client=direct)) as client:
            yield client


def _message(result: CallToolResult) -> str:
    return " ".join(part.text for part in result.content if isinstance(part, TextContent))


async def _call(client: Client, tool: str, arguments: dict[str, Any] | None = None) -> Any:
    result = await client.call_tool(tool, arguments or {})
    if result.is_error or result.structured_content is None:
        raise ToolFailed(tool, _message(result))
    return result.structured_content


def file_type(result: dict[str, Any]) -> str:
    return Path(result["source"]["path"]).suffix.lower().lstrip(".") or "none"


def _types(results: Sequence[dict[str, Any]]) -> str:
    counts = Counter(file_type(result) for result in results)
    return ", ".join(f"{kind} {count}" for kind, count in counts.most_common())


def _citations(results: Sequence[dict[str, Any]]) -> str:
    return ", ".join(result["citation"] for result in results) or "none"


def check_links(
    results: Sequence[dict[str, Any]], viewer_results: Sequence[dict[str, Any]], report: Report
) -> None:
    """Every .md, .txt and .docx link ends in ?web=1 and no other does. Prints one link of each
    kind for Gino to open: `viewer_results` is the search with file_types, used if `results` has
    no .md, .txt or .docx file with a link."""
    linked = [result for result in [*results, *viewer_results] if result["source"]["url"]]
    viewer = [result for result in linked if file_type(result) in VIEWER_TYPES]
    other = [result for result in linked if file_type(result) not in VIEWER_TYPES]
    wrong = [r for r in viewer if not r["source"]["url"].endswith(WEB)]
    wrong += [r for r in other if WEB in r["source"]["url"]]
    report.add(
        f"Links: {len(viewer)} to .md, .txt or .docx files, {len(other)} to other files; "
        f"?web=1 exactly on the .md, .txt and .docx ones: {'no' if wrong else 'yes'}"
    )
    for result in wrong:
        report.problem(f"{file_type(result)} link of {result['citation']} has the wrong ending")
    if viewer:
        first = viewer[0]
        report.add(
            f"Open this {file_type(first)} link ({first['citation']}): {first['source']['url']}"
        )
    else:
        report.problem("no .md, .txt or .docx result with a SharePoint link, to check ?web=1")
    if other:
        first = other[0]
        report.add(
            f"Open this {file_type(first)} link ({first['citation']}): {first['source']['url']}"
        )
    else:
        report.add("No result links to another file type.")


async def _check_stdio_running(client: Client, question: str, report: Report) -> dict[str, Any]:
    search = await _call(client, "search_evidence", {"query": question})
    results = search["results"]
    report.add(
        f"Search: {len(results)} results; citations {_citations(results)}; "
        f"file types: {_types(results) or 'none'}"
    )
    if not results:
        report.problem("the search found nothing: try another question")
        return search
    cut = next((result for result in results if result["text_truncated"]), None)
    if cut is None:
        report.add("get_chunk: no passage was cut, so it wasn't needed.")
    else:
        whole = await _call(client, "get_chunk", {"chunk_id": cut["chunk_id"]})
        (passage,) = whole["results"]
        complete = not passage["text_truncated"] and len(passage["text"]) > len(cut["text"])
        report.add(
            f"get_chunk: {cut['citation']} was cut, and came back whole: "
            f"{'yes' if complete else 'no'}"
        )
        if not complete:
            report.problem(f"get_chunk didn't return {cut['citation']} whole")
    viewer_results: list[dict[str, Any]] = []
    if not any(file_type(result) in VIEWER_TYPES and result["source"]["url"] for result in results):
        again = await _call(
            client, "search_evidence", {"query": question, "file_types": list(VIEWER_TYPES)}
        )
        viewer_results = again["results"][:1]
        for result in viewer_results:
            result["citation"] = f"{result['citation']} of the search for md, txt and docx"
    check_links(results, viewer_results, report)
    return search


async def _check_stdio_stopped(client: Client, question: str, report: Report) -> None:
    result = await client.call_tool("search_evidence", {"query": question})
    if not result.is_error:
        report.problem("the search answered with Qdrant stopped")
        return
    report.add(f"Search while stopped: {_message(result)}")
    status = await _call(client, "service_status")
    report.add(f"Qdrant after the search: {status['qdrant']}")
    if status["qdrant"] != "stopped":
        report.problem("Qdrant isn't stopped after the search")


async def _check_stdio(stdio: Any, question: str, report: Report) -> dict[str, Any] | None:
    """The tools over stdio. Returns the search's evidence while Qdrant runs, otherwise None."""
    async with Client(stdio) as client:
        report.add(f"stdio: connected, protocol {client.protocol_version}")
        tools = [tool.name for tool in (await client.list_tools()).tools]
        report.add(f"Tools: {', '.join(tools)}")
        if sorted(tools) != sorted(TOOLS):
            report.problem(f"the tools aren't {', '.join(TOOLS)}")
        projects = await _call(client, "list_projects")
        default = projects["default_project"]
        report.add(
            f"Projects: {len(projects['projects'])}; a default: {'yes' if default else 'no'}"
        )
        status = await _call(client, "service_status")
        counts = next((each for each in status["projects"] if each["id"] == default), None)
        sync = status["last_sync"]
        report.add(
            f"Service: healthy {'yes' if status['healthy'] else 'no'}; Qdrant {status['qdrant']}; "
            f"documents {counts['documents'] if counts else '-'}; "
            f"chunks {counts['chunks'] if counts and counts['chunks'] is not None else '-'}; "
            f"last sync {(sync['outcome'] or 'unknown') if sync else 'none'}"
        )
        if status["qdrant"] == "running":
            return await _check_stdio_running(client, question, report)
        await _check_stdio_stopped(client, question, report)
        return None


async def _check_http(
    http: Any, label: str, question: str, expected: dict[str, Any], report: Report
) -> None:
    async with _http_client(http) as client:
        protocol = client.protocol_version
        tools = [tool.name for tool in (await client.list_tools()).tools]
        search = await _call(client, "search_evidence", {"query": question})
    same = search == expected
    report.add(
        f"HTTP at {label}: protocol {protocol}; {len(tools)} tools; "
        f"the same results as stdio: {'yes' if same else 'no'}"
    )
    if same:
        return
    pairs = [(r["citation"], r["chunk_id"]) for r in search["results"]]
    expected_pairs = [(r["citation"], r["chunk_id"]) for r in expected["results"]]
    how = "other fields differ" if pairs == expected_pairs else "other passages or order"
    report.problem(f"HTTP's results differ from stdio's: {how}")


async def check(question: str, stdio: Any, http: Any, http_label: str) -> Report:
    """The whole check. `stdio` and `http` are what the SDK's Client connects to: in real use, the
    `irisk-rag mcp` command and serve's URL; in tests, the server in-process."""
    report = Report()
    try:
        evidence = await _check_stdio(stdio, question, report)
    except Exception as exc:
        cause = _first_cause(exc)
        if isinstance(cause, ToolFailed):
            report.problem(str(cause))
        else:  # The command's own errors, if any, are printed above by it.
            report.problem(
                f"irisk-rag mcp didn't answer over stdio: {type(cause).__name__} {cause}"
            )
        return report
    if evidence is None:  # Qdrant stopped, so serve isn't expected to answer.
        try:
            async with _http_client(http) as client:
                await client.list_tools()
        except Exception:
            report.add(f"HTTP at {http_label}: no answer, as expected while serve is stopped.")
        else:
            report.add(f"HTTP at {http_label}: still answers, so serve is still running.")
        return report
    try:
        await _check_http(http, http_label, question, evidence, report)
    except Exception as exc:
        cause = _first_cause(exc)
        if isinstance(cause, ToolFailed):
            report.problem(f"over HTTP, {cause}")
        elif "Connect" in type(cause).__name__:
            report.problem(f"no answer over HTTP at {http_label}: is serve running?")
        else:
            report.problem(f"HTTP at {http_label} failed: {type(cause).__name__} {cause}")
    return report


def _first_cause(exc: BaseException) -> BaseException:
    """The error itself, out of the exception groups the SDK's task groups wrap it in."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check the MCP server as an AI agent's client uses it, with no document text."
    )
    parser.add_argument("question", help="a question one of the documents answers")
    args = parser.parse_args(argv)
    try:
        port = load_config(config_path()).server.port
    except ConfigError as exc:
        print(f"Can't read the config: {exc}", file=sys.stderr)
        return 1
    url = http_url(port)
    report = anyio.run(check, args.question, stdio_server(), url, url)
    print(report.text())
    return 1 if report.problems else 0


if __name__ == "__main__":
    sys.exit(main())
