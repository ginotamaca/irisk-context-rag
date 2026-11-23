"""Build synthetic PDF and DOCX files at test time, so no binary fixtures live in the repo."""

import io
import zipfile
from collections.abc import Callable, Sequence

import docx

# One line of text and its font size, or GAP for extra vertical space.
PdfLine = tuple[float, str] | None
GAP: PdfLine = None
IMAGE_ONLY = "image-only page"

_LINE_SPACING = 1.2
_GAP_POINTS = 24
_TOP_OF_PAGE = 740.0


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _page_stream(page: Sequence[PdfLine] | str) -> bytes:
    if page == IMAGE_ONLY:
        return b"q 100 0 0 100 72 600 cm /Im0 Do Q"
    commands = []
    y = _TOP_OF_PAGE
    for line in page:
        if line is GAP:
            y -= _GAP_POINTS
            continue
        size, text = line
        commands.append(f"BT /F1 {size} Tf 72 {y} Td ({_escape(text)}) Tj ET")
        y -= size * _LINE_SPACING
    return "\n".join(commands).encode("latin-1")


def build_pdf(pages: Sequence[Sequence[PdfLine] | str], *, encrypted: bool = False) -> bytes:
    """Write a minimal but valid PDF with real text, fonts and page structure."""
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        4: (
            b"<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /ColorSpace /DeviceGray "
            b"/BitsPerComponent 8 /Length 1 >>\nstream\n\x00\nendstream"
        ),
    }
    next_id = 5
    kids = []
    for page in pages:
        page_id, content_id = next_id, next_id + 1
        next_id += 2
        kids.append(f"{page_id} 0 R")
        stream = _page_stream(page)
        objects[page_id] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >> /XObject << /Im0 4 0 R >> >> "
            b"/Contents %d 0 R >>" % content_id
        )
        objects[content_id] = b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream)
    objects[2] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>".encode()

    trailer_extra = b""
    if encrypted:
        # The stored check value matches no password, so the file can't be opened.
        objects[next_id] = b"<< /Filter /Standard /V 1 /R 2 /O <%s> /U <%s> /P -4 >>" % (
            b"00" * 32,
            b"11" * 32,
        )
        trailer_extra = b"/Encrypt %d 0 R /ID [<%s> <%s>]" % (next_id, b"AB" * 16, b"AB" * 16)
        next_id += 1

    output = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for object_id in sorted(objects):
        offsets[object_id] = len(output)
        output += b"%d 0 obj\n%s\nendobj\n" % (object_id, objects[object_id])
    xref_position = len(output)
    output += b"xref\n0 %d\n0000000000 65535 f \n" % next_id
    for object_id in range(1, next_id):
        output += b"%010d 00000 n \n" % offsets[object_id]
    output += b"trailer\n<< /Size %d /Root 1 0 R %s >>\nstartxref\n%d\n%%%%EOF\n" % (
        next_id,
        trailer_extra,
        xref_position,
    )
    return bytes(output)


def docx_bytes(document) -> bytes:
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def new_docx():
    return docx.Document()


def rewrite_document_xml(content: bytes, change: Callable[[bytes], bytes]) -> bytes:
    """Return a copy of a DOCX file with its main XML part changed, as a crafted file would be."""
    output = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(content)) as source,
        zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for entry in source.infolist():
            data = source.read(entry.filename)
            if entry.filename == "word/document.xml":
                data = change(data)
            target.writestr(entry, data)
    return output.getvalue()
