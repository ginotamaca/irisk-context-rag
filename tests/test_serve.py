"""`irisk-rag serve`: the scheduled sync, the sync's child process, and the web server it runs."""

import json
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli, serve
from irisk_context_rag.cli import app
from irisk_context_rag.config import load_config
from irisk_context_rag.embedding.embedder import ModelsNotReadyError
from irisk_context_rag.serve import (
    SyncProcess,
    SyncStoppedError,
    api_server,
    open_when_listening,
    sync_command,
)
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import RunRecord, StartResult
from irisk_context_rag.sync.schedule import ScheduledRun, SyncSchedule
from irisk_context_rag.web import app as web
from irisk_context_rag.web.app import create_app
from tests.conftest import free_ports

runner = CliRunner()


def wait_for(condition: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.01)


class TestSchedule:
    def test_runs_at_once_then_after_each_interval(self) -> None:
        runs: list[float] = []
        reports: list[ScheduledRun] = []

        def run_once() -> int:
            runs.append(time.monotonic())
            return 0

        schedule = SyncSchedule(run_once, 0.1, reports.append, lambda: None)
        schedule.start()
        wait_for(lambda: len(reports) >= 3)
        schedule.stop(timeout=5)
        # Windows can end a timed wait up to one clock tick, about 16 ms, early.
        assert runs[1] - runs[0] >= 0.08
        assert [report.exit_code for report in reports[:3]] == [0, 0, 0]
        assert reports[0].started_at.tzinfo is not None

    def test_a_failed_run_doesn_t_stop_it(self) -> None:
        outcomes: list[Any] = [RuntimeError("crashed"), 1, 0]
        reports: list[ScheduledRun] = []

        def run_once() -> int:
            outcome = outcomes.pop(0) if outcomes else 0
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        schedule = SyncSchedule(run_once, 0.01, reports.append, lambda: None)
        schedule.start()
        wait_for(lambda: len(reports) >= 3)
        schedule.stop(timeout=5)
        assert [(report.exit_code, report.error) for report in reports[:3]] == [
            (None, "RuntimeError"),
            (1, None),
            (0, None),
        ]

    def test_a_report_that_fails_doesn_t_stop_it(self) -> None:
        runs: list[int] = []

        def broken_report(_run: ScheduledRun) -> None:
            raise OSError("the terminal went away")

        schedule = SyncSchedule(lambda: runs.append(1) or 0, 0.01, broken_report, lambda: None)
        schedule.start()
        wait_for(lambda: len(runs) >= 3)
        schedule.stop(timeout=5)

    def test_runs_never_overlap(self) -> None:
        active: list[int] = []
        most: list[int] = [0]
        lock = threading.Lock()

        def run_once() -> int:
            with lock:
                active.append(1)
                most[0] = max(most[0], len(active))
            time.sleep(0.05)
            with lock:
                active.pop()
            return 0

        reports: list[ScheduledRun] = []
        schedule = SyncSchedule(run_once, 0.0, reports.append, lambda: None)
        schedule.start()
        wait_for(lambda: len(reports) >= 3)
        schedule.stop(timeout=5)
        assert most[0] == 1

    def test_stop_ends_the_wait_at_once(self) -> None:
        reports: list[ScheduledRun] = []
        schedule = SyncSchedule(lambda: 0, 3600, reports.append, lambda: None)
        schedule.start()
        wait_for(lambda: len(reports) == 1)
        started = time.monotonic()
        schedule.stop(timeout=5)
        assert time.monotonic() - started < 2
        assert len(reports) == 1

    def test_stop_ends_a_run_in_progress_without_reporting_it(self) -> None:
        running = threading.Event()
        cancelled = threading.Event()
        reports: list[ScheduledRun] = []

        def run_once() -> int:
            running.set()
            cancelled.wait(10)
            return 130

        schedule = SyncSchedule(run_once, 3600, reports.append, cancelled.set)
        schedule.start()
        assert running.wait(5)
        schedule.stop(timeout=5)
        assert cancelled.is_set()
        assert reports == []

    def test_stop_before_start_is_safe(self) -> None:
        SyncSchedule(lambda: 0, 60, lambda _run: None, lambda: None).stop(timeout=1)


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


