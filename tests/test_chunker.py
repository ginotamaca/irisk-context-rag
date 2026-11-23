from itertools import pairwise

import pytest

from irisk_context_rag.chunking.chunker import (
    DEFAULT_SETTINGS,
    ChunkingSettings,
    chunk_document,
    estimate_tokens,
)
from irisk_context_rag.models import Block, Chunk, ParsedDocument
from irisk_context_rag.parsing.markdown_parser import MarkdownParser
from irisk_context_rag.parsing.text_parser import TextParser
from tests.conftest import make_document

SMALL = ChunkingSettings(
    target_tokens=30, max_tokens=40, overlap_tokens=8, small_tokens=5, max_heading_tokens=6
)


def count_words(text: str) -> int:
    return len(text.split())


def parsed(blocks: tuple[Block, ...]) -> ParsedDocument:
    return ParsedDocument(make_document("x").item, blocks)


def chunks_from_markdown(
    text: str, settings: ChunkingSettings = SMALL, count=count_words
) -> tuple[Chunk, ...]:
    blocks = MarkdownParser().parse(text.encode("utf-8")).blocks
    return chunk_document(parsed(blocks), settings, count)


def chunks_from_text(
    text: str, settings: ChunkingSettings = SMALL, count=count_words
) -> tuple[Chunk, ...]:
    blocks = TextParser().parse(text.encode("utf-8")).blocks
    return chunk_document(parsed(blocks), settings, count)


def words(amount: int, prefix: str = "word") -> str:
    return " ".join(f"{prefix}{index}" for index in range(amount))


def sentences(amount: int, separator: str = " ") -> str:
    return separator.join(
        f"Sentence number {index} has exactly seven words." for index in range(amount)
    )


def mixed_document() -> str:
    """Every awkward shape at once, with each word unique so none can go missing unnoticed."""
    return "\n\n".join(
        [
            "---\ntitle: Synthetic\n---",
            "# Guide",
            sentences(200),
            "## Code",
            "```java\n" + "\n".join(f"int code{i} = {i};" for i in range(400)) + "\n```",
            "## Table",
            "| a | b |\n|---|---|\n" + "\n".join(f"| row{i} | value{i} |" for i in range(300)),
            "## List",
            "\n".join(f"- item{i} of the list" for i in range(300)),
            "## Unpunctuated",
            words(1500, "plain"),
            "## Giant",
            "giant" + "x" * 20000,
            "## Long lines",
            "\n".join(words(300, f"line{i}x") for i in range(3)),
            "## " + words(200, "heading"),
            "Body under a very long heading.",
            "### Empty",
        ]
    )


class TestSingleChunk:
    def test_short_document(self) -> None:
        chunks = chunks_from_markdown("# Guide\n\nShort body text.\n")
        assert len(chunks) == 1
        chunk = chunks[0]
        assert chunk.ordinal == 0
        assert chunk.text == "Short body text."
        assert chunk.section_path == ("Guide",)
        assert (chunk.start_line, chunk.end_line) == (3, 3)

    def test_empty_document(self) -> None:
        assert chunks_from_markdown("") == ()

    def test_ordinals_count_up(self) -> None:
        chunks = chunks_from_text(sentences(40))
        assert [chunk.ordinal for chunk in chunks] == list(range(len(chunks)))


class TestEmbedText:
    def test_includes_the_heading_path_but_the_text_does_not(self) -> None:
        chunk = chunks_from_markdown("# Guide\n\n## Setup\n\nBody text.\n")[0]
        assert chunk.embed_text == "Guide > Setup\n\nBody text."
        assert chunk.text == "Body text."

    def test_without_headings_it_is_just_the_text(self) -> None:
        chunk = chunks_from_text("Body text.\n")[0]
        assert chunk.embed_text == chunk.text == "Body text."

    def test_token_count_describes_the_embed_text(self) -> None:
        chunk = chunks_from_markdown("# Guide\n\nThree body words.\n")[0]
        assert chunk.token_count == count_words("Guide\n\nThree body words.")

    def test_long_heading_path_keeps_the_innermost_headings(self) -> None:
        chunk = chunks_from_markdown(
            f"# {words(4, 'outer')}\n\n## {words(4, 'middle')}\n\n### Inner\n\nBody.\n"
        )[0]
        assert chunk.embed_text.startswith(f"{words(4, 'middle')} > Inner")
        assert "outer" not in chunk.embed_text
        assert chunk.section_path[0] == words(4, "outer")

    def test_single_enormous_heading_is_cut_and_the_chunk_still_fits(self) -> None:
        chunk = chunks_from_markdown(f"# {words(100, 'heading')}\n\n{words(35)}\n")[0]
        assert count_words(chunk.embed_text) <= SMALL.max_tokens
        assert chunk.text == words(35)


