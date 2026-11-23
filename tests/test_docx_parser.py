import base64
import io
import zipfile
from pathlib import Path

import pytest
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls

from irisk_context_rag.chunking.chunker import ChunkingSettings, chunk_document
from irisk_context_rag.models import Block, ParsedDocument
from irisk_context_rag.parsing import docx_parser
from irisk_context_rag.parsing.base import ParseError
from irisk_context_rag.parsing.docx_parser import DocxParser
from tests.conftest import make_document
from tests.file_builders import docx_bytes, new_docx, rewrite_document_xml

ONE_PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


def parse(document) -> tuple[Block, ...]:
    return DocxParser().parse(docx_bytes(document)).blocks


class TestHeadings:
    def test_nested_and_sibling_paths(self) -> None:
        document = new_docx()
        document.add_heading("Guide", 1)
        document.add_paragraph("Intro.")
        document.add_heading("Setup", 2)
        document.add_paragraph("One.")
        document.add_heading("Details", 3)
        document.add_paragraph("Two.")
        document.add_heading("Usage", 2)
        document.add_paragraph("Three.")
        document.add_heading("Appendix", 1)
        document.add_paragraph("Four.")
        assert [(block.text, block.section_path) for block in parse(document)] == [
            ("Intro.", ("Guide",)),
            ("One.", ("Guide", "Setup")),
            ("Two.", ("Guide", "Setup", "Details")),
            ("Three.", ("Guide", "Usage")),
            ("Four.", ("Appendix",)),
        ]

    def test_title_style_sits_above_heading_one(self) -> None:
        document = new_docx()
        document.add_heading("Whole Document", 0)
        document.add_heading("Chapter", 1)
        document.add_paragraph("Body.")
        assert parse(document)[0].section_path == ("Whole Document", "Chapter")

    def test_custom_style_based_on_a_heading_counts(self) -> None:
        document = new_docx()
        custom = document.styles.add_style("Company Heading", 1)
        custom.base_style = document.styles["Heading 2"]
        document.add_heading("Top", 1)
        document.add_paragraph("Custom section", style="Company Heading")
        document.add_paragraph("Body.")
        assert parse(document)[-1].section_path == ("Top", "Custom section")

    def test_custom_style_based_on_normal_does_not(self) -> None:
        document = new_docx()
        document.styles.add_style("Callout", 1)
        document.add_paragraph("Callout text", style="Callout")
        block = parse(document)[0]
        assert (block.kind, block.section_path) == ("paragraph", ())

    def test_bold_normal_text_is_not_a_heading(self) -> None:
        document = new_docx()
        document.add_paragraph().add_run("Looks like a heading").bold = True
        assert parse(document)[0].kind == "paragraph"

    def test_text_before_any_heading_has_no_path(self) -> None:
        document = new_docx()
        document.add_paragraph("Opening text.")
        document.add_heading("Later", 1)
        document.add_paragraph("More.")
        assert parse(document)[0].section_path == ()

    def test_section_with_no_body_is_kept(self) -> None:
        document = new_docx()
        document.add_heading("Guide", 1)
        document.add_heading("Empty", 2)
        document.add_heading("Full", 2)
        document.add_paragraph("Body.")
        assert [(block.kind, block.text) for block in parse(document)] == [
            ("heading", "Empty"),
            ("paragraph", "Body."),
        ]

    def test_blank_heading_is_ignored(self) -> None:
        document = new_docx()
        document.add_heading("Real", 1)
        document.add_heading("", 2)
        document.add_paragraph("Body.")
        assert parse(document)[0].section_path == ("Real",)


class TestParagraphs:
    def test_blank_paragraphs_are_skipped(self) -> None:
        document = new_docx()
        document.add_paragraph("One.")
        document.add_paragraph("")
        document.add_paragraph("   ")
        document.add_paragraph("Two.")
        assert [block.text for block in parse(document)] == ["One.", "Two."]

    def test_has_no_page_or_line_numbers(self) -> None:
        document = new_docx()
        document.add_paragraph("Text.")
        block = parse(document)[0]
        assert (block.page, block.start_line, block.end_line) == (None, None, None)

    def test_runs_join_into_one_paragraph(self) -> None:
        document = new_docx()
        paragraph = document.add_paragraph("Part one ")
        paragraph.add_run("part two").bold = True
        assert parse(document)[0].text == "Part one part two"

    def test_line_break_is_kept(self) -> None:
        document = new_docx()
        document.add_paragraph("First line\nSecond line")
        assert parse(document)[0].text == "First line\nSecond line"


