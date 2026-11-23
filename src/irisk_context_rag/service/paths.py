"""Where the service keeps its files, all inside the home folder. Nothing here creates them."""

import sys
from dataclasses import dataclass
from pathlib import Path

BINARY_NAME = "qdrant.exe" if sys.platform == "win32" else "qdrant"


@dataclass(frozen=True)
class ServicePaths:
    home: Path

    @property
    def bin(self) -> Path:
        return self.home / "bin"

    @property
    def binary(self) -> Path:
        return self.bin / BINARY_NAME

    @property
    def binary_record(self) -> Path:
        """Which Qdrant version setup installed, and the binary's SHA-256."""
        return self.bin / "qdrant.json"

    @property
    def qdrant(self) -> Path:
        """Qdrant's working folder, which holds the index."""
        return self.home / "qdrant"

    @property
    def storage(self) -> Path:
        return self.qdrant / "storage"

    @property
    def snapshots(self) -> Path:
        return self.qdrant / "snapshots"

    @property
    def state(self) -> Path:
        return self.home / "state"

    @property
    def logs(self) -> Path:
        return self.home / "logs"

    @property
    def log_file(self) -> Path:
        return self.logs / "qdrant.log"

    @property
    def run(self) -> Path:
        return self.home / "run"

    @property
    def run_file(self) -> Path:
        """Identifies the running Qdrant process. Exists only while the service runs."""
        return self.run / "qdrant.json"