class TestPacking:
    def test_small_paragraphs_share_a_chunk(self) -> None:
        chunks = chunks_from_markdown("# G\n\nOne two.\n\nThree four.\n\nFive six.\n")
        assert len(chunks) == 1
        assert chunks[0].text == "One two.\n\nThree four.\n\nFive six."

    def test_a_new_chunk_starts_past_the_target(self) -> None:
        chunks = chunks_from_markdown(f"# G\n\n{words(20, 'a')}\n\n{words(20, 'b')}\n")
        assert [chunk.text for chunk in chunks] == [words(20, "a"), words(20, "b")]

    def test_a_small_paragraph_stays_with_a_large_one_up_to_the_maximum(self) -> None:
        chunks = chunks_from_markdown(f"# G\n\nLead in.\n\n{words(35)}\n")
        assert len(chunks) == 1

    def test_sections_stay_apart_when_neither_is_small(self) -> None:
        chunks = chunks_from_markdown(f"# A\n\n{words(10)}\n\n# B\n\n{words(10)}\n")
        assert [chunk.section_path for chunk in chunks] == [("A",), ("B",)]


class TestWholeBlocks:
    def test_code_that_fits_stays_whole(self) -> None:
        code = "```java\n" + "\n".join(f"line{i} x" for i in range(15)) + "\n```"
        chunks = chunks_from_markdown(f"# G\n\n{words(10)}\n\n{code}\n")
        assert code in [chunk.text for chunk in chunks] or code in chunks[0].text

    def test_table_that_fits_stays_whole(self) -> None:
        table = "| a | b |\n|---|---|\n| 1 | 2 |"
        chunk = chunks_from_markdown(f"# G\n\n{table}\n")[0]
        assert chunk.text == table

    def test_paragraph_that_fits_is_not_cut_at_sentences(self) -> None:
        text = sentences(4)
        assert [chunk.text for chunk in chunks_from_text(text)] == [text]


class TestSplitCode:
    BODY = [f"line{i} value" for i in range(100)]
    CODE = "```java\n" + "\n".join(BODY) + "\n```"

    def test_every_part_keeps_its_fence(self) -> None:
        chunks = chunks_from_markdown(self.CODE)
        assert len(chunks) > 1
        for chunk in chunks:
            assert chunk.text.startswith("```java\n")
            assert chunk.text.endswith("\n```")

    def test_no_line_is_lost_cut_or_repeated(self) -> None:
        chunks = chunks_from_markdown(self.CODE)
        body = [line for chunk in chunks for line in chunk.text.split("\n")[1:-1]]
        assert body == self.BODY

    def test_line_numbers_run_end_to_end(self) -> None:
        chunks = chunks_from_markdown(self.CODE)
        assert chunks[0].start_line == 1
        assert chunks[-1].end_line == 102
        for first, second in pairwise(chunks):
            assert second.start_line == first.end_line + 1

    def test_each_part_reports_the_lines_it_holds(self) -> None:
        source = self.CODE.split("\n")
        for chunk in chunks_from_markdown(self.CODE):
            last_body_line = chunk.text.split("\n")[-2]
            first_body_line = chunk.text.split("\n")[1]
            assert first_body_line in source[chunk.start_line - 1 : chunk.end_line]
            assert last_body_line in source[chunk.start_line - 1 : chunk.end_line]

    def test_parts_do_not_overlap(self) -> None:
        chunks = chunks_from_markdown(self.CODE)
        assert sum(len(chunk.text.split("\n")) - 2 for chunk in chunks) == len(self.BODY)

    def test_indented_code_has_no_fence_to_repeat(self) -> None:
        code = "\n".join(f"    line{i} value" for i in range(100))
        chunks = chunks_from_markdown(code)
        assert len(chunks) > 1
        assert "```" not in "".join(chunk.text for chunk in chunks)

    def test_a_single_enormous_line_is_cut_to_fit(self) -> None:
        code = "```\n" + "x" * 5000 + "\n```"
        chunks = chunks_from_markdown(code, SMALL, estimate_tokens)
        assert len(chunks) > 1
        for chunk in chunks:
            assert estimate_tokens(chunk.embed_text) <= SMALL.max_tokens
        assert "".join(chunk.text.split("\n")[1] for chunk in chunks) == "x" * 5000