class TestSyncProcess:
    def test_returns_the_exit_code_and_replaces_the_log(self, tmp_path: Path) -> None:
        log = tmp_path / "logs" / "sync.log"
        first = SyncProcess(python("print('first run'); raise SystemExit(3)"), log)
        assert first.run() == 3
        assert log.read_text(encoding="utf-8").strip() == "first run"
        assert SyncProcess(python("print('second run')"), log).run() == 0
        assert log.read_text(encoding="utf-8").strip() == "second run"

    def test_file_names_in_any_language_reach_the_log(self, tmp_path: Path) -> None:
        log = tmp_path / "sync.log"
        name = "Präsentation – 日本語.md"
        assert SyncProcess(python(f"print({name!r})"), log).run() == 0
        assert name in log.read_text(encoding="utf-8")

    def test_stop_ends_a_run_in_progress(self, tmp_path: Path) -> None:
        log = tmp_path / "sync.log"
        code = "import time; print('started', flush=True); time.sleep(60)"
        process = SyncProcess(python(code), log)
        result: list[int] = []
        thread = threading.Thread(target=lambda: result.append(process.run()))
        thread.start()
        wait_for(lambda: log.exists() and "started" in log.read_text(encoding="utf-8"))
        started = time.monotonic()
        process.stop()
        thread.join(10)
        assert not thread.is_alive()
        assert time.monotonic() - started < 10
        assert result and result[0] != 0
        with pytest.raises(SyncStoppedError):
            process.run()

    def test_the_sync_command_runs_this_install(self) -> None:
        command = sync_command()
        assert command[:3] == [sys.executable, "-m", "irisk_context_rag"]
        assert command[3:] == ["sync"]
        result = subprocess.run(
            [*command[:3], "--version"], capture_output=True, text=True, check=False, timeout=60
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.startswith("irisk-rag ")


@pytest.fixture
def home(isolated_home: Path, tmp_path: Path) -> Path:
    synced = tmp_path / "CloudStorage" / "Approved"
    synced.mkdir(parents=True)
    isolated_home.mkdir()
    (isolated_home / "config.toml").write_text(
        f"""
default_project = "demo"

[projects.demo]
[[projects.demo.synced_folders]]
local = "{synced.as_posix()}"
sharepoint_url = "https://example.sharepoint.com/sites/Demo/Shared Documents/Approved"

[projects.plain]
local_roots = ["{tmp_path.as_posix()}"]
""",
        encoding="utf-8",
    )
    return isolated_home


class FakeSchedule:
    instances: list["FakeSchedule"] = []

    def __init__(
        self,
        run_once: Callable[[], int],
        interval: float,
        report: Callable[[ScheduledRun], None],
        cancel_run: Callable[[], None],
    ) -> None:
        self.interval = interval
        self.report = report
        self.events: list[str] = []
        FakeSchedule.instances.append(self)

    def start(self) -> None:
        self.events.append("start")

    def stop(self, timeout: float | None = None) -> None:
        self.events.append("stop")


class FakeServer:
    def __init__(self, port: int, run: Callable[[], None]) -> None:
        self.port = port
        self._run = run

    def run(self) -> None:
        self._run()


@pytest.fixture
def stand_ins(monkeypatch: pytest.MonkeyPatch, home: Path) -> dict[str, Any]:
    """Qdrant 'started', the models 'set up', and a web server that returns at once."""
    seen: dict[str, Any] = {
        "started": [],
        "server": None,
        "while_running": lambda: None,
        "opened": [],
    }
    record = RunRecord(4242, 0.0, "qdrant", 6333, 6334)

    def start(_paths: ServicePaths, rest: int, grpc: int) -> StartResult:
        seen["started"].append((rest, grpc))
        return StartResult(record, already_running=False, cleared_stale=False)

    def server(app: object, port: int) -> FakeServer:
        seen["server"] = FakeServer(port, lambda: seen["while_running"]())
        return seen["server"]

    FakeSchedule.instances = []
    monkeypatch.setattr(cli, "start_service", start)
    monkeypatch.setattr(cli, "check_ready", lambda _folder, _models: None)
    monkeypatch.setattr(cli, "SyncSchedule", FakeSchedule)
    monkeypatch.setattr(serve, "api_server", server)
    monkeypatch.setattr(
        serve, "open_when_listening", lambda _server, url: seen["opened"].append(url)
    )
    return seen


def serve_command(*options: str) -> Any:
    return runner.invoke(app, ["serve", *options])


class TestServeCommand:
    def test_starts_qdrant_the_schedule_and_the_api(self, stand_ins: dict[str, Any]) -> None:
        result = serve_command()
        assert result.exit_code == 0, result.output
        assert stand_ins["started"] == [(6333, 6334)]
        assert "Started Qdrant" in result.output
        assert "Scheduled sync: now, then 60 min after each run ends, for project(s) demo." in (
            result.output
        )
        assert (
            "The search page is at http://127.0.0.1:8080/ and the API at "
            "http://127.0.0.1:8080/api/status, on this computer only." in result.output
        )
        assert "MCP for AI agents is at http://127.0.0.1:8080/mcp." in result.output
        assert "Opening the search page in your browser." in result.output
        assert stand_ins["opened"] == ["http://127.0.0.1:8080/"]
        assert stand_ins["server"].port == 8080
        (schedule,) = FakeSchedule.instances
        assert schedule.interval == 3600
        assert schedule.events == ["start", "stop"]
        assert result.output.rstrip().endswith(
            "Stopped the search page, the API and the scheduled sync. "
            "Qdrant keeps running until: irisk-rag stop"
        )

    def test_no_browser_opens_nothing(self, stand_ins: dict[str, Any]) -> None:
        result = serve_command("--no-browser")
        assert result.exit_code == 0, result.output
        assert "The search page is at http://127.0.0.1:8080/" in result.output
        assert "Opening" not in result.output
        assert stand_ins["opened"] == []

    def test_a_missing_page_is_a_warning_and_opens_nothing(
        self, stand_ins: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(web, "page_built", lambda: False)
        result = serve_command()
        assert result.exit_code == 0, result.output
        assert "Warning: the search page's files are missing from " in result.output
        assert "so only the API answers." in result.output
        assert stand_ins["opened"] == []

    def test_each_scheduled_run_is_reported(self, stand_ins: dict[str, Any], home: Path) -> None:
        when = datetime.fromisoformat("2026-12-03T01:00:00+00:00")

        def runs() -> None:
            report = FakeSchedule.instances[0].report
            report(ScheduledRun(when, 75.0, 0, None))
            report(ScheduledRun(when, 2.0, 1, None))
            report(ScheduledRun(when, 0.5, None, "FileNotFoundError"))

        stand_ins["while_running"] = runs
        output = serve_command().output
        local = when.astimezone().strftime("%H:%M")
        log = home / "logs" / "sync.log"
        assert f"Scheduled sync from {local}: done, after 1 min 15 s. Its output: {log}." in output
        assert f"from {local}: needs attention, exit code 1, after 2.0 s." in output
        assert f"from {local}: couldn't run (FileNotFoundError), after 0.5 s." in output
        assert "The next one starts in 60 min." in output

    def test_ctrl_c_stops_it_cleanly(self, stand_ins: dict[str, Any]) -> None:
        def interrupted() -> None:
            raise KeyboardInterrupt

        stand_ins["while_running"] = interrupted
        result = serve_command()
        assert result.exit_code == 0, result.output
        assert FakeSchedule.instances[0].events == ["start", "stop"]
        assert "Stopped the search page, the API and the scheduled sync." in result.output

    def test_the_sync_can_be_turned_off(self, stand_ins: dict[str, Any], home: Path) -> None:
        config = home / "config.toml"
        config.write_text(
            config.read_text(encoding="utf-8").replace(
                "\n[projects.demo]", "\n[sync]\nenabled = false\n\n[projects.demo]"
            ),
            encoding="utf-8",
        )
        result = serve_command()
        assert result.exit_code == 0, result.output
        assert "Scheduled sync: off, because the config's [sync] section says enabled = false." in (
            result.output
        )
        assert FakeSchedule.instances == []

    def test_no_synced_folders_means_no_schedule(
        self, stand_ins: dict[str, Any], home: Path, tmp_path: Path
    ) -> None:
        (home / "config.toml").write_text(
            f'[projects.plain]\nlocal_roots = ["{tmp_path.as_posix()}"]\n', encoding="utf-8"
        )
        result = serve_command()
        assert result.exit_code == 0, result.output
        assert "Scheduled sync: off, because no project in the config has synced_folders." in (
            result.output
        )
        assert FakeSchedule.instances == []

    def test_models_not_set_up_is_a_warning(
        self, stand_ins: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def missing(_folder: object, _models: object) -> None:
            raise ModelsNotReadyError("The embedding models aren't set up yet")

        monkeypatch.setattr(cli, "check_ready", missing)
        result = serve_command()
        assert result.exit_code == 0, result.output
        warning = "\nWarning: The embedding models aren't set up yet. Run: irisk-rag setup models. "
        assert warning in result.output
        assert "Until then, search answers with an error.\n" in result.output

    def test_a_port_in_use_starts_nothing(self, stand_ins: dict[str, Any], home: Path) -> None:
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            port = holder.getsockname()[1]
            config = home / "config.toml"
            config.write_text(
                f"[server]\nport = {port}\n"
                + config.read_text(encoding="utf-8").replace('default_project = "demo"', ""),
                encoding="utf-8",
            )
            result = serve_command()
        assert result.exit_code == 1
        assert f"Port {port} on this computer is already in use" in result.output
        assert "Nothing was started." in result.output
        assert stand_ins["started"] == []
        assert FakeSchedule.instances == []

    def test_an_invalid_config_starts_nothing(self, stand_ins: dict[str, Any], home: Path) -> None:
        (home / "config.toml").write_text('default_project = "nope"\n[projects.x]\n', "utf-8")
        result = serve_command()
        assert result.exit_code == 1
        assert stand_ins["started"] == []


class TestTheWebServer:
    def test_answers_on_this_computer_and_checks_the_host_name(self, home: Path) -> None:
        port = free_ports(1)[0]
        server = api_server(create_app(load_config(home / "config.toml"), ServicePaths(home)), port)
        assert server.config.host == "127.0.0.1"
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # No proxy.
        thread = threading.Thread(target=server.run)
        thread.start()
        try:
            wait_for(lambda: server.started)
            with direct.open(f"http://127.0.0.1:{port}/api/status", timeout=10) as reply:
                status = json.loads(reply.read())
                assert "server" not in {name.lower() for name in reply.headers}
            assert status["healthy"] is False  # Nothing is set up in this home folder.
            assert [project["id"] for project in status["projects"]] == ["demo", "plain"]
            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/status", headers={"Host": "evil.example"}
            )
            with pytest.raises(urllib.error.HTTPError) as refused:
                direct.open(request, timeout=10)
            assert refused.value.code == 400
        finally:
            server.should_exit = True
            thread.join(10)
        assert not thread.is_alive()


class FakeListening:
    """What open_when_listening reads of uvicorn's server."""

    def __init__(self) -> None:
        self.started = False
        self.should_exit = False


class TestOpenWhenListening:
    @pytest.fixture
    def opened(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        pages: list[str] = []
        monkeypatch.setattr(serve, "open_page", pages.append)
        return pages

    def test_opens_the_page_once_the_server_listens(self, opened: list[str]) -> None:
        server = FakeListening()
        thread = open_when_listening(server, "http://127.0.0.1:8080/")  # type: ignore[arg-type]
        time.sleep(0.3)
        assert opened == []  # Not before the server listens.
        server.started = True
        thread.join(5)
        assert opened == ["http://127.0.0.1:8080/"]

    def test_a_server_that_stops_first_opens_nothing(self, opened: list[str]) -> None:
        server = FakeListening()
        thread = open_when_listening(server, "http://127.0.0.1:8080/")  # type: ignore[arg-type]
        server.should_exit = True
        thread.join(5)
        assert not thread.is_alive()
        assert opened == []

    def test_a_server_that_never_starts_opens_nothing(self, opened: list[str]) -> None:
        server = FakeListening()
        thread = open_when_listening(server, "http://x/", timeout=0.2)  # type: ignore[arg-type]
        thread.join(5)
        assert not thread.is_alive()
        assert opened == []

    def test_a_browser_that_fails_is_ignored(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(_url: str) -> None:
            raise OSError("no browser")

        monkeypatch.setattr(serve, "open_page", broken)
        server = FakeListening()
        server.started = True
        thread = open_when_listening(server, "http://x/")  # type: ignore[arg-type]
        thread.join(5)
        assert not thread.is_alive()
