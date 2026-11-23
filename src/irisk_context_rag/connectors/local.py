"""Approve and read local files. Approval never opens a file: it uses names and metadata only."""

import hashlib
import os
import stat
import unicodedata
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path

from irisk_context_rag.connectors.base import SourceRefusedError, looks_like_url
from irisk_context_rag.models import (
    FetchedDocument,
    ProjectScope,
    RefusedSource,
    Resolution,
    SourceItem,
)

SOURCE_TYPE = "local"
DENIED_NAME_PATTERNS = (".env*", "*.pem", "*.key", "id_rsa*", "credentials*")
EXCLUDED_FOLDER = ".git"

REASON_OUTSIDE = "outside this project's approved folders"
REASON_LINK = "symbolic link, not followed"
REASON_EXCLUDED_FOLDER = "inside a .git folder"
REASON_SECRET_NAME = "name commonly holds secrets"
REASON_FILE_TYPE = "file type not allowed"
REASON_NOT_FOUND = "not found"
REASON_UNREADABLE = "can't be read"
REASON_NOT_REGULAR = "not a regular file"
REASON_EMPTY = "file is empty"
REASON_TOO_LARGE = "larger than the configured size limit"

# Applied when reading, to close the gap between approval and opening: no following a symlink
# swapped in at the last moment, and no hanging on a named pipe. Not every flag exists on every OS.
_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


def _nfc(path: Path) -> Path:
    """Use one Unicode form, because macOS can store a name differently from how it was typed."""
    return Path(unicodedata.normalize("NFC", str(path)))


def _approved_roots(scope: ProjectScope) -> list[Path]:
    roots = []
    for root in scope.local_roots:
        try:
            roots.append(root.resolve())
        except (OSError, RuntimeError):
            continue  # A root that can't be resolved approves nothing.
    return roots


def _containing_root(path: Path, roots: list[Path]) -> Path | None:
    """Return the most specific approved root holding a fully resolved path, if any."""
    normalized = _nfc(path)
    matches = [root for root in roots if normalized.is_relative_to(_nfc(root))]
    return max(matches, key=lambda root: len(root.parts), default=None)


def _display_path(path: Path, root: Path) -> str:
    return _nfc(path).relative_to(_nfc(root)).as_posix()


