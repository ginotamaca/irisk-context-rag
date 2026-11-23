"""Start, check and stop the Qdrant process, which is the service (D3).

`start` runs Qdrant in the background, bound to 127.0.0.1, with telemetry off and both API keys set.
It writes a run record holding the process ID, the time the operating system says that process
started, and the binary it runs. `stop` signals a process only while all three still match, so it
can't touch an unrelated program that was later given the same ID.

Only the macOS code path ships. Windows is for development, and it gives one console program no
way to ask another to shut down, so there `stop` ends Qdrant at once. Qdrant writes each change to
its write-ahead log before confirming it, and replays that log at the next start.
"""

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import IO
from urllib.request import ProxyHandler, build_opener

import psutil

from irisk_context_rag.service.keys import ApiKeys, ensure_keys, load_keys
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.setup import installed_problem

LOOPBACK = "127.0.0.1"
START_COMMAND = "irisk-rag start"
READY_TIMEOUT_SECONDS = 120.0  # Loading a large index can take a while.
STOP_TIMEOUT_SECONDS = 60.0
_KILL_TIMEOUT_SECONDS = 10.0
_POLL_SECONDS = 0.2
_START_TIME_TOLERANCE_SECONDS = 1.0
_LOG_TAIL_LINES = 15
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# The probes below call endpoints that Qdrant answers without a key, so they never send one.
# This traffic stays on this computer, so it never goes through a proxy set in the environment.
_LOCAL_HTTP = build_opener(ProxyHandler({}))


class ServiceError(Exception):
    """The service couldn't be started or stopped."""


class ServiceNotReadyError(ServiceError):
    """Qdrant is running, but didn't report ready in time."""


class ServiceNotRunningError(Exception):
    def __init__(self) -> None:
        super().__init__(
            f"The Qdrant service isn't running. Starting it takes: {START_COMMAND}, which runs "
            "Qdrant in the background on this computer until: irisk-rag stop"
        )


@dataclass(frozen=True)
class RunRecord:
    pid: int
    started_at: float  # When the OS says the process started. A reused process ID won't match.
    binary: str
    rest_port: int
    grpc_port: int


@dataclass(frozen=True)
class RunningService:
    record: RunRecord
    process: psutil.Process


@dataclass(frozen=True)
class StartResult:
    record: RunRecord
    already_running: bool
    cleared_stale: bool


@dataclass(frozen=True)
class StopResult:
    stopped: RunRecord | None
    clean: bool  # False when Qdrant was ended rather than asked to shut down.
    cleared_stale: bool


@dataclass(frozen=True)
class ServiceStatus:
    running: RunningService | None
    stale_record: bool  # A run record is left from a process that has ended, or isn't ours.
    ready: bool
    version: str | None


def qdrant_environment(
    base: Mapping[str, str],
    paths: ServicePaths,
    rest_port: int,
    grpc_port: int,
    keys: ApiKeys,
) -> dict[str, str]:
    """Return Qdrant's environment: the caller's, with every Qdrant setting replaced by ours.

    Qdrant reads any QDRANT__ variable as config, so one left in the shell, such as
    QDRANT__SERVICE__HOST=0.0.0.0, could open the service to the network. RUN_MODE picks a file.
    """
    environment = {
        name: value
        for name, value in base.items()
        if not name.upper().startswith("QDRANT") and name.upper() != "RUN_MODE"
    }
    environment.update(
        {
            "QDRANT__SERVICE__HOST": LOOPBACK,  # Qdrant's default is every network interface.
            "QDRANT__SERVICE__HTTP_PORT": str(rest_port),
            "QDRANT__SERVICE__GRPC_PORT": str(grpc_port),
            "QDRANT__SERVICE__API_KEY": keys.read_write,
            "QDRANT__SERVICE__READ_ONLY_API_KEY": keys.read_only,
            "QDRANT__SERVICE__ENABLE_TLS": "false",  # Loopback traffic never leaves the machine.
            "QDRANT__SERVICE__ENABLE_CORS": "false",  # No web page may call it from a browser.
            "QDRANT__SERVICE__ENABLE_STATIC_CONTENT": "false",  # No web dashboard.
            "QDRANT__SERVICE__JWT_RBAC": "false",
            "QDRANT__CLUSTER__ENABLED": "false",
            "QDRANT__TELEMETRY_DISABLED": "true",
            "QDRANT__STORAGE__STORAGE_PATH": str(paths.storage),
            "QDRANT__STORAGE__SNAPSHOTS_PATH": str(paths.snapshots),
            "QDRANT__LOG_LEVEL": "WARN",  # Warnings and errors only. Never document text.
        }
    )
    return environment


