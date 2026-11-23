import pytest

from irisk_context_rag.chunking.chunker import chunk_document
from irisk_context_rag.models import Block, ParsedDocument
from irisk_context_rag.parsing import pdf_parser
from irisk_context_rag.parsing.base import ParseError
from irisk_context_rag.parsing.pdf_parser import PdfParser
from tests.conftest import make_document
from tests.file_builders import GAP, IMAGE_ONLY, build_pdf

BODY = 10
TITLE = 24
HEADING = 16


def parse(pages, **options) -> tuple[Block, ...]:
    return PdfParser().parse(build_pdf(pages, **options)).blocks


def body_page(*texts: str) -> list:
    """Paragraphs of body text with gaps between them."""
    lines: list = []
    for text in texts:
        lines += [(BODY, text), GAP]
    return lines


class TestText:
    def test_reads_text_with_page_numbers(self) -> None:
        blocks = parse([body_page("First page text."), body_page("Second page text.")])
        assert [(block.text, block.page) for block in blocks] == [
            ("First page text.", 1),
            ("Second page text.", 2),
        ]

    def test_has_no_line_numbers(self) -> None:
        block = parse([body_page("Some text.")])[0]
        assert (block.start_line, block.end_line) == (None, None)

    def test_a_blank_page_still_counts_towards_page_numbers(self) -> None:
        blocks = parse([body_page("First."), [], body_page("Third.")])
        assert [block.page for block in blocks] == [1, 3]

    def test_close_lines_form_one_paragraph(self) -> None:
        blocks = parse([[(BODY, "First line of it."), (BODY, "Second line of it.")]])
        assert [block.text for block in blocks] == ["First line of it.\nSecond line of it."]

    def test_a_gap_starts_a_new_paragraph(self) -> None:
        blocks = parse([[(BODY, "One."), GAP, (BODY, "Two.")]])
        assert [block.text for block in blocks] == ["One.", "Two."]

    def test_special_characters_survive(self) -> None:
        assert parse([body_page("Costs (see note) are 5% back\\slash.")])[0].text == (
            "Costs (see note) are 5% back\\slash."
        )