class TestLists:
    def test_consecutive_items_form_one_block(self) -> None:
        document = new_docx()
        document.add_paragraph("Before.")
        document.add_paragraph("First item", style="List Bullet")
        document.add_paragraph("Second item", style="List Number")
        document.add_paragraph("After.")
        assert [(block.kind, block.text) for block in parse(document)] == [
            ("paragraph", "Before."),
            ("list", "- First item\n- Second item"),
            ("paragraph", "After."),
        ]

    def test_list_at_the_end_is_kept(self) -> None:
        document = new_docx()
        document.add_paragraph("Only item", style="List Bullet")
        assert parse(document)[0].text == "- Only item"

    def test_numbering_without_a_list_style_counts(self) -> None:
        document = new_docx()
        paragraph = document.add_paragraph("Numbered")
        paragraph._p.get_or_add_pPr()._add_numPr()
        assert parse(document)[0].kind == "list"

    def test_a_heading_ends_a_list(self) -> None:
        document = new_docx()
        document.add_heading("One", 1)
        document.add_paragraph("Item", style="List Bullet")
        document.add_heading("Two", 1)
        document.add_paragraph("Body.")
        assert [(block.text, block.section_path) for block in parse(document)] == [
            ("- Item", ("One",)),
            ("Body.", ("Two",)),
        ]


class TestTables:
    @staticmethod
    def table(document, rows: list[list[str]]):
        table = document.add_table(rows=len(rows), cols=len(rows[0]))
        for row, values in zip(table.rows, rows, strict=True):
            for cell, value in zip(row.cells, values, strict=True):
                cell.text = value
        return table

    def test_written_in_markdown_form(self) -> None:
        document = new_docx()
        self.table(document, [["Name", "Value"], ["limit", "3"], ["delay", "60"]])
        block = parse(document)[0]
        assert block.kind == "table"
        assert block.text == "| Name | Value |\n|---|---|\n| limit | 3 |\n| delay | 60 |"

    def test_keeps_its_place_between_paragraphs(self) -> None:
        document = new_docx()
        document.add_paragraph("Before.")
        self.table(document, [["A"], ["1"]])
        document.add_paragraph("After.")
        assert [block.kind for block in parse(document)] == ["paragraph", "table", "paragraph"]

    def test_sits_under_its_heading(self) -> None:
        document = new_docx()
        document.add_heading("Limits", 1)
        self.table(document, [["A"], ["1"]])
        assert parse(document)[0].section_path == ("Limits",)

    def test_pipes_in_cells_are_escaped(self) -> None:
        document = new_docx()
        self.table(document, [["a|b"], ["c"]])
        assert "a\\|b" in parse(document)[0].text

    def test_multi_line_cell_stays_on_one_row(self) -> None:
        document = new_docx()
        self.table(document, [["first\nsecond"], ["x"]])
        assert parse(document)[0].text.split("\n")[0] == "| first second |"

    def test_merged_cells_appear_once(self) -> None:
        document = new_docx()
        table = self.table(document, [["A", "B"], ["1", "2"]])
        merged = table.cell(0, 0).merge(table.cell(0, 1))
        merged.text = "Merged"
        assert parse(document)[0].text.split("\n")[0] == "| Merged |  |"

    def test_nested_table_text_is_kept(self) -> None:
        document = new_docx()
        table = self.table(document, [["Outer"], ["cell"]])
        nested = table.cell(1, 0).add_table(rows=1, cols=1)
        nested.cell(0, 0).text = "Inner value"
        assert "Inner value" in parse(document)[0].text

    def test_empty_rows_are_dropped(self) -> None:
        document = new_docx()
        self.table(document, [["A"], [""], ["B"]])
        assert parse(document)[0].text == "| A |\n|---|\n| B |"

    def test_empty_table_adds_nothing(self) -> None:
        document = new_docx()
        document.add_paragraph("Text.")
        self.table(document, [[""], [""]])
        assert [block.kind for block in parse(document)] == ["paragraph"]

    def test_a_large_table_splits_with_its_header_repeated(self) -> None:
        document = new_docx()
        rows = [["Name", "Value"], *[[f"row{i}", f"value{i}"] for i in range(300)]]
        self.table(document, rows)
        output = DocxParser().parse(docx_bytes(document))
        chunks = chunk_document(
            ParsedDocument(make_document("x").item, output.blocks),
            ChunkingSettings(target_tokens=60, max_tokens=80, overlap_tokens=8, small_tokens=5),
        )
        assert len(chunks) > 1
        for chunk in chunks:
            assert chunk.text.startswith("| Name | Value |\n|---|---|\n")