class TestSplitTable:
    ROWS = [f"| row{i} | value{i} |" for i in range(60)]
    TABLE = "| a | b |\n|---|---|\n" + "\n".join(ROWS)

    def test_every_part_repeats_the_header(self) -> None:
        chunks = chunks_from_markdown(self.TABLE)
        assert len(chunks) > 1
        for chunk in chunks:
            assert chunk.text.startswith("| a | b |\n|---|---|\n")

    def test_rows_stay_whole_and_none_are_lost(self) -> None:
        chunks = chunks_from_markdown(self.TABLE)
        rows = [line for chunk in chunks for line in chunk.text.split("\n")[2:]]
        assert rows == self.ROWS

    def test_line_numbers_run_end_to_end(self) -> None:
        chunks = chunks_from_markdown(self.TABLE)
        assert chunks[0].start_line == 1
        assert chunks[-1].end_line == 62


class TestSplitProse:
    def test_cuts_fall_between_sentences(self) -> None:
        for chunk in chunks_from_text(sentences(30)):
            assert chunk.text.startswith("Sentence number")
            assert chunk.text.endswith("seven words.")

    def test_every_chunk_is_an_exact_slice_of_the_source(self) -> None:
        source = sentences(30)
        for chunk in chunks_from_text(source):
            assert chunk.text in source

    def test_line_numbers_match_the_source(self) -> None:
        source = sentences(30, separator="\n")
        lines = source.split("\n")
        chunks = chunks_from_text(source)
        assert len(chunks) > 1
        for chunk in chunks:
            assert "\n".join(lines[chunk.start_line - 1 : chunk.end_line]) == chunk.text

    def test_lines_are_used_where_there_is_no_punctuation(self) -> None:
        source = "\n".join(f"log entry {i} no stop" for i in range(50))
        lines = source.split("\n")
        chunks = chunks_from_text(source)
        assert len(chunks) > 1
        for chunk in chunks:
            assert "\n".join(lines[chunk.start_line - 1 : chunk.end_line]) == chunk.text

    def test_words_are_used_as_a_last_resort(self) -> None:
        source = words(300)
        chunks = chunks_from_text(source)
        assert len(chunks) > 1
        for chunk in chunks:
            assert chunk.text in source
            assert count_words(chunk.text) <= SMALL.max_tokens
        assert {word for chunk in chunks for word in chunk.text.split()} == set(source.split())

    def test_one_enormous_word_is_cut_and_nothing_is_lost(self) -> None:
        word = "abcdefgh" * 2000
        chunks = chunks_from_text(word, SMALL, estimate_tokens)
        assert len(chunks) > 1
        assert "".join(chunk.text for chunk in chunks) == word
        for chunk in chunks:
            assert estimate_tokens(chunk.embed_text) <= SMALL.max_tokens

    def test_long_list_is_cut_between_items(self) -> None:
        items = [f"- item{i} of the list" for i in range(50)]
        chunks = chunks_from_markdown("\n".join(items))
        assert len(chunks) > 1
        for chunk in chunks:
            for line in chunk.text.split("\n"):
                assert line in items


class TestOverlap:
    def test_a_split_paragraph_repeats_the_previous_sentence(self) -> None:
        chunks = chunks_from_text(sentences(30))
        assert len(chunks) > 1
        for first, second in pairwise(chunks):
            last_sentence = first.text[first.text.rindex("Sentence") :]
            assert second.text.startswith(last_sentence)

    def test_overlap_stays_within_its_budget(self) -> None:
        chunks = chunks_from_text(sentences(30))
        for first, second in pairwise(chunks):
            shared = 0
            first_words = first.text.split()
            second_words = second.text.split()
            for size in range(1, min(len(first_words), len(second_words)) + 1):
                if first_words[-size:] == second_words[:size]:
                    shared = size
            assert 0 < shared <= SMALL.overlap_tokens

    def test_a_sentence_too_long_for_the_budget_is_not_repeated(self) -> None:
        long_sentence = words(20) + "."
        chunks = chunks_from_text(" ".join([long_sentence] * 6))
        assert len(chunks) > 1
        for chunk in chunks:
            assert count_words(chunk.text) % 20 == 0

    def test_none_between_different_sections(self) -> None:
        chunks = chunks_from_markdown(f"# A\n\n{sentences(5)}\n\n# B\n\n{sentences(5)}\n")
        assert chunks[-1].section_path == ("B",)
        assert chunks[-1].text.count("Sentence number 4") == 1

    def test_none_is_taken_from_code(self) -> None:
        """The code is small enough for the budget, so only the kind rule keeps it out."""
        chunks = chunks_from_markdown(f"```\na b c d\n```\n\n{words(30)}\n")
        assert [chunk.text for chunk in chunks] == ["```\na b c d\n```", words(30)]

    def test_none_is_added_to_code(self) -> None:
        """The paragraph is small enough for the budget, so only the kind rule keeps it out."""
        code = f"```\n{words(26)}\n```"
        chunks = chunks_from_markdown(f"One two three four five six.\n\n{code}\n")
        assert [chunk.text for chunk in chunks] == ["One two three four five six.", code]

    def test_zero_budget_turns_it_off(self) -> None:
        settings = ChunkingSettings(30, 40, 0, 5, 6)
        chunks = chunks_from_text(sentences(30), settings)
        assert sum(chunk.text.count("Sentence") for chunk in chunks) == 30


