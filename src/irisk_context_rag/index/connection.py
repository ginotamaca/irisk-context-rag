"""Open a Qdrant client for the local service: loopback only, plain HTTP, never through a proxy.

The traffic never leaves this computer, so there's no TLS, and qdrant-client's warning about an API
key sent without it is silenced. Proxy settings in the environment are ignored, so a key can't be
sent to a proxy. qdrant-client is imported inside the function because importing it takes about a
second, and most commands never need it.
"""

import warnings
from typing import TYPE_CHECKING

from irisk_context_rag.service.qdrant_process import LOOPBACK

if TYPE_CHECKING:
    from qdrant_client import QdrantClient

TIMEOUT_SECONDS = 30


def connect(rest_port: int, api_key: str | None) -> "QdrantClient":
    from qdrant_client import QdrantClient

    with warnings.catch_warnings():
        warnings.filterwarnings(
            "ignore", message="Api key is used with an insecure connection", category=UserWarning
        )
        return QdrantClient(
            host=LOOPBACK,
            port=rest_port,
            https=False,
            api_key=api_key,
            prefer_grpc=False,
            timeout=TIMEOUT_SECONDS,
            # The server and client versions are pinned together, and a test checks it.
            check_compatibility=False,
            trust_env=False,  # Passed to httpx: ignore proxy settings in the environment.
        )
