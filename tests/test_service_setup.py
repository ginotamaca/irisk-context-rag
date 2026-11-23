"""`setup qdrant`: the pinned download, its checks, and unpacking only the binary. No network."""

import hashlib
import io
import json
import os
import re
import tarfile
import zipfile
from importlib.metadata import version
from pathlib import Path
from urllib.request import Request

import pytest
from typer.testing import CliRunner

from irisk_context_rag.cli import app
from irisk_context_rag.service import setup
from irisk_context_rag.service.paths import BINARY_NAME, ServicePaths
from irisk_context_rag.service.setup import (
    PINNED_ASSETS,
    QDRANT_VERSION,
    QdrantAsset,
    QdrantSetupError,
    asset_for,
    binary_intact,
    install_qdrant,
    installed_problem,
    read_binary_record,
)

runner = CliRunner()
BINARY = b"#!/bin/sh\necho pretend qdrant\n" * 100


def tar_gz(members: list[tarfile.TarInfo | tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for member in members:
            if isinstance(member, tarfile.TarInfo):
                tar.addfile(member)
            else:
                info = tarfile.TarInfo(member[0])
                info.size = len(member[1])
                tar.addfile(info, io.BytesIO(member[1]))
    return buffer.getvalue()


def zip_bytes(members: list[tuple[str, bytes]]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zip_file:
        for name, data in members:
            zip_file.writestr(name, data)
    return buffer.getvalue()


def asset_for_bytes(archive: bytes, kind: str = "tar") -> QdrantAsset:
    name, binary = ("test.tar.gz", "qdrant") if kind == "tar" else ("test.zip", "qdrant.exe")
    return QdrantAsset(
        platform_label="test",
        archive=name,
        sha256=hashlib.sha256(archive).hexdigest(),
        size_bytes=len(archive),
        binary_name=binary,
    )


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Serve whatever bytes a test sets, in place of the real download, and count the requests."""
    state: dict[str, object] = {"body": b"", "requests": 0}

    def fake_open(url: str) -> io.BytesIO:
        state["requests"] = int(state["requests"]) + 1  # type: ignore[arg-type]
        state["url"] = url
        body = state["body"]
        if isinstance(body, Exception):
            raise body
        return io.BytesIO(body)  # type: ignore[arg-type]

    monkeypatch.setattr(setup, "_open", fake_open)
    return state


@pytest.fixture
def paths(isolated_home: Path) -> ServicePaths:
    return ServicePaths(isolated_home)


def bin_contents(paths: ServicePaths) -> list[str]:
    return sorted(path.name for path in paths.bin.iterdir())


class TestInstall:
    def test_installs_only_the_binary_from_a_tar_archive(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        archive = tar_gz([("qdrant", BINARY), ("LICENSE", b"text"), ("README.md", b"text")])
        served["body"] = archive
        install_qdrant(paths, asset_for_bytes(archive))

        assert paths.binary.read_bytes() == BINARY
        assert bin_contents(paths) == sorted([BINARY_NAME, "qdrant.json"])
        record = read_binary_record(paths)
        assert record is not None
        assert record.version == QDRANT_VERSION
        assert record.binary_sha256 == hashlib.sha256(BINARY).hexdigest()

    def test_installs_from_a_zip_archive(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        archive = zip_bytes([("qdrant.exe", BINARY)])
        served["body"] = archive
        install_qdrant(paths, asset_for_bytes(archive, "zip"))
        assert paths.binary.read_bytes() == BINARY

    @pytest.mark.skipif(os.name != "posix", reason="Windows has no execute permission bits")
    def test_the_binary_is_executable(self, paths: ServicePaths, served: dict[str, object]) -> None:
        archive = tar_gz([("qdrant", BINARY)])
        served["body"] = archive
        install_qdrant(paths, asset_for_bytes(archive))
        assert paths.binary.stat().st_mode & 0o777 == 0o755

    def test_a_leading_dot_slash_is_accepted(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        archive = tar_gz([("./qdrant", BINARY)])
        served["body"] = archive
        install_qdrant(paths, asset_for_bytes(archive))
        assert paths.binary.read_bytes() == BINARY


class TestRefusals:
    def refused(
        self, paths: ServicePaths, served: dict[str, object], archive: bytes, asset: QdrantAsset
    ) -> str:
        served["body"] = archive
        with pytest.raises(QdrantSetupError) as error:
            install_qdrant(paths, asset)
        assert bin_contents(paths) == []  # No binary, no record, no leftovers.
        return str(error.value)

    def test_a_changed_byte_is_refused(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        archive = tar_gz([("qdrant", BINARY)])
        tampered = archive[:-1] + bytes([archive[-1] ^ 1])
        message = self.refused(paths, served, tampered, asset_for_bytes(archive))
        assert "SHA-256 doesn't match" in message

    def test_a_larger_download_is_stopped(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        archive = tar_gz([("qdrant", BINARY)])
        message = self.refused(paths, served, archive + b"extra", asset_for_bytes(archive))
        assert "larger than the pinned size" in message

    def test_a_smaller_download_is_refused(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        archive = tar_gz([("qdrant", BINARY)])
        message = self.refused(paths, served, archive[:-10], asset_for_bytes(archive))
        assert "smaller than the pinned size" in message

    def test_a_network_failure_is_reported(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        archive = tar_gz([("qdrant", BINARY)])
        served["body"] = OSError("no route to host")
        with pytest.raises(QdrantSetupError, match="the download failed"):
            install_qdrant(paths, asset_for_bytes(archive))
        assert bin_contents(paths) == []

    @pytest.mark.parametrize(
        "members",
        [
            [("LICENSE", b"text")],
            [("qdrant-1.20.0/qdrant", BINARY)],
            [("../qdrant", BINARY)],
            [("qdrant", BINARY), ("./qdrant", BINARY)],
        ],
        ids=["missing", "in-a-folder", "parent-folder", "twice"],
    )
    def test_only_one_exact_name_is_taken(
        self,
        paths: ServicePaths,
        served: dict[str, object],
        members: list[tuple[str, bytes]],
    ) -> None:
        archive = tar_gz(members)  # type: ignore[arg-type]
        message = self.refused(paths, served, archive, asset_for_bytes(archive))
        assert "exactly one file named qdrant" in message
        assert not (paths.home.parent / "qdrant").exists()

    @pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.DIRTYPE])
    def test_a_link_or_folder_named_qdrant_is_refused(
        self, paths: ServicePaths, served: dict[str, object], kind: bytes
    ) -> None:
        link = tarfile.TarInfo("qdrant")
        link.type = kind
        link.linkname = "/bin/sh"
        archive = tar_gz([link])
        message = self.refused(paths, served, archive, asset_for_bytes(archive))
        assert "isn't a regular file" in message

    def test_an_oversized_binary_is_refused(
        self, paths: ServicePaths, served: dict[str, object], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(setup, "MAX_BINARY_BYTES", len(BINARY) - 1)
        archive = tar_gz([("qdrant", BINARY)])
        message = self.refused(paths, served, archive, asset_for_bytes(archive))
        assert "unexpectedly large" in message

    def test_a_corrupt_archive_is_refused(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        archive = b"not a real archive" * 50
        message = self.refused(paths, served, archive, asset_for_bytes(archive))
        assert "can't be unpacked" in message

    def test_a_failure_keeps_the_earlier_install(
        self, paths: ServicePaths, served: dict[str, object]
    ) -> None:
        good = tar_gz([("qdrant", BINARY)])
        served["body"] = good
        install_qdrant(paths, asset_for_bytes(good))
        before = (paths.binary_record.read_bytes(), paths.binary.read_bytes())

        bad = tar_gz([("qdrant", b"other")])
        served["body"] = bad[:-1] + b"x"
        with pytest.raises(QdrantSetupError):
            install_qdrant(paths, asset_for_bytes(bad))
        assert (paths.binary_record.read_bytes(), paths.binary.read_bytes()) == before
        assert bin_contents(paths) == sorted([BINARY_NAME, "qdrant.json"])


class TestRedirects:
    def redirect(self, url: str) -> object:
        handler = setup._HttpsOnlyRedirects()
        request = Request("https://github.com/qdrant/qdrant/releases/download/v1/x.zip")
        return handler.redirect_request(request, None, 302, "Found", {}, url)

    def test_an_https_redirect_is_followed(self) -> None:
        assert self.redirect("https://release-assets.githubusercontent.com/x") is not None

    @pytest.mark.parametrize("url", ["http://example.com/x", "ftp://example.com/x"])
    def test_any_other_scheme_is_refused(self, url: str) -> None:
        with pytest.raises(QdrantSetupError, match="non-https"):
            self.redirect(url)


class TestPins:
    @pytest.mark.parametrize(
        ("system", "machine", "archive"),
        [
            ("darwin", "arm64", "qdrant-aarch64-apple-darwin.tar.gz"),
            ("win32", "AMD64", "qdrant-x86_64-pc-windows-msvc.zip"),
        ],
    )
    def test_supported_machines(self, system: str, machine: str, archive: str) -> None:
        assert asset_for(system, machine).archive == archive

    @pytest.mark.parametrize(
        ("system", "machine"), [("darwin", "x86_64"), ("linux", "x86_64"), ("win32", "ARM64")]
    )
    def test_other_machines_are_refused(self, system: str, machine: str) -> None:
        with pytest.raises(QdrantSetupError, match="No Qdrant build is pinned"):
            asset_for(system, machine)

    @pytest.mark.parametrize("asset", PINNED_ASSETS.values(), ids=lambda asset: asset.archive)
    def test_each_pin_is_complete(self, asset: QdrantAsset) -> None:
        assert asset.url == (
            f"https://github.com/qdrant/qdrant/releases/download/v{QDRANT_VERSION}/{asset.archive}"
        )
        assert re.fullmatch(r"[0-9a-f]{64}", asset.sha256)
        assert 10_000_000 < asset.size_bytes < 100_000_000

    def test_the_client_library_matches_the_server_version(self) -> None:
        """qdrant-client supports servers one minor version either side. Keep them together."""
        client = version("qdrant-client").split(".")[:2]
        assert client == QDRANT_VERSION.split(".")[:2]


class TestInstalledState:
    def install(self, paths: ServicePaths, record: dict[str, str], binary: bytes = BINARY) -> None:
        paths.bin.mkdir(parents=True)
        paths.binary.write_bytes(binary)
        paths.binary_record.write_text(json.dumps(record), encoding="utf-8")

    def test_nothing_installed(self, paths: ServicePaths) -> None:
        assert installed_problem(paths) == "Qdrant isn't set up yet. Run: irisk-rag setup qdrant"
        assert not binary_intact(paths)

    def test_installed_and_intact(self, paths: ServicePaths) -> None:
        sha = hashlib.sha256(BINARY).hexdigest()
        self.install(paths, {"version": QDRANT_VERSION, "binary_sha256": sha})
        assert installed_problem(paths) is None
        assert binary_intact(paths)

    def test_a_changed_binary_is_not_intact(self, paths: ServicePaths) -> None:
        sha = hashlib.sha256(BINARY).hexdigest()
        self.install(paths, {"version": QDRANT_VERSION, "binary_sha256": sha}, b"changed")
        assert installed_problem(paths) is None  # Start reads only the record.
        assert not binary_intact(paths)  # Setup checks the bytes, and replaces it.

    def test_an_older_version_needs_setup_again(self, paths: ServicePaths) -> None:
        self.install(paths, {"version": "1.19.2", "binary_sha256": "x"})
        problem = installed_problem(paths)
        assert problem is not None
        assert "Qdrant 1.19.2 is set up" in problem
        assert "irisk-rag setup qdrant" in problem

    def test_a_record_without_a_binary(self, paths: ServicePaths) -> None:
        self.install(paths, {"version": QDRANT_VERSION, "binary_sha256": "x"})
        paths.binary.unlink()
        assert installed_problem(paths) is not None


class TestSetupCommand:
    @pytest.fixture
    def this_machine(self, monkeypatch: pytest.MonkeyPatch) -> QdrantAsset:
        archive = tar_gz([(BINARY_NAME, BINARY)])
        asset = QdrantAsset(
            platform_label="this test",
            archive="test.tar.gz",
            sha256=hashlib.sha256(archive).hexdigest(),
            size_bytes=len(archive),
            binary_name=BINARY_NAME,
        )
        monkeypatch.setattr("irisk_context_rag.cli.this_machine_asset", lambda: asset)
        monkeypatch.setattr(setup, "_open", lambda _url: io.BytesIO(archive))
        return asset

    def test_downloads_and_creates_keys(
        self, isolated_home: Path, this_machine: QdrantAsset
    ) -> None:
        result = runner.invoke(app, ["setup", "qdrant"])
        assert result.exit_code == 0, result.output
        paths = ServicePaths(isolated_home)
        assert f"Downloading Qdrant {QDRANT_VERSION} for this test" in result.output
        assert "SHA-256 matches the pinned value" in result.output
        assert f"To undo, delete that folder: {paths.bin}" in result.output
        assert "Created the two Qdrant API keys" in result.output
        assert sorted(path.name for path in isolated_home.iterdir()) == ["bin", "state"]
        assert binary_intact(paths)

    def test_a_second_run_downloads_nothing(
        self, isolated_home: Path, this_machine: QdrantAsset, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert runner.invoke(app, ["setup", "qdrant"]).exit_code == 0

        def no_download(_url: str) -> None:
            raise AssertionError("downloaded again")

        monkeypatch.setattr(setup, "_open", no_download)
        result = runner.invoke(app, ["setup", "qdrant"])
        assert result.exit_code == 0, result.output
        assert "already set up" in result.output
        assert "Nothing was downloaded" in result.output
        assert "Created the two" not in result.output

    def test_a_failed_download_explains(
        self, isolated_home: Path, this_machine: QdrantAsset, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(setup, "_open", lambda _url: io.BytesIO(b"wrong"))
        result = runner.invoke(app, ["setup", "qdrant"])
        assert result.exit_code == 1
        assert "Setup failed: the download is smaller than the pinned size" in result.output
        assert not ServicePaths(isolated_home).binary.exists()

    def test_an_unsupported_machine_downloads_nothing(
        self, isolated_home: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "irisk_context_rag.cli.this_machine_asset", lambda: asset_for("linux", "x86_64")
        )
        result = runner.invoke(app, ["setup", "qdrant"])
        assert result.exit_code == 1
        assert "No Qdrant build is pinned" in result.output
        assert not isolated_home.exists()


@pytest.mark.network
def test_the_pins_match_the_github_release() -> None:
    """Read the release's asset list from GitHub's API. Downloads no binary."""
    from urllib.request import urlopen

    url = f"https://api.github.com/repos/qdrant/qdrant/releases/tags/v{QDRANT_VERSION}"
    with urlopen(url, timeout=30) as response:
        assets = {asset["name"]: asset for asset in json.load(response)["assets"]}
    for pin in PINNED_ASSETS.values():
        listed = assets[pin.archive]
        assert listed["digest"] == f"sha256:{pin.sha256}"
        assert listed["size"] == pin.size_bytes
        assert listed["browser_download_url"] == pin.url