class TestMergingSmallSections:
    def test_tiny_intro_merges_with_its_first_subsection(self) -> None:
        chunks = chunks_from_markdown(f"# Guide\n\nIntro.\n\n## Setup\n\n{words(15)}\n")
        assert len(chunks) == 1
        assert chunks[0].section_path == ("Guide",)
        assert chunks[0].text == f"Intro.\n\nSetup\n\n{words(15)}"
        assert (chunks[0].start_line, chunks[0].end_line) == (3, 7)

    def test_tiny_section_merges_into_the_one_before_it(self) -> None:
        chunks = chunks_from_markdown(f"# G\n\n## A\n\n{words(15)}\n\n## B\n\nTiny.\n")
        assert len(chunks) == 1
        assert chunks[0].section_path == ("G",)
        assert chunks[0].text == f"A\n\n{words(15)}\n\nB\n\nTiny."

    def test_several_tiny_siblings_collect_together(self) -> None:
        chunks = chunks_from_markdown("# G\n\n## A\n\nOne.\n\n## B\n\nTwo.\n\n## C\n\nThree.\n")
        assert len(chunks) == 1
        assert chunks[0].text == "A\n\nOne.\n\nB\n\nTwo.\n\nC\n\nThree."

    def test_no_merge_without_a_shared_parent(self) -> None:
        chunks = chunks_from_markdown("# A\n\nTiny.\n\n# B\n\nAlso tiny.\n")
        assert [chunk.section_path for chunk in chunks] == [("A",), ("B",)]

    def test_no_merge_when_the_result_passes_the_target(self) -> None:
        chunks = chunks_from_markdown(f"# G\n\nIntro.\n\n## A\n\n{words(30)}\n")
        assert [chunk.section_path for chunk in chunks] == [("G",), ("G", "A")]

    def test_no_merge_when_neither_is_small(self) -> None:
        chunks = chunks_from_markdown(f"# G\n\n## A\n\n{words(10)}\n\n## B\n\n{words(10)}\n")
        assert [chunk.section_path for chunk in chunks] == [("G", "A"), ("G", "B")]

    def test_heading_with_no_body_is_not_written_twice(self) -> None:
        chunks = chunks_from_markdown(f"# G\n\n## Empty\n\n## Full\n\n{words(10)}\n")
        assert len(chunks) == 1
        assert chunks[0].text == f"Empty\n\nFull\n\n{words(10)}"

    def test_heading_with_no_body_and_no_neighbour_is_still_kept(self) -> None:
        chunks = chunks_from_markdown("# Only\n")
        assert [chunk.text for chunk in chunks] == ["Only"]


class TestSizeLimits:
    def test_a_tiny_paragraph_is_not_packed_past_the_maximum(self) -> None:
        """Too small to count as past the target, so only the maximum separates these two."""
        chunks = chunks_from_markdown(f"# G\n\nOne two three.\n\n{words(38)}\n")
        assert [chunk.text for chunk in chunks] == ["One two three.", words(38)]

    def test_the_heading_counts_towards_the_maximum(self) -> None:
        """The block fits on its own, but not together with its heading."""
        chunks = chunks_from_markdown(f"# One two three four\n\n{words(39)}\n")
        assert len(chunks) > 1
        for chunk in chunks:
            assert count_words(chunk.embed_text) <= SMALL.max_tokens

    @pytest.mark.parametrize(
        ("settings", "count"),
        [
            (DEFAULT_SETTINGS, estimate_tokens),
            (DEFAULT_SETTINGS, count_words),
            (SMALL, estimate_tokens),
            (SMALL, count_words),
        ],
    )
    def test_nothing_passes_the_maximum(self, settings: ChunkingSettings, count) -> None:
        chunks = chunks_from_markdown(mixed_document(), settings, count)
        assert len(chunks) > 5
        for chunk in chunks:
            assert count(chunk.embed_text) <= settings.max_tokens
            assert chunk.token_count == count(chunk.embed_text)
            assert chunk.text.strip()

    @pytest.mark.parametrize("settings", [DEFAULT_SETTINGS, SMALL])
    def test_nothing_is_lost(self, settings: ChunkingSettings) -> None:
        source_blocks = MarkdownParser().parse(mixed_document().encode("utf-8")).blocks
        everything = "\n".join(
            chunk.text for chunk in chunks_from_markdown(mixed_document(), settings)
        )
        for word in " ".join(block.text for block in source_blocks).split():
            if word.startswith(("code", "row", "item", "plain", "line")):
                assert word in everything, word
        assert "".join(everything.split()).count("x" * 1000) > 0

    def test_settings_are_validated(self) -> None:
        with pytest.raises(ValueError, match="target_tokens"):
            ChunkingSettings(target_tokens=500, max_tokens=480)
        with pytest.raises(ValueError, match="overlap_tokens"):
            ChunkingSettings(overlap_tokens=400)
        with pytest.raises(ValueError, match="max_heading_tokens"):
            ChunkingSettings(max_heading_tokens=0)


