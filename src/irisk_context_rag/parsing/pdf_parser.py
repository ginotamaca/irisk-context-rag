"""Parse PDFs into blocks with page numbers, estimating headings from font size.

Known limits: no OCR, multi-column pages read straight across, and tables come through as lines
of text. Pages it can't read are reported as warnings rather than silently lost.
"""

import io
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import pdfplumber
from pdfminer.pdfdocument import PDFEncryptionError

from irisk_context_rag.models import ParseOutput
from irisk_context_rag.parsing.base import ParseError, SectionTracker

_HEADING_SIZE_RATIO = 1.15  # A line this much larger than the body text counts as a heading.
_MAX_HEADING_CHARS = 200
_MAX_HEADING_LEVEL = 6
_PARAGRAPH_GAP_RATIO = 0.75  # A gap this share of a line's height starts a new paragraph.
_REPEAT_MIN_PAGES = 3
_REPEAT_SHARE = 0.6  # Text at a page's edge on this share of pages is a header or footer.

_UNDECODED = re.compile(r"\(cid:\d+\)")
_DIGITS = re.compile(r"\d+")


@dataclass(frozen=True)
class _Line:
    page: int
    text: str
    size: float
    top: float
    bottom: float


def _clean_text(text: str) -> tuple[str, bool]:
    """Remove characters the PDF gives no meaning for, and say whether there were any."""
    cleaned, removed = _UNDECODED.subn("", text)
    return " ".join(cleaned.replace("\0", "").split()), removed > 0


def _main_font_size(chars: Sequence[dict]) -> float:
    sizes = Counter(round(char["size"], 1) for char in chars if not char["text"].isspace())
    return sizes.most_common(1)[0][0] if sizes else 0.0


def _read_pages(pdf: pdfplumber.PDF) -> tuple[list[list[_Line]], int, int]:
    """Return each page's lines, and how many pages are images only or have undecodable text."""
    pages: list[list[_Line]] = []
    image_only = 0
    undecoded = 0
    for number, page in enumerate(pdf.pages, start=1):
        lines = []
        page_has_undecoded = False
        for raw in page.extract_text_lines():
            text, had_undecoded = _clean_text(raw["text"])
            page_has_undecoded = page_has_undecoded or had_undecoded
            if text:
                size = _main_font_size(raw["chars"])
                lines.append(_Line(number, text, size, raw["top"], raw["bottom"]))
        if not lines and page.images:
            image_only += 1
        undecoded += page_has_undecoded
        pages.append(lines)
        page.close()  # Releases the page's cached objects, which matters for long documents.
    return pages, image_only, undecoded


def _repeat_key(line: _Line) -> str:
    """Treat "Page 3 of 9" and "Page 4 of 9" as the same running footer."""
    return _DIGITS.sub("#", line.text).casefold()


def _without_repeated_edges(pages: list[list[_Line]]) -> list[list[_Line]]:
    """Drop headers and footers, which would otherwise repeat through the chunks of every page."""
    pages_with_text = [lines for lines in pages if lines]
    if len(pages_with_text) < _REPEAT_MIN_PAGES:
        return pages
    seen: Counter[str] = Counter()
    for lines in pages_with_text:
        seen.update({_repeat_key(lines[0]), _repeat_key(lines[-1])})
    threshold = max(_REPEAT_MIN_PAGES, _REPEAT_SHARE * len(pages_with_text))
    repeated = {key for key, count in seen.items() if count >= threshold}
    return [
        [
            line
            for index, line in enumerate(lines)
            if not (index in (0, len(lines) - 1) and _repeat_key(line) in repeated)
        ]
        for lines in pages
    ]


def _body_size(pages: list[list[_Line]]) -> float:
    """Return the font size most of the text is set in."""
    sizes: Counter[float] = Counter()
    for lines in pages:
        for line in lines:
            sizes[line.size] += len(line.text)
    return sizes.most_common(1)[0][0] if sizes else 0.0


def _is_heading(line: _Line, body_size: float) -> bool:
    return (
        line.size >= body_size * _HEADING_SIZE_RATIO
        and len(line.text) <= _MAX_HEADING_CHARS
        and any(char.isalpha() for char in line.text)
    )


def _group_lines(lines: list[_Line]) -> list[list[_Line]]:
    """Join lines into paragraphs and wrapped headings, using font size and vertical gaps."""
    groups: list[list[_Line]] = []
    for line in lines:
        if groups:
            previous = groups[-1][-1]
            gap = line.top - previous.bottom
            height = previous.bottom - previous.top
            if line.size == previous.size and gap <= height * _PARAGRAPH_GAP_RATIO:
                groups[-1].append(line)
                continue
        groups.append([line])
    return groups


def _build_blocks(pages: list[list[_Line]]) -> ParseOutput:
    body_size = _body_size(pages)
    heading_sizes = sorted(
        {line.size for lines in pages for line in lines if _is_heading(line, body_size)},
        reverse=True,
    )
    levels = {size: min(rank, _MAX_HEADING_LEVEL) for rank, size in enumerate(heading_sizes, 1)}

    tracker = SectionTracker()
    for lines in pages:
        for group in _group_lines(lines):
            first = group[0]
            if _is_heading(first, body_size):
                title = " ".join(line.text for line in group)
                tracker.add_heading(levels[first.size], title, page=first.page)
            else:
                text = "\n".join(line.text for line in group)
                tracker.add_block("paragraph", text, page=first.page)
    return ParseOutput(tracker.finish())


def _is_encryption_error(error: Exception) -> bool:
    """pdfplumber can wrap pdfminer's exception, so look inside it as well."""
    candidates = (error, *error.args, error.__cause__, error.__context__)
    return any(isinstance(candidate, PDFEncryptionError) for candidate in candidates)


class PdfParser:
    def parse(self, content: bytes) -> ParseOutput:
        try:
            with pdfplumber.open(io.BytesIO(content), unicode_norm="NFC") as pdf:
                pages, image_only, undecoded = _read_pages(pdf)
        # The library raises many unrelated types on malformed input, and their messages can quote
        # document content, so every failure becomes one safe message.
        except Exception as error:
            if _is_encryption_error(error):
                raise ParseError("encrypted or password protected") from None
            raise ParseError("not a readable PDF") from None

        output = _build_blocks(_without_repeated_edges(pages))
        if not output.blocks:
            raise ParseError("no extractable text: it may be scanned, and OCR isn't supported")

        warnings = []
        if image_only:
            warnings.append(f"{image_only} page(s) are images with no text, and were left out")
        if undecoded:
            warnings.append(f"{undecoded} page(s) have characters that couldn't be decoded")
        return ParseOutput(output.blocks, tuple(warnings))