class TestHeadings:
    PAGE = [
        (TITLE, "Payments Guide"),
        GAP,
        (HEADING, "Retries"),
        GAP,
        (BODY, "The job retries failed payments."),
        (BODY, "It stops after three attempts."),
        GAP,
        (BODY, "A second paragraph about retries."),
        GAP,
        (HEADING, "Limits"),
        GAP,
        (BODY, "Limits apply per day and are shared between all the jobs."),
    ]

    def test_font_sizes_give_nested_paths(self) -> None:
        assert [(block.text, block.section_path) for block in parse([self.PAGE])] == [
            (
                "The job retries failed payments.\nIt stops after three attempts.",
                ("Payments Guide", "Retries"),
            ),
            ("A second paragraph about retries.", ("Payments Guide", "Retries")),
            (
                "Limits apply per day and are shared between all the jobs.",
                ("Payments Guide", "Limits"),
            ),
        ]

    def test_a_section_continues_onto_the_next_page(self) -> None:
        blocks = parse(
            [
                [(HEADING, "Retries"), GAP, *body_page("Text on the first page.")],
                body_page("More on the second page."),
            ]
        )
        assert [(block.section_path, block.page) for block in blocks] == [
            (("Retries",), 1),
            (("Retries",), 2),
        ]

    def test_a_wrapped_heading_is_one_title(self) -> None:
        blocks = parse(
            [
                [
                    (HEADING, "A long heading that"),
                    (HEADING, "wraps onto two lines"),
                    GAP,
                    *body_page("Body text that is longer than the heading above it, by far."),
                ]
            ]
        )
        assert blocks[0].section_path == ("A long heading that wraps onto two lines",)

    def test_a_heading_set_tight_against_its_body_stays_separate(self) -> None:
        """No gap between them, so only the change in font size can tell them apart."""
        body = "Body text that is clearly the longest thing on this page."
        blocks = parse([[(HEADING, "Retries"), (BODY, body)]])
        assert [(block.text, block.section_path) for block in blocks] == [(body, ("Retries",))]

    def test_no_size_difference_means_no_headings(self) -> None:
        blocks = parse([body_page("One paragraph.", "Another paragraph.")])
        assert {block.section_path for block in blocks} == {()}

    def test_slightly_larger_text_is_not_a_heading(self) -> None:
        blocks = parse(
            [
                [
                    (11, "Slightly larger."),
                    GAP,
                    *body_page("Body text that is clearly the longest thing on this page."),
                ]
            ]
        )
        assert [block.section_path for block in blocks] == [(), ()]

    def test_text_past_the_threshold_is_a_heading(self) -> None:
        blocks = parse(
            [
                [
                    (12, "Clearly larger"),
                    GAP,
                    *body_page("Body text that is clearly the longest thing on this page."),
                ]
            ]
        )
        assert blocks[0].section_path == ("Clearly larger",)

    def test_a_large_number_is_not_a_heading(self) -> None:
        blocks = parse(
            [
                [
                    (TITLE, "2026"),
                    GAP,
                    *body_page("Body text that is clearly the longest thing on this page."),
                ]
            ]
        )
        assert blocks[0].text == "2026"
        assert blocks[0].section_path == ()

    def test_a_very_long_large_line_is_not_a_heading(self) -> None:
        long_text = "word " * 50
        blocks = parse(
            [[(HEADING, long_text), GAP, *body_page("x" * 400)]],
        )
        assert blocks[0].section_path == ()

    def test_a_heading_with_nothing_under_it_is_kept(self) -> None:
        blocks = parse(
            [[*body_page("Body text that is clearly the longest here."), (HEADING, "Next steps")]]
        )
        assert blocks[-1].kind == "heading"
        assert blocks[-1].text == "Next steps"
        assert blocks[-1].page == 1


class TestHeadersAndFooters:
    @staticmethod
    def report_page(number: int, body: str) -> list:
        return [
            (8, "Synthetic Report"),
            GAP,
            (BODY, body),
            GAP,
            (8, f"Page {number} of 4"),
        ]

    def pages(self) -> list:
        return [
            self.report_page(index, f"Unique body text number {index} for this page.")
            for index in range(1, 5)
        ]

    def test_repeated_page_edges_are_dropped(self) -> None:
        blocks = parse(self.pages())
        assert [block.text for block in blocks] == [
            f"Unique body text number {index} for this page." for index in range(1, 5)
        ]

    def test_too_few_pages_to_tell_keeps_everything(self) -> None:
        text = " ".join(block.text for block in parse(self.pages()[:2]))
        assert "Synthetic Report" in text

    def test_text_repeated_only_mid_page_is_kept(self) -> None:
        pages = [
            body_page(f"Start {index} of the page.", "Repeated middle text.", f"End {index} here.")
            for index in range(4)
        ]
        text = [block.text for block in parse(pages)]
        assert text.count("Repeated middle text.") == 4

    def test_a_running_header_repeated_mid_page_is_kept_there(self) -> None:
        """Only the copy at the page edge is the header. The same words mid-page are content."""
        pages = [
            body_page("Running Header", f"Body number {index}.", f"Closing line {index}.")
            for index in range(4)
        ]
        pages[1] = body_page("Running Header", "Running Header", "Closing line for this page.")
        text = [block.text for block in parse(pages)]
        assert text.count("Running Header") == 1

    def test_differing_page_edges_are_kept(self) -> None:
        pages = [body_page(f"Different opening {chr(97 + index)}.") for index in range(4)]
        assert len(parse(pages)) == 4