class TestLeftOut:
    def text_of(self, document) -> str:
        return "\n".join(block.text for block in parse(document))

    def test_headers_and_footers(self) -> None:
        document = new_docx()
        document.sections[0].header.paragraphs[0].text = "Header words"
        document.sections[0].footer.paragraphs[0].text = "Footer words"
        document.add_paragraph("Body.")
        assert self.text_of(document) == "Body."

    def test_comments(self) -> None:
        document = new_docx()
        run = document.add_paragraph("Body.").runs[0]
        document.add_comment(run, text="Comment words", author="Tester", initials="T")
        assert self.text_of(document) == "Body."

    def test_images(self) -> None:
        document = new_docx()
        document.add_paragraph("Body.")
        document.add_picture(io.BytesIO(ONE_PIXEL_PNG))
        assert self.text_of(document) == "Body."

    def test_a_clean_file_has_no_warnings(self) -> None:
        document = new_docx()
        document.add_paragraph("Body.")
        assert DocxParser().parse(docx_bytes(document)).warnings == ()

    def add_raw(self, paragraph, xml: str) -> None:
        paragraph._p.append(parse_xml(xml))

    def test_tracked_changes_are_left_out_with_a_warning(self) -> None:
        document = new_docx()
        paragraph = document.add_paragraph("Body.")
        self.add_raw(
            paragraph,
            f'<w:ins {nsdecls("w")} w:id="1" w:author="T"><w:r><w:t>Inserted</w:t></w:r></w:ins>',
        )
        self.add_raw(
            paragraph,
            f'<w:del {nsdecls("w")} w:id="2" w:author="T">'
            "<w:r><w:delText>Deleted</w:delText></w:r></w:del>",
        )
        output = DocxParser().parse(docx_bytes(document))
        assert output.blocks[0].text == "Body."
        assert output.warnings == ("tracked changes were left out",)

    def test_content_controls_are_left_out_with_a_warning(self) -> None:
        document = new_docx()
        document.add_paragraph("Body.")
        control = parse_xml(
            f'<w:sdt {nsdecls("w")}><w:sdtContent><w:p><w:r><w:t>Control words</w:t></w:r></w:p>'
            "</w:sdtContent></w:sdt>"
        )
        document.element.body.insert(0, control)
        output = DocxParser().parse(docx_bytes(document))
        assert [block.text for block in output.blocks] == ["Body."]
        assert output.warnings == ("content controls were left out",)

    def test_text_boxes_are_left_out_with_a_warning(self) -> None:
        document = new_docx()
        paragraph = document.add_paragraph("Body.")
        self.add_raw(
            paragraph,
            f'<w:r {nsdecls("w")}><w:txbxContent><w:p><w:r><w:t>Box words</w:t></w:r></w:p>'
            "</w:txbxContent></w:r>",
        )
        output = DocxParser().parse(docx_bytes(document))
        assert output.blocks[0].text == "Body."
        assert output.warnings == ("text boxes were left out",)


