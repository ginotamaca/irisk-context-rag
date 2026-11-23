"""Data types passed between pipeline stages. Imports nothing else from this project."""

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class SyncedFolder:
    """A folder the OneDrive app keeps in step with a SharePoint folder (FD11)."""

    local: Path
    sharepoint_url: str  # Only builds links to files. Nothing fetches it.


@dataclass(frozen=True)
class ProjectScope:
    """What one project is allowed to ingest."""

    project_id: str
    local_roots: tuple[Path, ...]
    sharepoint_allow: tuple[str, ...]
    allowed_extensions: frozenset[str]
    max_file_bytes: int
    synced_folders: tuple[SyncedFolder, ...] = ()  # Approved like local roots.


@dataclass(frozen=True)
class SourceItem:
    """An approved document: its identity and metadata, never its content."""

    source_type: str
    source_key: str  # Stable identity, used for document IDs.
    locator: str  # How the connector finds the document again.
    display_path: str  # What people see in reports and citations.
    file_type: str  # Lowercase extension, such as ".md".
    size_bytes: int
    modified_at: datetime
    web_url: str | None = None  # Where people open it in SharePoint, for a synced file.


@dataclass(frozen=True)
class RefusedSource:
    display_path: str
    reason: str


@dataclass(frozen=True)
class Resolution:
    """The outcome of checking a path or URL against a project's approval rules."""

    accepted: tuple[SourceItem, ...] = ()
    refused: tuple[RefusedSource, ...] = ()


@dataclass(frozen=True)
class FetchedDocument:
    """A document's bytes and source metadata, which is all that later stages receive."""

    item: SourceItem
    content: bytes
    sha256: str


@dataclass(frozen=True)
class Block:
    """One structural piece of a document, such as a paragraph, code block or table."""

    kind: str  # paragraph, list, quote, code, table, html, metadata or heading.
    text: str
    section_path: tuple[str, ...] = ()
    start_line: int | None = None
    end_line: int | None = None
    page: int | None = None


@dataclass(frozen=True)
class ParseOutput:
    """What a parser produces. Warnings describe content it had to leave out."""

    blocks: tuple[Block, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ParsedDocument:
    """A parser's output with the source it came from, which is all that the chunker receives."""

    item: SourceItem
    blocks: tuple[Block, ...]
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Chunk:
    ordinal: int
    text: str  # What evidence returns.
    embed_text: str  # The heading path plus the text, which is what gets embedded.
    section_path: tuple[str, ...]
    start_line: int | None
    end_line: int | None
    page: int | None
    end_page: int | None
    token_count: int
    identifiers: tuple[str, ...]
