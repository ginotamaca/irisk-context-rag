"""Process control without the Qdrant binary. Python processes stand in for Qdrant, to prove the
identity checks. The tests marked qdrant run the real binary."""

import json
import socket
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import psutil
import pytest
from typer.testing import CliRunner

from irisk_context_rag.cli import app
from irisk_context_rag.doctor import qdrant_check
from irisk_context_rag.service import qdrant_process
from irisk_context_rag.service.keys import ApiKeys, load_keys
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import (
    ServiceError,
    ServiceNotReadyError,
    ServiceNotRunningError,
    StopResult,
    find_running,
    qdrant_environment,
    require_running,
    service_status,
    start_service,
    stop_service,
)
from irisk_context_rag.service.setup import QDRANT_VERSION
from tests.conftest import free_ports

runner = CliRunner()
# In a virtual environment on Windows, sys.executable launches the real Python as a child process.
PYTHON = getattr(sys, "_base_executable", sys.executable)
SLEEP = [PYTHON, "-I", "-c", "import time; time.sleep(120)"]
SAY_READY_THEN_SLEEP = [PYTHON, "-I", "-c", "import time; print(flush=True); time.sleep(120)"]


@pytest.fixture
def paths(isolated_home: Path) -> ServicePaths:
    return ServicePaths(isolated_home)


def start_sleeper() -> subprocess.Popen[bytes]:
    """Start Python and return once it runs. On a Mac, Python from python.org or Homebrew starts
    through a launcher that replaces itself with Python.app, so the program file a process runs is
    only settled once it prints."""
    process = subprocess.Popen(SAY_READY_THEN_SLEEP, stdout=subprocess.PIPE)
    assert process.stdout is not None
    process.stdout.readline()
    return process


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[bytes]]:
    """An unrelated program that keeps running, like one that was given a reused process ID."""
    with start_sleeper() as process:  # Leaving the block closes the pipe and waits.
        yield process
        process.kill()


def started_at(pid: int) -> float:
    return psutil.Process(pid).create_time()


def program_of(pid: int) -> str:
    """The program file the process runs, as the system reports it. Not always PYTHON: see above."""
    return psutil.Process(pid).exe()


def write_record(paths: ServicePaths, pid: int, started: float, binary: str) -> None:
    paths.run.mkdir(parents=True, exist_ok=True)
    record = {"pid": pid, "started_at": started, "binary": binary, "rest_port": 1, "grpc_port": 2}
    paths.run_file.write_text(json.dumps(record), encoding="utf-8")


def fake_install(paths: ServicePaths) -> None:
    """Make start believe the pinned binary is set up. Tests that get past the checks replace
    the command, so this file never runs."""
    paths.bin.mkdir(parents=True)
    paths.binary.write_bytes(b"not a real binary")
    data = {"version": QDRANT_VERSION, "binary_sha256": "x"}
    paths.binary_record.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object) -> None:
        raise AssertionError("a process was started")

    monkeypatch.setattr(qdrant_process, "_spawn", refuse)


class TestEnvironment:
    def test_settings_left_in_the_shell_are_replaced(self, tmp_path: Path) -> None:
        base = {
            "PATH": "/usr/bin",
            "QDRANT__SERVICE__HOST": "0.0.0.0",
            "qdrant__service__enable_tls": "true",
            "QDRANT_URI": "http://elsewhere:6335",
            "QDRANT_BOOTSTRAP": "http://elsewhere:6335",
            "RUN_MODE": "production",
        }
        paths = ServicePaths(tmp_path)
        environment = qdrant_environment(base, paths, 7001, 7002, ApiKeys("rw-key", "ro-key"))

        assert environment["PATH"] == "/usr/bin"
        for name in ("qdrant__service__enable_tls", "QDRANT_URI", "QDRANT_BOOTSTRAP", "RUN_MODE"):
            assert name not in environment
        assert environment["QDRANT__SERVICE__HOST"] == "127.0.0.1"
        assert environment["QDRANT__SERVICE__HTTP_PORT"] == "7001"
        assert environment["QDRANT__SERVICE__GRPC_PORT"] == "7002"
        assert environment["QDRANT__SERVICE__API_KEY"] == "rw-key"
        assert environment["QDRANT__SERVICE__READ_ONLY_API_KEY"] == "ro-key"
        assert environment["QDRANT__TELEMETRY_DISABLED"] == "true"
        assert environment["QDRANT__SERVICE__ENABLE_STATIC_CONTENT"] == "false"
        assert environment["QDRANT__SERVICE__ENABLE_CORS"] == "false"
        assert environment["QDRANT__CLUSTER__ENABLED"] == "false"
        assert environment["QDRANT__STORAGE__STORAGE_PATH"] == str(paths.storage)
        assert environment["QDRANT__STORAGE__SNAPSHOTS_PATH"] == str(paths.snapshots)

    def test_the_command_turns_telemetry_off(self, paths: ServicePaths) -> None:
        assert qdrant_process._command(paths) == [str(paths.binary), "--disable-telemetry"]


