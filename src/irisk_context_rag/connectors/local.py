"""Approve and read local files. Approval never opens a file: it uses names and metadata only.

A project's synced folders, which the OneDrive app keeps in step with SharePoint (FD11), are
approved folders like its local roots. A file in one also gets its SharePoint link.
"""

import hashlib
import os
import stat
import unicodedata
from collections.abc import Sequence
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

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
# Read-only, which matters for synced folders: a change there would reach SharePoint.
READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)

# Characters a URL path segment may hold as they are (RFC 3986). Everything else is encoded.
_PATH_SAFE = "!$&'()*+,;=:@"

# A plain link to a Markdown, text or Word file can download it. With ?web=1, which asks to open a
# file in the browser, SharePoint shows a Markdown or text file in its viewer, and a Word file in
# Word for the web. PDFs keep the plain link: they already open in the browser (Gino, 2026-12-07).
# The next sync or ingest updates links already indexed, without reading the files again.
_OPENS_IN_VIEWER = frozenset({".md", ".txt", ".docx"})
_VIEWER_QUERY = "web=1"


def _nfc(path: Path) -> Path:
    """Use one Unicode form, because macOS can store a name differently from how it was typed."""
    return Path(unicodedata.normalize("NFC", str(path)))


def _resolved(folders: Sequence[Path]) -> list[Path]:
    resolved = []
    for folder in folders:
        try:
            resolved.append(folder.resolve())
        except (OSError, RuntimeError):
            continue  # A folder that can't be resolved approves nothing.
    return resolved


def _approved_roots(scope: ProjectScope) -> list[Path]:
    return _resolved([*scope.local_roots, *(folder.local for folder in scope.synced_folders)])


def sharepoint_link(folder_url: str, relative_parts: Sequence[str]) -> str:
    """A file's address in SharePoint: its synced folder's URL, then its path in that folder.

    The folder URL may be typed with spaces or copied from a browser with %20, so it's decoded once,
    and then every part is encoded once. A file type in _OPENS_IN_VIEWER also gets ?web=1.
    """
    parts = urlsplit(folder_url)
    folder = [segment for segment in unquote(parts.path).split("/") if segment]
    segments = (unicodedata.normalize("NFC", part) for part in [*folder, *relative_parts])
    path = "/" + "/".join(quote(segment, safe=_PATH_SAFE) for segment in segments)
    name = relative_parts[-1] if relative_parts else ""
    query = _VIEWER_QUERY if Path(name).suffix.casefold() in _OPENS_IN_VIEWER else ""
    return urlunsplit(("https", parts.hostname or "", path, query, ""))


def _web_url(path: Path, scope: ProjectScope) -> str | None:
    """A synced file's SharePoint link, from the most specific synced folder holding it."""
    normalized = _nfc(path)
    matches = []
    for folder in scope.synced_folders:
        for root in _resolved([folder.local]):
            if normalized.is_relative_to(_nfc(root)):
                matches.append((len(root.parts), _nfc(root), folder.sharepoint_url))
    if not matches:
        return None
    _, root, url = max(matches, key=lambda match: match[0])
    return sharepoint_link(url, normalized.relative_to(root).parts)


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
        web_url=_web_url(path, scope),
    )


def _read_capped(path: Path, limit: int) -> bytes:
    try:
        descriptor = os.open(path, READ_FLAGS)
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
