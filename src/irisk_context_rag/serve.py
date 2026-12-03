"""What `irisk-rag serve` runs (F2) once it has started Qdrant: the read-only API and the search
page on 127.0.0.1, and the sync of the synced folders on a schedule.

Each scheduled sync is `irisk-rag sync` in a process of its own, so the API's process never holds
the read-write key, and a sync that fails or crashes leaves the API running.
"""

import os
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from irisk_context_rag.service.qdrant_process import LOOPBACK

SYNC_LOG = "sync.log"  # In the home folder's logs folder.
_STOP_WAIT_SECONDS = 30.0


class SyncStoppedError(Exception):
    """serve is shutting down, so no sync starts."""


def sync_command() -> list[str]:
    """`irisk-rag sync` with this Python, so it runs this install whatever PATH holds."""
    return [sys.executable, "-m", "irisk_context_rag", "sync"]


class SyncProcess:
    """Runs one sync at a time as a child process. Its output goes to a log file that each run
    replaces: the files it indexed or removed, by name, and never their text."""

    def __init__(self, command: list[str], log_file: Path) -> None:
        self._command = command
        self._log_file = log_file
        self._lock = threading.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._stopped = False

    def run(self) -> int:
        """Run the sync and return its exit code. Raises SyncStoppedError after stop()."""
        with self._lock:
            if self._stopped:
                raise SyncStoppedError()
            self._log_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            log = self._log_file.open("wb")
            try:
                process = subprocess.Popen(
                    self._command,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    # File names can be in any language, and Windows would write the log in its
                    # own code page, which can't spell them all.
                    env={**os.environ, "PYTHONUTF8": "1"},
                )
            except BaseException:
                log.close()
                raise
            self._process = process
        try:
            return process.wait()
        finally:
            log.close()
            with self._lock:
                self._process = None

    def stop(self) -> None:
        """Start no more runs, and end the one in progress. It stops as after Ctrl+C, so the next
        sync finishes its job."""
        with self._lock:
            self._stopped = True
            process = self._process
        if process is None or process.poll() is not None:
            return
        if sys.platform == "win32":
            process.terminate()  # Windows has no way to send one console program Ctrl+C.
        else:
            process.send_signal(signal.SIGINT)
        try:
            process.wait(_STOP_WAIT_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def open_page(url: str) -> None:
    """Open the address in the default browser. Without one, such as on a server, nothing opens."""
    webbrowser.open(url)


def open_when_listening(
    server: uvicorn.Server, url: str, timeout: float = 60.0
) -> threading.Thread:
    """Open the search page once the web server listens, from a thread of its own, so a page never
    opens on a server that isn't there yet. If the server stops or doesn't start, nothing opens."""

    def wait_then_open() -> None:
        deadline = time.monotonic() + timeout
        while not server.started:
            if server.should_exit or time.monotonic() > deadline:
                return
            time.sleep(0.1)
        try:
            open_page(url)
        except Exception:
            pass  # serve prints the address, so a browser that won't open costs nothing.

    thread = threading.Thread(target=wait_then_open, name="open-search-page", daemon=True)
    thread.start()
    return thread


def api_server(app: FastAPI, port: int) -> uvicorn.Server:
    """The web server for the API and the search page, on this computer only. It logs warnings and
    errors, and no requests, so nothing a person searched for lands in a log."""
    config = uvicorn.Config(
        app,
        host=LOOPBACK,
        port=port,
        log_level="warning",
        access_log=False,
        server_header=False,
    )
    return uvicorn.Server(config)