class TestUnreadableFiles:
    @pytest.mark.parametrize(
        "pages",
        [[IMAGE_ONLY], [IMAGE_ONLY, IMAGE_ONLY], [[]], []],
        ids=["one scanned page", "two scanned pages", "blank page", "no pages"],
    )
    def test_no_text_is_reported_as_possibly_scanned(self, pages: list) -> None:
        with pytest.raises(ParseError, match="no extractable text"):
            parse(pages)

    def test_encrypted_file(self) -> None:
        with pytest.raises(ParseError, match="encrypted or password protected"):
            parse([body_page("Hidden text.")], encrypted=True)

    @pytest.mark.parametrize(
        "content",
        [
            b"",
            b"this is not a pdf at all",
            b"%PDF-1.4\n",
            build_pdf([body_page("Some text.")])[:120],
        ],
        ids=["empty", "not a pdf", "header only", "truncated"],
    )
    def test_corrupt_files(self, content: bytes) -> None:
        with pytest.raises(ParseError, match="not a readable PDF|no extractable text"):
            PdfParser().parse(content)

    def test_library_error_messages_are_not_passed_on(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fail(*_args: object, **_kwargs: object) -> None:
            raise ValueError("private document words")

        monkeypatch.setattr(pdf_parser.pdfplumber, "open", fail)
        with pytest.raises(ParseError) as caught:
            PdfParser().parse(b"anything")
        assert "private" not in str(caught.value)


class TestWarnings:
    def test_a_clean_file_has_none(self) -> None:
        assert PdfParser().parse(build_pdf([body_page("Text.")])).warnings == ()

    def test_a_blank_page_is_not_worth_one(self) -> None:
        assert PdfParser().parse(build_pdf([body_page("Text."), []])).warnings == ()

    def test_image_only_pages_among_text_pages_are_reported(self) -> None:
        output = PdfParser().parse(build_pdf([body_page("Text."), IMAGE_ONLY, IMAGE_ONLY]))
        assert [block.text for block in output.blocks] == ["Text."]
        assert output.warnings == ("2 page(s) are images with no text, and were left out",)

    def test_undecodable_characters_are_removed_and_reported(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        real_clean = pdf_parser._clean_text
        monkeypatch.setattr(
            pdf_parser, "_clean_text", lambda text: real_clean(f"{text} (cid:12)")
        )
        output = PdfParser().parse(build_pdf([body_page("Text.")]))
        assert [block.text for block in output.blocks] == ["Text."]
        assert output.warnings == ("1 page(s) have characters that couldn't be decoded",)


class TestCleaning:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("plain text", ("plain text", False)),
            ("Hello (cid:12) world", ("Hello world", True)),
            ("(cid:1)(cid:2)", ("", True)),
            ("with\0null", ("withnull", False)),
            ("  spaced   out ", ("spaced out", False)),
        ],
    )
    def test_clean_text(self, raw: str, expected: tuple[str, bool]) -> None:
        assert pdf_parser._clean_text(raw) == expected


class TestWithTheChunker:
    def chunks(self, pages):
        output = PdfParser().parse(build_pdf(pages))
        return chunk_document(ParsedDocument(make_document("x").item, output.blocks))

    def test_a_chunk_across_pages_reports_both(self) -> None:
        chunks = self.chunks(
            [
                [(HEADING, "Retries"), GAP, *body_page("Text on the first page of this.")],
                body_page("More text on the second page of it."),
            ]
        )
        assert len(chunks) == 1
        assert (chunks[0].page, chunks[0].end_page) == (1, 2)
        assert (chunks[0].start_line, chunks[0].end_line) == (None, None)
        assert chunks[0].section_path == ("Retries",)

    def test_identifiers_are_found(self) -> None:
        chunk = self.chunks([body_page("See com.irisk.payment.RetryJob and IRISK-1234.")])[0]
        assert {"com.irisk.payment.retryjob", "irisk-1234"} <= set(chunk.identifiers)