def _read_record(paths: ServicePaths) -> RunRecord | None:
    try:
        data = json.loads(paths.run_file.read_text(encoding="utf-8"))
        return RunRecord(
            pid=int(data["pid"]),
            started_at=float(data["started_at"]),
            binary=str(data["binary"]),
            rest_port=int(data["rest_port"]),
            grpc_port=int(data["grpc_port"]),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_record(paths: ServicePaths, record: RunRecord) -> None:
    # "x" fails if a record exists, so of two starts at once, only one can record its process.
    with paths.run_file.open("x", encoding="utf-8") as file:
        file.write(json.dumps(asdict(record), indent=2) + "\n")


def _same_file(first: str, second: str) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def _verified(record: RunRecord) -> psutil.Process | None:
    """Return the record's process if it's still the one start launched, otherwise None."""
    try:
        process = psutil.Process(record.pid)
        if process.status() == psutil.STATUS_ZOMBIE:
            return None
        if abs(process.create_time() - record.started_at) > _START_TIME_TOLERANCE_SECONDS:
            return None
        executable = process.exe()
    except psutil.Error:  # It has ended, or belongs to another user.
        return None
    return process if _same_file(executable, record.binary) else None


def find_running(paths: ServicePaths) -> RunningService | None:
    record = _read_record(paths)
    if record is None:
        return None
    process = _verified(record)
    return None if process is None else RunningService(record, process)


def require_running(paths: ServicePaths) -> RunRecord:
    """Return the running service's record. Never starts it: Gino decides that."""
    running = find_running(paths)
    if running is None:
        raise ServiceNotRunningError()
    return running.record


def _clear_stale_record(paths: ServicePaths) -> bool:
    """Remove a run record whose process has ended or isn't ours. Return whether one was removed."""
    if not paths.run_file.exists() or find_running(paths) is not None:
        return False
    paths.run_file.unlink(missing_ok=True)
    return True


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name == "posix":
            # Qdrant sets this too. Without it, connections closed moments ago would block the port.
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((LOOPBACK, port))
        except OSError:
            return True
    return False


def _is_ready(rest_port: int) -> bool:
    try:
        with _LOCAL_HTTP.open(f"http://{LOOPBACK}:{rest_port}/readyz", timeout=2) as response:
            return response.status == 200
    except (OSError, http.client.HTTPException):
        return False


def _server_version(rest_port: int) -> str | None:
    try:
        with _LOCAL_HTTP.open(f"http://{LOOPBACK}:{rest_port}/", timeout=2) as response:
            version = json.loads(response.read(64 * 1024)).get("version")
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None


def log_tail(paths: ServicePaths) -> list[str]:
    """Return the last lines of Qdrant's log, without colour codes."""
    try:
        lines = paths.log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [_ANSI_ESCAPE.sub("", line) for line in lines[-_LOG_TAIL_LINES:]]


def _command(paths: ServicePaths) -> list[str]:
    return [str(paths.binary), "--disable-telemetry"]


def _spawn(
    command: list[str], paths: ServicePaths, environment: dict[str, str], log: IO[bytes]
) -> subprocess.Popen[bytes]:
    """Launch Qdrant so it keeps running after this command exits."""
    options = {
        # Qdrant also reads config/*.yaml relative to its working folder. Nothing creates one there.
        "cwd": paths.qdrant,
        "env": environment,
        "stdin": subprocess.DEVNULL,
        "stdout": log,
        "stderr": subprocess.STDOUT,
    }
    if sys.platform == "win32":
        # A hidden console of its own: no window, and Ctrl+C in the terminal doesn't reach it.
        # A test proves it outlives both `uv run irisk-rag start` and the installed command.
        return subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW, **options)
    # A session of its own, so closing the terminal or pressing Ctrl+C there doesn't reach Qdrant.
    return subprocess.Popen(command, start_new_session=True, **options)


