import os
import re
from pathlib import Path

import pytest

from irisk_context_rag.service.keys import (
    READ_ONLY_KEY_FILE,
    READ_WRITE_KEY_FILE,
    KeysMissingError,
    ensure_keys,
    load_keys,
    read_only_key,
    read_write_key,
)

KEY_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


@pytest.fixture
def state(tmp_path: Path) -> Path:
    return tmp_path / "home" / "state"


def test_creates_two_different_strong_keys(state: Path) -> None:
    assert ensure_keys(state) is True
    keys = load_keys(state)
    assert KEY_PATTERN.fullmatch(keys.read_write)
    assert KEY_PATTERN.fullmatch(keys.read_only)
    assert keys.read_write != keys.read_only
    assert sorted(path.name for path in state.iterdir()) == [
        READ_ONLY_KEY_FILE,
        READ_WRITE_KEY_FILE,
    ]


def test_existing_keys_are_kept(state: Path) -> None:
    ensure_keys(state)
    before = load_keys(state)
    assert ensure_keys(state) is False
    assert load_keys(state) == before


def test_a_damaged_key_is_replaced_and_the_other_kept(state: Path) -> None:
    ensure_keys(state)
    before = load_keys(state)
    (state / READ_ONLY_KEY_FILE).write_text("short\n", encoding="ascii")
    assert ensure_keys(state) is True
    after = load_keys(state)
    assert after.read_write == before.read_write
    assert KEY_PATTERN.fullmatch(after.read_only)


@pytest.mark.parametrize("reader", [read_only_key, read_write_key])
def test_missing_keys_explain_how_to_make_new_ones(state: Path, reader: object) -> None:
    with pytest.raises(KeysMissingError, match="irisk-rag stop, then irisk-rag start"):
        reader(state)  # type: ignore[operator]


def test_the_read_only_loader_returns_only_the_read_only_key(state: Path) -> None:
    ensure_keys(state)
    keys = load_keys(state)
    assert read_only_key(state) == keys.read_only
    assert read_write_key(state) == keys.read_write


@pytest.mark.skipif(os.name != "posix", reason="runs on the Mac: Windows has no POSIX permissions")
def test_only_the_owner_can_read_them(state: Path) -> None:
    state.mkdir(parents=True)
    state.chmod(0o755)
    ensure_keys(state)
    assert state.stat().st_mode & 0o777 == 0o700
    for name in (READ_ONLY_KEY_FILE, READ_WRITE_KEY_FILE):
        assert (state / name).stat().st_mode & 0o777 == 0o600
