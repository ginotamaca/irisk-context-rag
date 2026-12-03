"""The sync that `irisk-rag serve` runs on a schedule (F2): one run at once, then one per interval.

Each run is whatever `run_once` does, which in `serve` is `irisk-rag sync` as a process of its own.
So a run that fails or crashes can't stop the server, and the read-write key the sync needs never
enters the web process. Runs never overlap: the interval counts from the end of each run, so a long
first sync just delays the next one.
"""

import contextlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class ScheduledRun:
    started_at: datetime
    seconds: float
    exit_code: int | None  # None when the run raised instead of finishing.
    error: str | None  # The type of what it raised.


class SyncSchedule:
    def __init__(
        self,
        run_once: Callable[[], int],
        interval_seconds: float,
        report: Callable[[ScheduledRun], None],
        cancel_run: Callable[[], None],
    ) -> None:
        """`run_once` runs one sync and returns its exit code. `cancel_run` ends one in progress,
        and must stop `run_once` from starting another."""
        self._run_once = run_once
        self._interval = interval_seconds
        self._report = report
        self._cancel_run = cancel_run
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="scheduled-sync", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float | None = None) -> None:
        """Start no more runs, end the one in progress, and wait for the schedule to finish. The
        next sync finishes the job an ended run left, as after Ctrl+C."""
        self._stopping.set()
        self._cancel_run()
        if self._thread.is_alive():
            self._thread.join(timeout)

    def _loop(self) -> None:
        while not self._stopping.is_set():
            started_at = datetime.now(UTC)
            clock = time.monotonic()
            exit_code: int | None = None
            error: str | None = None
            try:
                exit_code = self._run_once()
            except Exception as exc:  # A run that fails mustn't end the schedule.
                error = type(exc).__name__
            if self._stopping.is_set():
                return  # Ended by stop(): there's nothing to report.
            with contextlib.suppress(Exception):  # Nor may a report that fails.
                self._report(ScheduledRun(started_at, time.monotonic() - clock, exit_code, error))
            if self._stopping.wait(self._interval):
                return
