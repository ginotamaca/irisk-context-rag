import unicodedata

import pytest

from irisk_context_rag.models import Block
from irisk_context_rag.parsing.base import ParseError, decode_text
from irisk_context_rag.parsing.markdown_parser import MarkdownParser
from irisk_context_rag.parsing.text_parser import TextParser


def as_bytes(text: str | bytes) -> bytes:
    return text.encode("utf-8") if isinstance(text, str) else text


def parse_markdown(text: str | bytes) -> tuple[Block, ...]:
    return MarkdownParser().parse(as_bytes(text)).blocks


def parse_text(text: str | bytes) -> tuple[Block, ...]:
    return TextParser().parse(as_bytes(text)).blocks


class TestDecoding:
    def test_line_endings_become_lf(self) -> None:
        assert decode_text(b"one\r\ntwo\rthree\n") == "one\ntwo\nthree\n"

    def test_byte_order_mark_is_removed(self) -> None:
        assert decode_text(b"\xef\xbb\xbfhello") == "hello"

    def test_unicode_becomes_nfc(self) -> None:
        decomposed = unicodedata.normalize("NFD", "café").encode("utf-8")
        assert decode_text(decomposed) == unicodedata.normalize("NFC", "café")

    @pytest.mark.parametrize("content", [b"caf\xe9 private words", "é".encode("utf-16")])
    def test_non_utf8_is_reported_without_echoing_content(self, content: bytes) -> None:
        with pytest.raises(ParseError) as caught:
            decode_text(content)
        assert str(caught.value) == "not valid UTF-8 text"

    def test_binary_data_is_reported(self) -> None:
        with pytest.raises(ParseError, match="binary data"):
            decode_text(b"text\0more")


class TestMarkdownHeadings:
    def test_nested_and_sibling_paths(self) -> None:
        blocks = parse_markdown(
            "# Guide\n\nIntro.\n\n## Setup\n\nOne.\n\n### Details\n\nTwo.\n\n"
            "## Usage\n\nThree.\n\n# Appendix\n\nFour.\n"
        )
        assert [(block.text, block.section_path) for block in blocks] == [
            ("Intro.", ("Guide",)),
            ("One.", ("Guide", "Setup")),
            ("Two.", ("Guide", "Setup", "Details")),
            ("Three.", ("Guide", "Usage")),
            ("Four.", ("Appendix",)),
        ]

    def test_text_before_any_heading_has_no_path(self) -> None:
        assert parse_markdown("Opening text.\n\n# Later\n\nMore.\n")[0].section_path == ()

    def test_skipped_levels(self) -> None:
        blocks = parse_markdown("# One\n\n### Three\n\nBody.\n\n## Two\n\nMore.\n")
        assert blocks[0].section_path == ("One", "Three")
        assert blocks[1].section_path == ("One", "Two")

    def test_setext_headings(self) -> None:
        blocks = parse_markdown("Title\n=====\n\nBody.\n\nPart\n----\n\nMore.\n")
        assert blocks[0].section_path == ("Title",)
        assert blocks[1].section_path == ("Title", "Part")

    def test_heading_formatting_is_removed(self) -> None:
        blocks = parse_markdown("# The **`RetryJob`** [class](http://x.example)\n\nBody.\n")
        assert blocks[0].section_path == ("The RetryJob class",)

    def test_hash_inside_a_code_fence_is_not_a_heading(self) -> None:
        blocks = parse_markdown("# Real\n\n```sh\n# just a comment\n```\n\nAfter.\n")
        assert [block.section_path for block in blocks] == [("Real",), ("Real",)]

    def test_heading_inside_a_quote_is_not_a_section(self) -> None:
        blocks = parse_markdown("# Real\n\n> # Quoted\n> text\n\nAfter.\n")
        assert [block.section_path for block in blocks] == [("Real",), ("Real",)]
        assert blocks[0].kind == "quote"

    def test_section_with_no_body_is_kept(self) -> None:
        blocks = parse_markdown("# Guide\n\n## Empty\n\n## Full\n\nBody.\n")
        assert [(block.kind, block.text, block.section_path) for block in blocks] == [
            ("heading", "Empty", ("Guide", "Empty")),
            ("paragraph", "Body.", ("Guide", "Full")),
        ]

    def test_parent_with_only_subsections_adds_no_block(self) -> None:
        blocks = parse_markdown("# Parent\n\n## Child\n\nBody.\n")
        assert [block.text for block in blocks] == ["Body."]

    def test_heading_at_the_end_of_the_file_is_kept(self) -> None:
        blocks = parse_markdown("# Guide\n\nBody.\n\n## TODO\n")
        assert blocks[-1] == Block("heading", "TODO", ("Guide", "TODO"), 5, 5)

    def test_heading_with_no_words_is_ignored(self) -> None:
        blocks = parse_markdown("# Real\n\n##\n\nBody.\n")
        assert blocks[0].section_path == ("Real",)


