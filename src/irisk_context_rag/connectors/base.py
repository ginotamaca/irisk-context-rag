"""The interface every source connector implements."""

import re
from typing import Protocol

from irisk_context_rag.models import FetchedDocument, ProjectScope, Resolution, SourceItem

# Needs at least two scheme characters, so a Windows drive letter isn't mistaken for a URL.
_URL_LIKE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]+:")


class SourceRefusedError(Exception):
    """A document failed the approval rules. The message is the reason, safe to show."""


class UnsupportedSourceError(Exception):
    """No connector accepts this kind of input."""


class ConnectorNotEnabledError(Exception):
    """The connector for this input exists but can't be used yet."""


def looks_like_url(ref: str) -> bool:
    return _URL_LIKE.match(ref.strip()) is not None


class SourceConnector(Protocol):
    def can_handle(self, ref: str) -> bool:
        """Say whether this connector is the right one for an input. Touches nothing."""
        ...

    def resolve(self, ref: str, scope: ProjectScope) -> Resolution:
        """Apply the approval rules. Reads names and metadata only, never document content."""
        ...

    def fetch(self, item: SourceItem, scope: ProjectScope) -> FetchedDocument:
        """Read an approved document, rechecking approval because the source may have changed."""
        ...
