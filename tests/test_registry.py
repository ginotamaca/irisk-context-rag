import socket
from pathlib import Path

import pytest

from irisk_context_rag.connectors.base import ConnectorNotEnabledError, UnsupportedSourceError
from irisk_context_rag.connectors.local import LocalConnector
from irisk_context_rag.connectors.registry import connector_for
from irisk_context_rag.connectors.sharepoint import SharePointConnector
from tests.conftest import make_scope


class TestConnectorChoice:
    @pytest.mark.parametrize("ref", ["docs/a.md", "/abs/a.md", "~/a.md", "C:/docs/a.md", "docs"])
    def test_paths_go_to_the_local_connector(self, ref: str) -> None:
        assert isinstance(connector_for(ref), LocalConnector)

    @pytest.mark.parametrize(
        "ref",
        ["https://example.sharepoint.com/sites/Demo/a.docx", "HTTPS://example.sharepoint.com/a"],
    )
    def test_https_urls_go_to_the_sharepoint_connector(self, ref: str) -> None:
        assert isinstance(connector_for(ref), SharePointConnector)

    @pytest.mark.parametrize(
        "ref",
        [
            "http://example.sharepoint.com/sites/Demo/a.docx",
            "file:///etc/passwd",
            "file:/etc/passwd",
            "ftp://example.com/a.md",
            "s3://bucket/a.md",
            "javascript:alert(1)",
        ],
    )
    def test_other_urls_are_refused(self, ref: str) -> None:
        with pytest.raises(UnsupportedSourceError) as caught:
            connector_for(ref)
        assert ref not in str(caught.value)


class TestSharePointPlaceholder:
    url = "https://example.sharepoint.com/sites/Demo/a.docx?token=abc123"

    def test_resolve_says_not_enabled_without_using_the_network(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def no_network(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("the placeholder must not open a network connection")

        monkeypatch.setattr(socket, "socket", no_network)
        with pytest.raises(ConnectorNotEnabledError, match="isn't enabled yet") as caught:
            SharePointConnector().resolve(self.url, make_scope(tmp_path))
        assert "abc123" not in str(caught.value)