class TestRepeatability:
    def test_the_same_input_gives_the_same_chunks(self) -> None:
        assert chunks_from_markdown(mixed_document(), DEFAULT_SETTINGS, estimate_tokens) == (
            chunks_from_markdown(mixed_document(), DEFAULT_SETTINGS, estimate_tokens)
        )

    @pytest.mark.parametrize("line_ending", ["\r\n", "\r"])
    def test_line_endings_make_no_difference(self, line_ending: str) -> None:
        text = mixed_document()
        assert chunks_from_markdown(
            text.replace("\n", line_ending), DEFAULT_SETTINGS, estimate_tokens
        ) == chunks_from_markdown(text, DEFAULT_SETTINGS, estimate_tokens)

    def test_line_endings_make_no_difference_to_plain_text(self) -> None:
        text = sentences(60, separator="\n")
        assert chunks_from_text(text.replace("\n", "\r\n")) == chunks_from_text(text)


class TestIdentifiers:
    def test_found_in_the_text(self) -> None:
        chunk = chunks_from_markdown("# G\n\nCall scheduleRetry() on RetryJob.\n")[0]
        assert {"scheduleretry", "retryjob"} <= set(chunk.identifiers)

    def test_found_in_the_heading(self) -> None:
        chunk = chunks_from_markdown("# RetryJob\n\nPlain words only.\n")[0]
        assert chunk.identifiers == ("retryjob",)

    def test_found_in_code(self) -> None:
        chunk = chunks_from_markdown("```java\nint MAX_RETRY_COUNT = 3;\n```\n")[0]
        assert chunk.identifiers == ("max_retry_count",)


class TestBlocksWithoutLineNumbers:
    """PDF and DOCX have no line numbers, and DOCX has no pages either."""

    def test_whole_block(self) -> None:
        document = parsed((Block("paragraph", "Some text.", page=3),))
        chunk = chunk_document(document, SMALL)[0]
        assert (chunk.start_line, chunk.end_line, chunk.page, chunk.end_page) == (None, None, 3, 3)

    def test_neither_lines_nor_pages(self) -> None:
        chunk = chunk_document(parsed((Block("paragraph", "Some text."),)), SMALL)[0]
        assert (chunk.start_line, chunk.page, chunk.end_page) == (None, None, None)

    def test_split_prose_and_table(self) -> None:
        table = "| a | b |\n|---|---|\n" + "\n".join(f"| r{i} | v{i} |" for i in range(60))
        document = parsed(
            (Block("paragraph", sentences(30), page=2), Block("table", table, page=5))
        )
        chunks = chunk_document(document, SMALL, count_words)
        assert len(chunks) > 2
        assert {chunk.start_line for chunk in chunks} == {None}
        assert chunks[0].page == 2
        assert chunks[-1].page == 5

    def test_a_chunk_across_pages_reports_the_range(self) -> None:
        document = parsed(
            (Block("paragraph", "First.", page=2), Block("paragraph", "Second.", page=3))
        )
        chunk = chunk_document(document, SMALL, count_words)[0]
        assert (chunk.page, chunk.end_page) == (2, 3)

    def test_a_merged_chunk_reports_the_whole_range(self) -> None:
        document = parsed(
            (
                Block("paragraph", "Intro.", ("G",), page=1),
                Block("paragraph", "Body text here.", ("G", "A"), page=4),
            )
        )
        chunks = chunk_document(document, SMALL, count_words)
        assert len(chunks) == 1
        assert (chunks[0].page, chunks[0].end_page) == (1, 4)