def _is_link(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _approve_file(path: Path, root: Path, scope: ProjectScope) -> SourceItem:
    """Return the item for an approved file, or raise SourceRefusedError with the reason."""
    relative_parts = _nfc(path).relative_to(_nfc(root)).parts
    if EXCLUDED_FOLDER in (part.casefold() for part in relative_parts):
        raise SourceRefusedError(REASON_EXCLUDED_FOLDER)

    name = path.name.casefold()
    if any(fnmatchcase(name, pattern) for pattern in DENIED_NAME_PATTERNS):
        raise SourceRefusedError(REASON_SECRET_NAME)

    file_type = path.suffix.casefold()
    if file_type not in scope.allowed_extensions:
        raise SourceRefusedError(REASON_FILE_TYPE)

    try:
        info = path.stat()
    except FileNotFoundError:
        raise SourceRefusedError(REASON_NOT_FOUND) from None
    except OSError:
        raise SourceRefusedError(REASON_UNREADABLE) from None
    if not stat.S_ISREG(info.st_mode):
        raise SourceRefusedError(REASON_NOT_REGULAR)
    if info.st_size == 0:
        raise SourceRefusedError(REASON_EMPTY)
    if info.st_size > scope.max_file_bytes:
        raise SourceRefusedError(REASON_TOO_LARGE)

    return SourceItem(
        source_type=SOURCE_TYPE,
        # The absolute path, because two approved roots can both hold a README.md.
        source_key=_nfc(path).as_posix(),
        locator=str(path),
        display_path=_display_path(path, root),
        file_type=file_type,
        size_bytes=info.st_size,
        modified_at=datetime.fromtimestamp(info.st_mtime, tz=UTC),
    )


def _read_capped(path: Path, limit: int) -> bytes:
    try:
        descriptor = os.open(path, _READ_FLAGS)
        with os.fdopen(descriptor, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise SourceRefusedError(REASON_NOT_REGULAR)
            content = file.read(limit + 1)
    except OSError:
        raise SourceRefusedError(REASON_UNREADABLE) from None
    if len(content) > limit:
        raise SourceRefusedError(REASON_TOO_LARGE)  # The file grew after it was approved.
    return content


def _resolve_reference(ref: str) -> Path:
    if not ref.strip() or "\0" in ref:
        raise SourceRefusedError("not a valid path")
    try:
        raw = Path(ref).expanduser()
    except RuntimeError:
        raise SourceRefusedError("uses a ~ home folder that can't be found") from None
    if ".." in raw.parts:
        raise SourceRefusedError("must not contain '..'")
    try:
        return raw.resolve()
    except (OSError, RuntimeError):
        raise SourceRefusedError("path can't be resolved") from None


def _walk(folder: Path, roots: list[Path], scope: ProjectScope) -> Resolution:
    """Check every file under a folder. Links aren't followed, and .git is reported only once."""
    accepted: list[SourceItem] = []
    refused: list[RefusedSource] = []

    def refuse(path: Path, reason: str) -> None:
        root = _containing_root(path, roots)
        display = _display_path(path, root) if root is not None else str(path)
        refused.append(RefusedSource(display, reason))

    def on_walk_error(error: OSError) -> None:
        refuse(Path(str(error.filename)), "folder can't be read")

    for current, subfolders, files in os.walk(folder, followlinks=False, onerror=on_walk_error):
        current_path = Path(current)
        kept = []
        for name in sorted(subfolders):
            path = current_path / name
            if _is_link(path):
                refuse(path, REASON_LINK)
            elif name.casefold() == EXCLUDED_FOLDER:
                refuse(path, REASON_EXCLUDED_FOLDER)
            else:
                kept.append(name)
        subfolders[:] = kept

        for name in sorted(files):
            path = current_path / name
            root = _containing_root(path, roots)
            try:
                if root is None:  # Can't happen for a real walk, so stay on the safe side.
                    raise SourceRefusedError(REASON_OUTSIDE)
                if _is_link(path):
                    raise SourceRefusedError(REASON_LINK)
                accepted.append(_approve_file(path, root, scope))
            except SourceRefusedError as refusal:
                refuse(path, str(refusal))

    accepted.sort(key=lambda item: item.display_path)
    refused.sort(key=lambda source: source.display_path)
    return Resolution(tuple(accepted), tuple(refused))


class LocalConnector:
    def can_handle(self, ref: str) -> bool:
        return not looks_like_url(ref)

    def resolve(self, ref: str, scope: ProjectScope) -> Resolution:
        try:
            target = _resolve_reference(ref)
            roots = _approved_roots(scope)
            # Checked first, so a refusal never reveals whether an outside path exists.
            root = _containing_root(target, roots)
            if root is None:
                raise SourceRefusedError(REASON_OUTSIDE)
            if target.is_dir():
                return _walk(target, roots, scope)
            return Resolution(accepted=(_approve_file(target, root, scope),))
        except SourceRefusedError as refusal:
            return Resolution(refused=(RefusedSource(ref, str(refusal)),))

    def fetch(self, item: SourceItem, scope: ProjectScope) -> FetchedDocument:
        # A SourceItem isn't a permission: the file may have changed since it was approved.
        try:
            path = Path(item.locator).resolve()
        except (OSError, RuntimeError):
            raise SourceRefusedError("path can't be resolved") from None
        root = _containing_root(path, _approved_roots(scope))
        if root is None:
            raise SourceRefusedError(REASON_OUTSIDE)
        current = _approve_file(path, root, scope)
        content = _read_capped(path, scope.max_file_bytes)
        return FetchedDocument(current, content, hashlib.sha256(content).hexdigest())