class TestRunRecord:
    def test_no_record_means_stopped(self, paths: ServicePaths) -> None:
        status = service_status(paths)
        assert status.running is None
        assert not status.stale_record
        assert stop_service(paths) == StopResult(None, clean=True, cleared_stale=False)
        with pytest.raises(ServiceNotRunningError, match="irisk-rag start"):
            require_running(paths)

    def test_a_record_of_an_ended_process_is_stale(self, paths: ServicePaths) -> None:
        with start_sleeper() as process:
            write_record(paths, process.pid, started_at(process.pid), program_of(process.pid))
            process.kill()

        assert service_status(paths).stale_record
        result = stop_service(paths)
        assert (result.stopped, result.cleared_stale) == (None, True)
        assert not paths.run_file.exists()
        assert stop_service(paths) == StopResult(None, clean=True, cleared_stale=False)

    def test_a_reused_process_id_is_never_signalled(
        self, paths: ServicePaths, sleeper: subprocess.Popen[bytes]
    ) -> None:
        # Same ID and program, but it started at another time, so it's a different process.
        write_record(paths, sleeper.pid, started_at(sleeper.pid) - 3600, program_of(sleeper.pid))
        assert find_running(paths) is None
        assert service_status(paths).stale_record

        result = stop_service(paths)
        assert (result.stopped, result.cleared_stale) == (None, True)
        assert sleeper.poll() is None  # Still running.

    def test_a_process_running_another_program_is_never_signalled(
        self, paths: ServicePaths, sleeper: subprocess.Popen[bytes], tmp_path: Path
    ) -> None:
        other = tmp_path / "qdrant"
        other.write_bytes(b"x")
        write_record(paths, sleeper.pid, started_at(sleeper.pid), str(other))
        assert find_running(paths) is None

        result = stop_service(paths)
        assert (result.stopped, result.cleared_stale) == (None, True)
        assert sleeper.poll() is None

    def test_the_recorded_process_is_stopped(
        self, paths: ServicePaths, sleeper: subprocess.Popen[bytes]
    ) -> None:
        write_record(paths, sleeper.pid, started_at(sleeper.pid), program_of(sleeper.pid))
        running = find_running(paths)
        assert running is not None
        assert running.record.pid == sleeper.pid

        result = stop_service(paths, timeout=10)
        assert result.stopped == running.record
        assert result.clean == (sys.platform != "win32")
        assert sleeper.wait(timeout=10) is not None
        assert not paths.run_file.exists()

    @pytest.mark.parametrize("text", ["", "not json", '{"pid": "x"}', "[1, 2]"])
    def test_a_damaged_record_is_stale(self, paths: ServicePaths, text: str) -> None:
        paths.run.mkdir(parents=True)
        paths.run_file.write_text(text, encoding="utf-8")
        assert service_status(paths).stale_record
        assert stop_service(paths).cleared_stale
        assert not paths.run_file.exists()


