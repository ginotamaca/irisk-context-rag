"""The real Qdrant binary, run as a throwaway instance: a temporary home folder and free ports.

The first run downloads the pinned binary through the setup code into .cache/test-qdrant in this
repo, which git ignores. Every test stops its instance, even when it fails.
"""

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest
from typer.testing import CliRunner

from irisk_context_rag.cli import app
from irisk_context_rag.index.connection import connect
from irisk_context_rag.index.reader import open_reader
from irisk_context_rag.index.writer import open_writer
from irisk_context_rag.service.keys import load_keys
from irisk_context_rag.service.qdrant_process import (
    LOOPBACK,
    find_running,
    stop_service,
)
from irisk_context_rag.service.setup import (
    QDRANT_VERSION,
)
from tests.conftest import REPO_ROOT, Instance

pytestmark = pytest.mark.qdrant
runner = CliRunner()
COLLECTION = "m6_test"


def processes_running(binary: Path) -> list[psutil.Process]:
    found = []
    for process in psutil.process_iter(["exe"]):
        executable = process.info["exe"]
        if executable and os.path.exists(executable) and os.path.samefile(executable, binary):
            found.append(process)
    return found


def non_loopback_addresses() -> list[str]:
    return [
        address.address
        for addresses in psutil.net_if_addrs().values()
        for address in addresses
        if address.family == socket.AF_INET and not address.address.startswith("127.")
    ][:3]


def points(count: int) -> list[object]:
    from qdrant_client.models import PointStruct

    return [
        PointStruct(id=n, vector=[1.0, float(n), 0.5, 0.25], payload={"text": f"n{n}"})
        for n in range(1, count + 1)
    ]


def create_collection(client: object) -> None:
    from qdrant_client.models import Distance, VectorParams

    client.create_collection(  # type: ignore[attr-defined]
        COLLECTION, vectors_config=VectorParams(size=4, distance=Distance.COSINE)
    )


class TestLifecycle:
    def test_start_status_stop_and_repeats(self, instance: Instance) -> None:
        paths = instance.paths
        started = runner.invoke(app, ["start"])
        assert started.exit_code == 0, started.output
        assert f"Started Qdrant {QDRANT_VERSION} in the background" in started.output
        assert f"REST port {instance.rest_port}, gRPC port {instance.grpc_port}" in started.output
        running = find_running(paths)
        assert running is not None

        status = runner.invoke(app, ["status"])
        assert status.exit_code == 0, status.output
        assert "Qdrant service: running" in status.output
        assert f"PID: {running.record.pid}" in status.output
        assert f"version: {QDRANT_VERSION}" in status.output
        assert "  memory: " in status.output and " MB" in status.output
        assert "chunks: none yet" in status.output

        again = runner.invoke(app, ["start"])
        assert again.exit_code == 0
        assert f"already running (PID {running.record.pid}" in again.output
        assert [process.pid for process in processes_running(paths.binary)] == [running.record.pid]

        stopped = runner.invoke(app, ["stop"])
        assert stopped.exit_code == 0, stopped.output
        assert "Stopped. The index is kept" in stopped.output
        assert not psutil.pid_exists(running.record.pid) or (
            psutil.Process(running.record.pid).status() == psutil.STATUS_ZOMBIE
        )
        assert processes_running(paths.binary) == []

        stopped_again = runner.invoke(app, ["stop"])
        assert stopped_again.exit_code == 0
        assert "Qdrant isn't running. Nothing was stopped." in stopped_again.output
        assert runner.invoke(app, ["status"]).exit_code == 3

    def test_the_shutdown_is_clean_on_the_mac(self, instance: Instance) -> None:
        instance.start()
        result = stop_service(instance.paths)
        assert result.stopped is not None
        # Windows has no clean shutdown for a console program, so it's ended there.
        assert result.clean == (sys.platform != "win32")

    def test_files_stay_in_the_home_folder(self, instance: Instance) -> None:
        before = sorted(path.name for path in REPO_ROOT.iterdir())
        instance.start()
        stop_service(instance.paths)
        assert sorted(path.name for path in REPO_ROOT.iterdir()) == before
        names = sorted(path.name for path in instance.paths.home.iterdir())
        assert names == ["bin", "config.toml", "logs", "qdrant", "run", "state"]
        assert (instance.paths.storage).is_dir()

    def test_the_log_holds_no_keys(self, instance: Instance) -> None:
        instance.start()
        stop_service(instance.paths)
        log = instance.paths.log_file.read_text(encoding="utf-8", errors="replace")
        keys = load_keys(instance.paths.state)
        assert keys.read_write not in log
        assert keys.read_only not in log