class TestMarkdownBlocks:
    def test_kinds(self) -> None:
        blocks = parse_markdown(
            "Paragraph.\n\n- one\n- two\n\n1. first\n\n> quoted\n\n```java\nint x;\n```\n\n"
            "    indented code\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n<div>html</div>\n"
        )
        assert [block.kind for block in blocks] == [
            "paragraph",
            "list",
            "list",
            "quote",
            "code",
            "code",
            "table",
            "html",
        ]

    def test_code_fence_keeps_its_markers(self) -> None:
        blocks = parse_markdown("```java\nint x = 1;\n\nint y = 2;\n```\n")
        assert blocks[0].text == "```java\nint x = 1;\n\nint y = 2;\n```"

    def test_table_keeps_its_source(self) -> None:
        blocks = parse_markdown("| a | b |\n|---|---|\n| 1 | 2 |\n")
        assert blocks[0].text == "| a | b |\n|---|---|\n| 1 | 2 |"

    def test_unterminated_fence_runs_to_the_end(self) -> None:
        blocks = parse_markdown("```java\nint x;\n# not a heading\n")
        assert [block.kind for block in blocks] == ["code"]
        assert "# not a heading" in blocks[0].text

    def test_horizontal_rule_adds_no_block(self) -> None:
        blocks = parse_markdown("Before.\n\n---\n\nAfter.\n")
        assert [block.text for block in blocks] == ["Before.", "After."]

    @pytest.mark.parametrize("text", ["", "\n\n   \n", "---\n", "***\n\n___\n"])
    def test_documents_with_no_text_have_no_blocks(self, text: str) -> None:
        assert parse_markdown(text) == ()


class TestMarkdownLineNumbers:
    SOURCE = (
        "---\ntitle: Synthetic\n---\n\n"
        "# Guide\n\nFirst paragraph\nspans two lines.\n\n"
        "## Code\n\n```java\nint x;\nint y;\n```\n\n"
        "- item one\n- item two\n\n  continued\n\n"
        "Setext\n------\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
        "### Empty\n\n> quoted\n> text\n\n\n"
    )

    def test_every_block_matches_its_source_lines(self) -> None:
        lines = self.SOURCE.split("\n")
        blocks = parse_markdown(self.SOURCE)
        assert len(blocks) >= 6
        for block in blocks:
            assert block.start_line is not None
            assert "\n".join(lines[block.start_line - 1 : block.end_line]) == block.text or (
                block.kind == "heading" and block.text in lines[block.start_line - 1]
            )

    def test_specific_ranges(self) -> None:
        blocks = parse_markdown("# Guide\n\nOne\ntwo\n\n```\nx\n```\n")
        assert [(block.start_line, block.end_line) for block in blocks] == [(3, 4), (6, 8)]

    def test_crlf_gives_the_same_blocks(self) -> None:
        lf = parse_markdown(self.SOURCE)
        assert parse_markdown(self.SOURCE.replace("\n", "\r\n")) == lf
        assert parse_markdown(self.SOURCE.replace("\n", "\r")) == lf


class TestMarkdownFrontMatter:
    def test_is_kept_as_metadata_and_not_read_as_a_heading(self) -> None:
        blocks = parse_markdown("---\ntitle: Guide\nowner: team\n---\n\n# Real\n\nBody.\n")
        assert blocks[0] == Block("metadata", "title: Guide\nowner: team", (), 2, 3)
        assert blocks[1].section_path == ("Real",)
        assert (blocks[1].start_line, blocks[1].end_line) == (8, 8)

    def test_empty_front_matter_adds_no_block(self) -> None:
        assert [block.kind for block in parse_markdown("---\n---\n\nBody.\n")] == ["paragraph"]

    def test_rule_with_no_closing_marker_is_not_front_matter(self) -> None:
        assert [block.kind for block in parse_markdown("---\n\nBody.\n")] == ["paragraph"]

    def test_rule_later_in_the_file_is_not_front_matter(self) -> None:
        blocks = parse_markdown("Intro.\n\n---\n\nBody.\n\n---\n")
        assert [block.kind for block in blocks] == ["paragraph", "paragraph"]


class TestPlainText:
    def test_paragraphs_and_line_numbers(self) -> None:
        blocks = parse_text("First line\nsecond line\n\n\nNext paragraph\n   \nLast one")
        assert blocks == (
            Block("paragraph", "First line\nsecond line", (), 1, 2),
            Block("paragraph", "Next paragraph", (), 5, 5),
            Block("paragraph", "Last one", (), 7, 7),
        )

    def test_crlf_gives_the_same_blocks(self) -> None:
        text = "One\ntwo\n\nThree\n"
        assert parse_text(text.replace("\n", "\r\n")) == parse_text(text)

    def test_markdown_syntax_means_nothing(self) -> None:
        blocks = parse_text("# Not a heading\n\n- not a list\n")
        assert [block.kind for block in blocks] == ["paragraph", "paragraph"]
        assert blocks[0].section_path == ()

    def test_form_feed_is_not_a_line_break(self) -> None:
        assert parse_text("page one\fpage two\n")[0].end_line == 1

    @pytest.mark.parametrize("text", ["", "\n", "   \n\t\n"])
    def test_blank_files_have_no_blocks(self, text: str) -> None:
        assert parse_text(text) == ()

    def test_non_utf8_is_reported(self) -> None:
        with pytest.raises(ParseError, match="not valid UTF-8"):
            parse_text(b"caf\xe9")
