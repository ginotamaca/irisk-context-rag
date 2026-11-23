"""Let only one ingest or `sources remove` change the index at a time.

The lock belongs to the open file, and the operating system releases it when the process ends, even
in a crash. So there's never a stale lock to clear by hand. The file itself stays, empty.
"""

import os
import sys
from pathlib import Path
from types import TracebackType

LOCK_FILE = "ingest.lock"

if sys.platform == "win32":  # Development only.
    import msvcrt

    def _try_lock(descriptor: int) -> None:
        msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)  # Raises OSError if another holds it.

    def _unlock(descriptor: int) -> None:
        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(descriptor: int) -> None:
        # Raises OSError if another holds it.
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(descriptor: int) -> None:
        fcntl.flock(descriptor, fcntl.LOCK_UN)


class LockBusyError(Exception):
    def __init__(self) -> None:
        super().__init__(
            "Another ingest or sources remove is running. Wait for it to finish, then try again"
        )


class IngestLock:
    """Use with `with`. Raises LockBusyError at once, rather than waiting, if another holds it."""

    def __init__(self, state_dir: Path) -> None:
        self._state_dir = state_dir
        self._descriptor: int | None = None

    def __enter__(self) -> "IngestLock":
        self._state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(self._state_dir / LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _try_lock(descriptor)
        except OSError:
            os.close(descriptor)
            raise LockBusyError() from None
        self._descriptor = descriptor
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self._descriptor is None:
            return
        try:
            _unlock(self._descriptor)
        finally:
            os.close(self._descriptor)
            self._descriptor = None
