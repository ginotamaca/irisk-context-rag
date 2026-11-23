"""Parse Word documents into blocks under their heading path.

DOCX files have no stored page or line numbers, so citations use the section. Comments, headers,
footers and images are left out. Tracked changes, content controls and text boxes are left out too,
with a warning, because they can hold real document text.
"""

import io
import re
import zipfile

import docx
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph

from irisk_context_rag.models import ParseOutput
from irisk_context_rag.parsing.base import ParseError, SectionTracker, normalize_text

# A DOCX file is a zip archive, so a small file can expand enormously. Python reads no further than
# the sizes declared here, so checking them before opening anything is enough.
MAX_EXPANDED_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10_000

_HEADING_STYLE = re.compile(r"heading (\d)", re.IGNORECASE)
_MAX_STYLE_DEPTH = 10

_SKIPPED_CONTENT = (
    (".//w:ins | .//w:del", "tracked changes were left out"),
    ("./w:sdt", "content controls were left out"),
    (".//w:txbxContent", "text boxes were left out"),
)


def _check_archive(content: bytes) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entries = archive.infolist()
    except zipfile.BadZipFile:
        raise ParseError("not a valid DOCX file") from None
    expanded = sum(entry.file_size for entry in entries)
    if len(entries) > MAX_ARCHIVE_ENTRIES or expanded > MAX_EXPANDED_BYTES:
        raise ParseError("its contents expand beyond the safety limit")


def _heading_level(paragraph: Paragraph) -> int | None:
    """Return a paragraph's heading level, following custom styles back to the built-in ones."""
    style = paragraph.style
    for _ in range(_MAX_STYLE_DEPTH):
        if style is None:
            return None
        name = style.name or ""
        if name.casefold() == "title":
            return 0
        match = _HEADING_STYLE.fullmatch(name)
        if match:
            return int(match.group(1))
        style = style.base_style
    return None


def _is_list_item(paragraph: Paragraph) -> bool:
    style_name = paragraph.style.name if paragraph.style is not None else None
    if (style_name or "").casefold().startswith("list"):
        return True
    properties = paragraph._p.pPr
    return properties is not None and properties.numPr is not None


def _single_line(text: str) -> str:
    return " ".join(normalize_text(text).split())


def _cell_text(cell: _Cell) -> str:
    """Return a cell's text on one line, including any tables nested inside it."""
    parts = [_single_line(paragraph.text) for paragraph in cell.paragraphs]
    for table in cell.tables:
        for row in table.rows:
            parts.extend(_cell_text(nested) for nested in row.cells)
    return " ".join(part for part in parts if part)


def _row_cells(row) -> list[str]:
    """Return a row's cells. A merged cell appears repeatedly, so its text is only used once."""
    cells = []
    previous = None
    for cell in row.cells:
        cells.append("" if cell._tc is previous else _cell_text(cell).replace("|", "\\|"))
        previous = cell._tc
    return cells


def _table_text(table: Table) -> str:
    """Write a table in Markdown form, so the chunker can repeat its header if it has to split."""
    rows = [cells for cells in (_row_cells(row) for row in table.rows) if any(cells)]
    if not rows:
        return ""
    width = max(len(cells) for cells in rows)
    lines = [f"| {' | '.join(cells)} |" for cells in rows]
    lines.insert(1, "|" + "---|" * width)
    return "\n".join(lines)


def _read_blocks(document) -> ParseOutput:
    tracker = SectionTracker()
    list_items: list[str] = []

    def flush_list() -> None:
        if list_items:
            tracker.add_block("list", "\n".join(list_items))
            list_items.clear()

    for element in document.iter_inner_content():
        if isinstance(element, Table):
            flush_list()
            text = _table_text(element)
            if text:
                tracker.add_block("table", text)
            continue
        text = normalize_text(element.text).strip()
        if not text:
            continue
        level = _heading_level(element)
        if level is not None:
            flush_list()
            tracker.add_heading(level, _single_line(text))
        elif _is_list_item(element):
            list_items.append(f"- {_single_line(text)}")
        else:
            flush_list()
            tracker.add_block("paragraph", text)
    flush_list()

    body = document.element.body
    warnings = tuple(message for query, message in _SKIPPED_CONTENT if body.xpath(query))
    return ParseOutput(tracker.finish(), warnings)


class DocxParser:
    def parse(self, content: bytes) -> ParseOutput:
        _check_archive(content)
        # The library raises many unrelated types on malformed input, and their messages can quote
        # document content, so every failure becomes one safe message.
        try:
            output = _read_blocks(docx.Document(io.BytesIO(content)))
        except Exception:
            raise ParseError("not a valid DOCX file") from None
        if not output.blocks:
            raise ParseError("no text found in the document body")
        return output
