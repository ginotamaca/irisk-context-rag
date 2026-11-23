"""Download and install the pinned Qdrant binary: what `irisk-rag setup qdrant` runs.

The archive's size and SHA-256 are pinned below, copied from the GitHub release's asset metadata on
2026-11-10, so a download that differs by a single byte is refused before anything is unpacked.
Only the binary is read out of the archive, by its exact name, so a crafted archive can't write
anywhere else. The qdrant-client library is pinned to the same minor version in pyproject.toml.
"""

import hashlib
import http.client
import json
import os
import platform
import sys
import tarfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from irisk_context_rag.service.paths import ServicePaths

QDRANT_VERSION = "1.20.0"
SETUP_COMMAND = "irisk-rag setup qdrant"
MAX_BINARY_BYTES = 512 * 1024 * 1024  # The 1.20.0 binaries are well under this.

_RELEASE_URL = f"https://github.com/qdrant/qdrant/releases/download/v{QDRANT_VERSION}/"
_CHUNK_BYTES = 1024 * 1024
_DOWNLOAD_TIMEOUT_SECONDS = 60  # For each read, not for the whole download.


class QdrantSetupError(Exception):
    """Qdrant couldn't be downloaded or installed. The previous install, if any, is untouched."""


@dataclass(frozen=True)
class QdrantAsset:
    """One platform's release archive, as GitHub lists it."""

    platform_label: str
    archive: str
    sha256: str
    size_bytes: int
    binary_name: str  # The binary's name inside the archive.

    @property
    def url(self) -> str:
        return _RELEASE_URL + self.archive


PINNED_ASSETS = {
    ("darwin", "arm64"): QdrantAsset(
        platform_label="macOS on Apple Silicon",
        archive="qdrant-aarch64-apple-darwin.tar.gz",
        sha256="531904e822050790bb8c1da6705f801ee48b91eb4c229d0d605ff06f6331b20a",
        size_bytes=29_070_255,
        binary_name="qdrant",
    ),
    ("win32", "amd64"): QdrantAsset(
        platform_label="Windows x64, for development",
        archive="qdrant-x86_64-pc-windows-msvc.zip",
        sha256="6d13553584fd0411f00637519e293331ff0aa1fb79bd9e30db45839bb75de2be",
        size_bytes=30_801_664,
        binary_name="qdrant.exe",
    ),
}


def asset_for(system: str, machine: str) -> QdrantAsset:
    asset = PINNED_ASSETS.get((system, machine.lower()))
    if asset is None:
        raise QdrantSetupError(
            f"No Qdrant build is pinned for {system} on {machine}. The tool runs on macOS on "
            "Apple Silicon, and on Windows x64 for development"
        )
    return asset


def this_machine_asset() -> QdrantAsset:
    return asset_for(sys.platform, platform.machine())


@dataclass(frozen=True)
class InstalledQdrant:
    version: str
    binary_sha256: str