class TestNetwork:
    def test_only_loopback_even_if_the_shell_says_otherwise(
        self, instance: Instance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("QDRANT__SERVICE__HOST", "0.0.0.0")
        pid = instance.start()
        connections = psutil.Process(pid).net_connections(kind="inet")
        listening = {
            (connection.laddr.ip, connection.laddr.port)
            for connection in connections
            if connection.status == psutil.CONN_LISTEN
        }
        assert {(LOOPBACK, instance.rest_port), (LOOPBACK, instance.grpc_port)} <= listening
        assert {ip for ip, _port in listening} == {LOOPBACK}

        for address in non_loopback_addresses():
            for port in (instance.rest_port, instance.grpc_port):
                with pytest.raises(OSError):
                    socket.create_connection((address, port), timeout=3).close()
        socket.create_connection((LOOPBACK, instance.rest_port), timeout=3).close()

    def test_proxy_settings_never_carry_its_traffic(
        self, instance: Instance, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A proxy would see the API key. Port 9 has nothing listening, so using it would fail."""
        for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
            monkeypatch.setenv(name, "http://127.0.0.1:9")
        for name in ("NO_PROXY", "no_proxy"):
            monkeypatch.delenv(name, raising=False)
        instance.start()
        reader = open_reader(instance.paths)
        assert reader.get_collections().collections == []
        reader.close()


class TestKeys:
    def test_requests_without_the_right_key_are_refused(self, instance: Instance) -> None:
        from qdrant_client.http.exceptions import UnexpectedResponse

        instance.start()
        for key in (None, "x" * 43):
            client = connect(instance.rest_port, key)
            with pytest.raises(UnexpectedResponse) as error:
                client.get_collections()
            assert error.value.status_code in (401, 403)
            client.close()

    def test_grpc_without_a_key_is_refused(self, instance: Instance) -> None:
        import grpc
        from qdrant_client import QdrantClient

        instance.start()
        client = QdrantClient(
            host=LOOPBACK,
            grpc_port=instance.grpc_port,
            prefer_grpc=True,
            https=False,
            check_compatibility=False,
            grpc_options={"grpc.enable_http_proxy": 0},
        )
        with pytest.raises(grpc.RpcError) as error:
            client.get_collections()
        assert error.value.code() == grpc.StatusCode.UNAUTHENTICATED  # type: ignore[attr-defined]
        client.close()

    def test_the_read_only_key_can_read_but_never_write(self, instance: Instance) -> None:
        from qdrant_client.http.exceptions import UnexpectedResponse

        instance.start()
        writer = open_writer(instance.paths)
        reader = open_reader(instance.paths)
        create_collection(writer)
        writer.upsert(COLLECTION, points(2))

        assert [c.name for c in reader.get_collections().collections] == [COLLECTION]
        assert reader.count(COLLECTION, exact=True).count == 2
        attempts = [
            lambda: reader.upsert(COLLECTION, points(3)),
            lambda: reader.delete(COLLECTION, points_selector=[1]),
            lambda: reader.delete_collection(COLLECTION),
            lambda: create_collection(reader),
        ]
        for attempt in attempts:
            with pytest.raises(UnexpectedResponse) as error:
                attempt()
            assert error.value.status_code == 403
        assert reader.count(COLLECTION, exact=True).count == 2
        writer.close()
        reader.close()

    def test_status_counts_chunks_with_the_read_only_key(self, instance: Instance) -> None:
        instance.start()
        writer = open_writer(instance.paths)
        create_collection(writer)
        writer.upsert(COLLECTION, points(3))
        writer.close()
        result = runner.invoke(app, ["status"])
        assert result.exit_code == 0, result.output
        assert f"chunks: 3 in collection {COLLECTION}" in result.output


class TestPersistence:
    def test_a_collection_survives_a_restart(self, instance: Instance) -> None:
        instance.start()
        writer = open_writer(instance.paths)
        create_collection(writer)
        writer.upsert(COLLECTION, points(3))  # Waits until Qdrant has applied the change.
        writer.close()
        assert stop_service(instance.paths).stopped is not None

        instance.start()
        reader = open_reader(instance.paths)
        assert reader.count(COLLECTION, exact=True).count == 3
        stored = reader.retrieve(COLLECTION, ids=[1, 2, 3], with_payload=True)
        assert sorted(point.payload["text"] for point in stored) == ["n1", "n2", "n3"]
        reader.close()


def launcher(kind: str) -> list[str]:
    """`uv run irisk-rag`, or the irisk-rag command uv installed next to Python in .venv/."""
    if kind == "uv run":
        uv = shutil.which("uv")
        if uv is None:
            pytest.skip("uv isn't on PATH")
        return [uv, "run", "--no-sync", "irisk-rag"]
    name = "irisk-rag.exe" if os.name == "nt" else "irisk-rag"
    return [str(Path(sys.executable).parent / name)]


class TestRealCommand:
    @pytest.mark.parametrize("kind", ["uv run", "installed command"])
    def test_qdrant_keeps_running_after_the_start_command_exits(
        self, instance: Instance, kind: str
    ) -> None:
        """Closing the launching command, its terminal or its job object mustn't end Qdrant."""

        def run(*arguments: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [*launcher(kind), *arguments],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )

        started = run("start")
        assert started.returncode == 0, started.stdout + started.stderr
        time.sleep(2)  # Give anything that would end Qdrant with its launcher the time to do it.
        running = find_running(instance.paths)
        assert running is not None

        assert run("status").returncode == 0
        stopped = run("stop")
        assert stopped.returncode == 0, stopped.stdout + stopped.stderr
        assert find_running(instance.paths) is None
        assert run("status").returncode == 3
