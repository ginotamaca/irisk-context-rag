import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from irisk_context_rag.ingest.lock import LOCK_FILE, IngestLock, LockBusyError

HOLDER = """
import sys, time
from pathlib import Path
from irisk_context_rag.ingest.lock import IngestLock
with IngestLock(Path(sys.argv[1])):
    print("locked", flush=True)
    time.sleep(120)
"""


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / "state"


def test_a_second_holder_is_refused_at_once(state: Path) -> None:
    with IngestLock(state):
        with pytest.raises(LockBusyError, match="Another ingest or sources remove is running"):
            with IngestLock(state):
                pass


def test_it_is_free_again_after_the_block(state: Path) -> None:
    with IngestLock(state):
        pass
    with IngestLock(state):
        pass
    assert (state / LOCK_FILE).exists()  # The file stays; only the lock on it goes.


def test_it_is_released_when_the_block_fails(state: Path) -> None:
    with pytest.raises(RuntimeError):
        with IngestLock(state):
            raise RuntimeError()
    with IngestLock(state):
        pass


def test_another_process_holds_it_until_it_is_killed(state: Path) -> None:
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(state)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(LockBusyError):
            with IngestLock(state):
                pass
    finally:
        holder.kill()  # Like a crash: the holder never releases it itself.
        holder.wait(timeout=30)
    acquire_soon(state)


def acquire_soon(state: Path) -> None:
    """On macOS the lock goes with the process. Windows releases it a moment later, and documents
    that the delay depends on the system's load."""
    deadline = time.monotonic() + 10
    while True:
        try:
            with IngestLock(state):
                return
        except LockBusyError:
            if sys.platform != "win32" or time.monotonic() > deadline:
                raise
            time.sleep(0.1)


@pytest.mark.skipif(sys.platform == "win32", reason="permissions are checked on the Mac")
def test_only_its_owner_can_open_the_file(state: Path) -> None:
    with IngestLock(state):
        pass
    assert stat.S_IMODE(os.stat(state / LOCK_FILE).st_mode) == 0o600
