"""The two Qdrant API keys: read-write for ingestion, read-only for search and MCP (D10).

Qdrant itself refuses a write made with the read-only key, so the read path stays read-only even if
its code has a bug. Both keys are files in the state folder that only their owner can read. That
guards against mistakes in this tool, not against other software running as the same user.
"""

import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

READ_WRITE_KEY_FILE = "qdrant-read-write.key"
READ_ONLY_KEY_FILE = "qdrant-read-only.key"
_KEY = re.compile(r"[A-Za-z0-9_-]{43,128}")  # What secrets.token_urlsafe(32) produces.


class KeysMissingError(Exception):
    def __init__(self, state_dir: Path) -> None:
        super().__init__(
            f"The Qdrant API keys in {state_dir} are missing or damaged. "
            "Stopping and starting the service makes new ones: irisk-rag stop, then irisk-rag start"
        )


@dataclass(frozen=True)
class ApiKeys:
    read_write: str
    read_only: str


def _restrict(path: Path, mode: int) -> None:
    # On Windows, chmod only sets the read-only flag. The home folder sits in the user's own
    # AppData, which other users can't open. Windows is for development only.
    if os.name == "posix":
        path.chmod(mode)


def _read_key(path: Path) -> str | None:
    try:
        key = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return key if _KEY.fullmatch(key) else None


def _write_key(path: Path) -> None:
    temporary = path.with_name(f".{path.name}.new")
    temporary.unlink(missing_ok=True)
    # Created with owner-only permissions, so the key is never readable by others, even briefly.
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="ascii") as file:
        file.write(secrets.token_urlsafe(32) + "\n")
    temporary.replace(path)


def ensure_keys(state_dir: Path) -> bool:
    """Create any key that's missing or damaged, and return whether one was created."""
    state_dir.mkdir(parents=True, exist_ok=True)
    _restrict(state_dir, 0o700)
    created = False
    for name in (READ_WRITE_KEY_FILE, READ_ONLY_KEY_FILE):
        path = state_dir / name
        if _read_key(path) is None:
            _write_key(path)
            created = True
        _restrict(path, 0o600)
    return created


def _load(state_dir: Path, name: str) -> str:
    key = _read_key(state_dir / name)
    if key is None:
        raise KeysMissingError(state_dir)
    return key


def read_only_key(state_dir: Path) -> str:
    return _load(state_dir, READ_ONLY_KEY_FILE)


def read_write_key(state_dir: Path) -> str:
    """Only the start command and the write path may use this. The architecture test checks it."""
    return _load(state_dir, READ_WRITE_KEY_FILE)


def load_keys(state_dir: Path) -> ApiKeys:
    return ApiKeys(read_write_key(state_dir), read_only_key(state_dir))
