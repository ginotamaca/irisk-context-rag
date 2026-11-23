"""Pick the connector for an input. Anything no connector accepts is refused."""

from collections.abc import Sequence

from irisk_context_rag.connectors.base import SourceConnector, UnsupportedSourceError
from irisk_context_rag.connectors.local import LocalConnector
from irisk_context_rag.connectors.sharepoint import SharePointConnector

_CONNECTORS: tuple[SourceConnector, ...] = (LocalConnector(), SharePointConnector())


def connector_for(ref: str, connectors: Sequence[SourceConnector] = _CONNECTORS) -> SourceConnector:
    for connector in connectors:
        if connector.can_handle(ref):
            return connector
    # The input isn't echoed, because a link can carry an access token.
    raise UnsupportedSourceError(
        "Only local paths and allowlisted SharePoint https URLs can be ingested. Nothing was read."
    )
