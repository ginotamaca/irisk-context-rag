"""Placeholder until milestone M10. It recognizes https URLs and makes no network call."""

from irisk_context_rag.connectors.base import ConnectorNotEnabledError
from irisk_context_rag.models import FetchedDocument, ProjectScope, Resolution, SourceItem

_NOT_ENABLED = "SharePoint ingestion isn't enabled yet (planned for M10). Nothing was read."


class SharePointConnector:
    def can_handle(self, ref: str) -> bool:
        return ref.strip().lower().startswith("https://")

    def resolve(self, ref: str, scope: ProjectScope) -> Resolution:
        raise ConnectorNotEnabledError(_NOT_ENABLED)

    def fetch(self, item: SourceItem, scope: ProjectScope) -> FetchedDocument:
        raise ConnectorNotEnabledError(_NOT_ENABLED)