def _wait_until_ready(process: subprocess.Popen, rest_port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return False
        if _is_ready(rest_port):
            return True
        time.sleep(_POLL_SECONDS)
    return False


def _end_launched(process: subprocess.Popen) -> None:
    """End a process this command launched a moment ago, so its identity is certain."""
    process.kill()
    try:
        process.wait(timeout=_KILL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        pass


def _stopped_while_starting(paths: ServicePaths) -> ServiceError:
    tail = "\n".join(f"  {line}" for line in log_tail(paths))
    detail = f" The end of its log, {paths.log_file}:\n{tail}" if tail else ""
    return ServiceError(f"Qdrant stopped while starting.{detail}")


def _make_folders(paths: ServicePaths) -> None:
    # Owner-only on macOS, because the index holds document text. Existing folders are left as is.
    paths.home.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in (paths.qdrant, paths.storage, paths.snapshots, paths.logs, paths.run):
        folder.mkdir(mode=0o700, exist_ok=True)


def start_service(
    paths: ServicePaths,
    rest_port: int,
    grpc_port: int,
    ready_timeout: float = READY_TIMEOUT_SECONDS,
) -> StartResult:
    """Start Qdrant in the background and wait until it's ready. Safe to run when it's running."""
    running = find_running(paths)
    if running is not None:
        return StartResult(running.record, already_running=True, cleared_stale=False)
    cleared = _clear_stale_record(paths)
    problem = installed_problem(paths)
    if problem is not None:
        raise ServiceError(problem)
    for port in (rest_port, grpc_port):
        if _port_in_use(port):
            raise ServiceError(
                f"Port {port} on this computer is already in use by another program. Close that "
                "program, or choose other ports in the [service] section of config.toml"
            )

    _make_folders(paths)
    ensure_keys(paths.state)
    environment = qdrant_environment(
        os.environ, paths, rest_port, grpc_port, load_keys(paths.state)
    )
    with paths.log_file.open("wb") as log:  # A fresh log for each run keeps it small.
        process = _spawn(_command(paths), paths, environment, log)
    try:
        started_at = psutil.Process(process.pid).create_time()
    except psutil.Error:
        process.wait()
        raise _stopped_while_starting(paths) from None
    record = RunRecord(process.pid, started_at, str(paths.binary), rest_port, grpc_port)
    try:
        _write_record(paths, record)
    except FileExistsError:
        _end_launched(process)
        raise ServiceError(
            "Another start was running at the same time, and it went first. "
            "Check with: irisk-rag status"
        ) from None

    if _wait_until_ready(process, rest_port, ready_timeout):
        return StartResult(record, already_running=False, cleared_stale=cleared)
    if process.poll() is None:
        raise ServiceNotReadyError(
            f"Qdrant is running (PID {process.pid}) but didn't report ready within "
            f"{int(ready_timeout)} seconds. It may still be loading the index. "
            "Check with: irisk-rag status"
        )
    paths.run_file.unlink(missing_ok=True)
    raise _stopped_while_starting(paths)


def stop_service(paths: ServicePaths, timeout: float = STOP_TIMEOUT_SECONDS) -> StopResult:
    """Ask the recorded Qdrant process to shut down, and wait. Never touches the index."""
    running = find_running(paths)
    if running is None:
        return StopResult(None, clean=True, cleared_stale=_clear_stale_record(paths))
    process = running.process
    clean = sys.platform != "win32"
    try:
        # psutil checks once more that the ID hasn't been reused before it sends anything.
        # On macOS this sends SIGTERM, and Qdrant shuts down cleanly.
        process.terminate()
        try:
            process.wait(timeout)
        except psutil.TimeoutExpired:
            process.kill()
            clean = False
            process.wait(_KILL_TIMEOUT_SECONDS)
    except psutil.NoSuchProcess:
        pass  # It ended by itself in the meantime.
    except psutil.Error as exc:
        pid = running.record.pid
        raise ServiceError(f"Qdrant (PID {pid}) couldn't be stopped: {exc}") from None
    paths.run_file.unlink(missing_ok=True)
    return StopResult(running.record, clean=clean, cleared_stale=False)


def service_status(paths: ServicePaths) -> ServiceStatus:
    """Report on the service without changing anything."""
    running = find_running(paths)
    if running is None:
        return ServiceStatus(None, paths.run_file.exists(), ready=False, version=None)
    rest_port = running.record.rest_port
    return ServiceStatus(
        running, stale_record=False, ready=_is_ready(rest_port), version=_server_version(rest_port)
    )