class TestStart:
    def test_without_setup_nothing_is_created(
        self, paths: ServicePaths, isolated_home: Path, no_spawn: None
    ) -> None:
        with pytest.raises(ServiceError, match="Run: irisk-rag setup qdrant"):
            start_service(paths, *free_ports())
        assert not isolated_home.exists()

    def test_a_stale_record_is_cleared_first(self, paths: ServicePaths, no_spawn: None) -> None:
        write_record(paths, 999_999_999, 0.0, PYTHON)
        with pytest.raises(ServiceError):
            start_service(paths, *free_ports())
        assert not paths.run_file.exists()

    def test_already_running_starts_nothing(
        self, paths: ServicePaths, sleeper: subprocess.Popen[bytes], no_spawn: None
    ) -> None:
        write_record(paths, sleeper.pid, started_at(sleeper.pid), program_of(sleeper.pid))
        result = start_service(paths, *free_ports())
        assert result.already_running
        assert result.record.pid == sleeper.pid

    @pytest.mark.parametrize("which", [0, 1])
    def test_a_busy_port_is_named(self, paths: ServicePaths, no_spawn: None, which: int) -> None:
        fake_install(paths)
        ports = free_ports()
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", ports[which]))
            holder.listen()
            with pytest.raises(ServiceError, match=f"Port {ports[which]} on this computer"):
                start_service(paths, *ports)
        assert not paths.run_file.exists()

    def test_a_process_that_exits_reports_its_log(
        self, paths: ServicePaths, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_install(paths)
        script = "print('\\x1b[31mERROR bad setting\\x1b[0m'); raise SystemExit(3)"
        monkeypatch.setattr(qdrant_process, "_command", lambda _paths: [PYTHON, "-I", "-c", script])
        with pytest.raises(ServiceError) as error:
            start_service(paths, *free_ports())
        message = str(error.value)
        assert "Qdrant stopped while starting" in message
        assert "ERROR bad setting" in message
        assert "\x1b" not in message
        assert not paths.run_file.exists()
        keys = load_keys(paths.state)
        assert keys.read_write not in message
        assert keys.read_only not in message

    def test_not_ready_in_time_leaves_it_running(
        self, paths: ServicePaths, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_install(paths)
        monkeypatch.setattr(qdrant_process, "_command", lambda _paths: SLEEP)
        with pytest.raises(ServiceNotReadyError, match="didn't report ready within 1 seconds"):
            start_service(paths, *free_ports(), ready_timeout=1)
        pid = json.loads(paths.run_file.read_text(encoding="utf-8"))["pid"]
        process = psutil.Process(pid)
        assert process.is_running()
        process.kill()
        process.wait(10)

    def test_of_two_starts_at_once_only_one_records(
        self, paths: ServicePaths, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_install(paths)
        monkeypatch.setattr(qdrant_process, "_command", lambda _paths: SLEEP)
        real_spawn = qdrant_process._spawn
        launched: list[subprocess.Popen[bytes]] = []

        def spawn_while_another_records(*args: object) -> subprocess.Popen[bytes]:
            process = real_spawn(*args)  # type: ignore[arg-type]
            launched.append(process)
            paths.run_file.write_text("{}", encoding="utf-8")  # The other start got there first.
            return process

        monkeypatch.setattr(qdrant_process, "_spawn", spawn_while_another_records)
        with pytest.raises(ServiceError, match="Another start was running"):
            start_service(paths, *free_ports())
        assert launched[0].poll() is not None  # It ended the process it launched.
        assert paths.run_file.read_text(encoding="utf-8") == "{}"  # And left the other's record.


class TestPortCheck:
    def test_a_listening_port_is_in_use(self) -> None:
        with socket.socket() as holder:
            holder.bind(("127.0.0.1", 0))
            holder.listen()
            assert qdrant_process._port_in_use(holder.getsockname()[1])

    def test_a_free_port_is_not(self) -> None:
        assert not qdrant_process._port_in_use(free_ports(1)[0])


class TestCommandsWithoutQdrant:
    def test_status_when_stopped(self, isolated_home: Path) -> None:
        result = runner.invoke(app, ["status"])
        assert result.exit_code == 3
        assert "Qdrant service: stopped" in result.output
        assert "index: not created yet" in result.output
        assert "BAAI/bge-small-en-v1.5 and Qdrant/bm25, not set up yet" in result.output
        assert "Start it with: irisk-rag start" in result.output
        assert not isolated_home.exists()

    def test_status_reports_a_stale_record(self, paths: ServicePaths) -> None:
        write_record(paths, 999_999_999, 0.0, PYTHON)
        result = runner.invoke(app, ["status"])
        assert result.exit_code == 3
        assert "A run record is left" in result.output
        assert paths.run_file.exists()  # Status changes nothing.

    def test_stop_when_stopped(self, isolated_home: Path) -> None:
        result = runner.invoke(app, ["stop"])
        assert result.exit_code == 0
        assert "Qdrant isn't running. Nothing was stopped." in result.output
        assert not isolated_home.exists()

    def test_stop_clears_a_stale_record_without_touching_its_process(
        self, paths: ServicePaths, sleeper: subprocess.Popen[bytes]
    ) -> None:
        write_record(paths, sleeper.pid, started_at(sleeper.pid) - 3600, program_of(sleeper.pid))
        result = runner.invoke(app, ["stop"])
        assert result.exit_code == 0
        assert "No process was touched" in result.output
        assert sleeper.poll() is None

    def test_start_without_setup(self, isolated_home: Path) -> None:
        result = runner.invoke(app, ["start"])
        assert result.exit_code == 1
        assert "Couldn't start: Qdrant isn't set up yet" in result.output
        assert "Run: irisk-rag setup qdrant" in result.output
        assert not isolated_home.exists()

    def test_start_with_an_invalid_config(self, isolated_home: Path) -> None:
        isolated_home.mkdir()
        (isolated_home / "config.toml").write_text("[service]\nqdrant_port = 80\n", "utf-8")
        result = runner.invoke(app, ["start"])
        assert result.exit_code == 1
        assert "service.qdrant_port" in result.output


class TestDoctorLine:
    def test_not_set_up(self) -> None:
        check = qdrant_check()
        assert check.status == "info"
        assert "Run: irisk-rag setup qdrant" in check.detail

    def test_set_up(self, paths: ServicePaths) -> None:
        fake_install(paths)
        check = qdrant_check()
        assert check.status == "ok"
        assert check.detail.startswith(f"{QDRANT_VERSION} set up")

    def test_an_older_version_warns(self, paths: ServicePaths) -> None:
        fake_install(paths)
        paths.binary_record.write_text('{"version": "1.19.2", "binary_sha256": "x"}', "utf-8")
        check = qdrant_check()
        assert check.status == "warn"
        assert "1.19.2" in check.detail