def read_binary_record(paths: ServicePaths) -> InstalledQdrant | None:
    try:
        data = json.loads(paths.binary_record.read_text(encoding="utf-8"))
        return InstalledQdrant(str(data["version"]), str(data["binary_sha256"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def installed_problem(paths: ServicePaths) -> str | None:
    """Return why the pinned Qdrant can't be started yet, or None if it can."""
    record = read_binary_record(paths)
    if record is None or not paths.binary.is_file():
        return f"Qdrant isn't set up yet. Run: {SETUP_COMMAND}"
    if record.version != QDRANT_VERSION:
        return (
            f"Qdrant {record.version} is set up, but this version of the tool uses "
            f"{QDRANT_VERSION}. Run: {SETUP_COMMAND}"
        )
    return None


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def binary_intact(paths: ServicePaths) -> bool:
    """Return whether the pinned version is installed and its binary is byte for byte as set up."""
    record = read_binary_record(paths)
    if installed_problem(paths) is not None or record is None:
        return False
    try:
        return _file_sha256(paths.binary) == record.binary_sha256
    except OSError:
        return False


class _HttpsOnlyRedirects(HTTPRedirectHandler):
    """GitHub redirects release downloads to its file host. Never follow one to plain http."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme != "https":
            raise QdrantSetupError("the download was redirected to a non-https address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str) -> BinaryIO:
    """Open a download. Tests replace this, so they never use the network."""
    return build_opener(_HttpsOnlyRedirects()).open(url, timeout=_DOWNLOAD_TIMEOUT_SECONDS)


def _download(asset: QdrantAsset, destination: Path) -> None:
    """Save the archive, refusing it unless its size and SHA-256 match the pinned values."""
    digest = hashlib.sha256()
    received = 0
    try:
        with _open(asset.url) as response, destination.open("xb") as file:
            while chunk := response.read(_CHUNK_BYTES):
                received += len(chunk)
                if received > asset.size_bytes:
                    raise QdrantSetupError("the download is larger than the pinned size")
                digest.update(chunk)
                file.write(chunk)
    except (OSError, http.client.HTTPException) as exc:
        raise QdrantSetupError(f"the download failed ({exc})") from None
    if received != asset.size_bytes:
        raise QdrantSetupError("the download is smaller than the pinned size")
    if digest.hexdigest() != asset.sha256:
        raise QdrantSetupError("the download's SHA-256 doesn't match the pinned value")


def _copy_capped(source: BinaryIO, destination: Path) -> str:
    """Write source to a new file, stopping at the size cap, and return its SHA-256."""
    digest = hashlib.sha256()
    written = 0
    with destination.open("xb") as file:
        while chunk := source.read(_CHUNK_BYTES):
            written += len(chunk)
            if written > MAX_BINARY_BYTES:
                raise QdrantSetupError("the binary in the archive is unexpectedly large")
            digest.update(chunk)
            file.write(chunk)
    return digest.hexdigest()


def _only_match[T](members: list[T], names: list[str], wanted: str) -> T:
    # Exact names only: "../qdrant" or "folder/qdrant" never match, so nothing lands elsewhere.
    found = [member for member, name in zip(members, names, strict=True) if name == wanted]
    if len(found) != 1:
        raise QdrantSetupError(f"the archive doesn't hold exactly one file named {wanted}")
    return found[0]


@contextmanager
def _binary_in_tar(archive: Path, wanted: str) -> Iterator[BinaryIO]:
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        member = _only_match(members, [m.name.removeprefix("./") for m in members], wanted)
        if not member.isreg():
            raise QdrantSetupError(f"{wanted} in the archive isn't a regular file")
        extracted = tar.extractfile(member)
        if extracted is None:
            raise QdrantSetupError(f"{wanted} in the archive can't be read")
        with extracted:
            yield extracted


@contextmanager
def _binary_in_zip(archive: Path, wanted: str) -> Iterator[BinaryIO]:
    with zipfile.ZipFile(archive) as zip_file:
        members = zip_file.infolist()
        member = _only_match(members, [m.filename for m in members], wanted)
        if member.is_dir():
            raise QdrantSetupError(f"{wanted} in the archive isn't a regular file")
        with zip_file.open(member) as extracted:
            yield extracted


def _extract_binary(archive: Path, asset: QdrantAsset, destination: Path) -> str:
    """Copy only the binary out of the archive, and return its SHA-256."""
    opener = _binary_in_zip if asset.archive.endswith(".zip") else _binary_in_tar
    try:
        with opener(archive, asset.binary_name) as source:
            return _copy_capped(source, destination)
    except (tarfile.TarError, zipfile.BadZipFile, EOFError, OSError) as exc:
        raise QdrantSetupError(f"the archive can't be unpacked ({exc})") from None


def _write_binary_record(paths: ServicePaths, record: InstalledQdrant) -> None:
    data = {"version": record.version, "binary_sha256": record.binary_sha256}
    temporary = paths.binary_record.with_name(f".{paths.binary_record.name}.new")
    temporary.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    temporary.replace(paths.binary_record)  # One step, so a crash can't leave half a file.


def install_qdrant(paths: ServicePaths, asset: QdrantAsset) -> None:
    """Download, verify and install the binary. On any failure the previous install stays."""
    paths.bin.mkdir(parents=True, exist_ok=True)
    archive = paths.bin / f".{asset.archive}.download"
    staged = paths.bin / f".{paths.binary.name}.new"
    try:
        archive.unlink(missing_ok=True)  # Left behind if an earlier run was killed.
        staged.unlink(missing_ok=True)
        _download(asset, archive)
        binary_sha256 = _extract_binary(archive, asset, staged)
        try:
            if os.name == "posix":
                staged.chmod(0o755)
            staged.replace(paths.binary)
        except OSError as exc:
            raise QdrantSetupError(f"the binary can't be put in place ({exc})") from None
    finally:
        archive.unlink(missing_ok=True)
        staged.unlink(missing_ok=True)
    _write_binary_record(paths, InstalledQdrant(QDRANT_VERSION, binary_sha256))