class TestUnreadableFiles:
    @pytest.mark.parametrize(
        "content",
        [b"", b"this is not a docx file", b"PK\x03\x04broken"],
        ids=["empty", "not a zip", "broken zip"],
    )
    def test_corrupt_files(self, content: bytes) -> None:
        with pytest.raises(ParseError, match="not a valid DOCX file"):
            DocxParser().parse(content)

    def test_zip_that_is_not_a_word_document(self) -> None:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("notes.txt", "just a zip")
        with pytest.raises(ParseError, match="not a valid DOCX file"):
            DocxParser().parse(buffer.getvalue())

    def test_broken_xml(self) -> None:
        document = new_docx()
        document.add_paragraph("Body.")
        content = rewrite_document_xml(docx_bytes(document), lambda _xml: b"<w:document><broken")
        with pytest.raises(ParseError, match="not a valid DOCX file"):
            DocxParser().parse(content)

    def test_document_with_no_text(self) -> None:
        with pytest.raises(ParseError, match="no text found"):
            parse(new_docx())

    def test_library_error_messages_are_not_passed_on(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fail(*_args: object, **_kwargs: object) -> None:
            raise ValueError("private document words")

        document = new_docx()
        document.add_paragraph("Body.")
        content = docx_bytes(document)
        monkeypatch.setattr(docx_parser.docx, "Document", fail)
        with pytest.raises(ParseError) as caught:
            DocxParser().parse(content)
        assert "private" not in str(caught.value)


class TestMaliciousFiles:
    @staticmethod
    def plain_document() -> bytes:
        document = new_docx()
        document.add_paragraph("Body.")
        return docx_bytes(document)

    def test_archive_expanding_past_the_limit_is_refused_before_opening(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        content = self.plain_document()
        opened = []
        monkeypatch.setattr(docx_parser.docx, "Document", lambda *_args: opened.append(1))
        monkeypatch.setattr(docx_parser, "MAX_EXPANDED_BYTES", 1000)
        with pytest.raises(ParseError, match="expand beyond the safety limit"):
            DocxParser().parse(content)
        assert opened == []

    def test_real_compression_bomb_is_refused_quickly(self) -> None:
        """A few hundred kilobytes that would expand to over half a gigabyte."""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            chunk = b"\0" * (1024 * 1024)
            with archive.open("word/document.xml", "w", force_zip64=True) as entry:
                for _ in range(docx_parser.MAX_EXPANDED_BYTES // len(chunk) + 1):
                    entry.write(chunk)
        assert len(buffer.getvalue()) < 2 * 1024 * 1024
        with pytest.raises(ParseError, match="expand beyond the safety limit"):
            DocxParser().parse(buffer.getvalue())

    def test_archive_with_too_many_entries_is_refused(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(docx_parser, "MAX_ARCHIVE_ENTRIES", 2)
        with pytest.raises(ParseError, match="expand beyond the safety limit"):
            DocxParser().parse(self.plain_document())

    def test_a_normal_document_is_within_the_limits(self) -> None:
        assert DocxParser().parse(self.plain_document()).blocks

    def test_external_entities_are_not_read(self, tmp_path: Path) -> None:
        """A crafted file must not be able to pull a local file's contents into the index."""
        secret = tmp_path / "secret.txt"
        secret.write_text("TOP-SECRET-VALUE", encoding="utf-8")

        def add_entity(xml: bytes) -> bytes:
            uri = secret.as_uri().encode()
            doctype = b'<!DOCTYPE w:document [<!ENTITY xxe SYSTEM "' + uri + b'">]>'
            start = xml.index(b"<w:document")
            return (xml[:start] + doctype + xml[start:]).replace(b"Body.", b"Body &xxe;")

        content = rewrite_document_xml(self.plain_document(), add_entity)
        try:
            output = DocxParser().parse(content)
        except ParseError:
            return  # Refusing the file is also safe.
        assert "TOP-SECRET-VALUE" not in " ".join(block.text for block in output.blocks)

    def test_entity_expansion_bomb_does_not_expand(self) -> None:
        def add_bomb(xml: bytes) -> bytes:
            entities = b'<!ENTITY a0 "lol">' + b"".join(
                b'<!ENTITY a%d "&a%d;&a%d;&a%d;&a%d;&a%d;&a%d;&a%d;&a%d;&a%d;&a%d;">'
                % (level, *([level - 1] * 10))
                for level in range(1, 10)
            )
            doctype = b"<!DOCTYPE w:document [" + entities + b"]>"
            start = xml.index(b"<w:document")
            return (xml[:start] + doctype + xml[start:]).replace(b"Body.", b"Body &a9;")

        content = rewrite_document_xml(self.plain_document(), add_bomb)
        try:
            output = DocxParser().parse(content)
        except ParseError:
            return  # Refusing the file is also safe.
        assert sum(len(block.text) for block in output.blocks) < 1000
