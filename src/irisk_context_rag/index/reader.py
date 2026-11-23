"""The read path's connection to Qdrant, for search, status and MCP.

It holds only the read-only key, so Qdrant itself refuses any write made through it (D10). The
architecture test stops this module, retrieval and MCP from importing the read-write key or the
writer.
"""

from typing import TYPE_CHECKING

from irisk_context_rag.index.connection import connect
from irisk_context_rag.service.keys import read_only_key
from irisk_context_rag.service.paths import ServicePaths
from irisk_context_rag.service.qdrant_process import require_running

if TYPE_CHECKING:
    from qdrant_client import QdrantClient


def open_reader(paths: ServicePaths) -> "QdrantClient":
    """Connect with the read-only key. Never starts Qdrant: raises ServiceNotRunningError."""
    record = require_running(paths)
    return connect(record.rest_port, read_only_key(paths.state))
