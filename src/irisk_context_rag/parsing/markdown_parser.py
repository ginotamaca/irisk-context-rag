"""Parse Markdown into blocks under their heading path, keeping each block's source text."""

from markdown_it import MarkdownIt
from markdown_it.token import Token

from irisk_context_rag.models import ParseOutput
from irisk_context_rag.parsing.base import SectionTracker, decode_text

_MARKDOWN = MarkdownIt("commonmark").enable("table")

_BLOCK_KINDS = {
    "paragraph_open": "paragraph",
    "bullet_list_open": "list",
    "ordered_list_open": "list",
    "blockquote_open": "quote",
    "fence": "code",
    "code_block": "code",
    "table_open": "table",
    "html_block": "html",
}


def _front_matter_length(lines: list[str]) -> int:
    """Return how many lines a leading YAML block takes, or 0 if there isn't one."""
    if lines[0].rstrip() != "---":
        return 0
    for index, line in enumerate(lines[1:], start=1):
        if line.rstrip() in ("---", "..."):
            return index + 1
    return 0


def _source_slice(lines: list[str], token_map: list[int]) -> tuple[str, int, int] | None:
    """Return a block's source text and 1-based line range, without surrounding blank lines."""
    start, end = token_map
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    if start == end:
        return None
    return "\n".join(lines[start:end]), start + 1, end


def _heading_title(inline: Token) -> str:
    """Return a heading's words, without Markdown formatting such as ** or backticks."""
    parts = []
    for child in inline.children or []:
        if child.type in ("text", "code_inline", "image"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
    return " ".join("".join(parts).split())


class MarkdownParser:
    def parse(self, content: bytes) -> ParseOutput:
        lines = decode_text(content).split("\n")
        tracker = SectionTracker()

        # Without this, CommonMark reads "title: x" followed by "---" as a heading.
        front_matter = _front_matter_length(lines)
        if front_matter:
            body = lines[1 : front_matter - 1]
            if any(line.strip() for line in body):
                tracker.add_block("metadata", "\n".join(body), 2, front_matter - 1)

        visible = [""] * front_matter + lines[front_matter:]
        tokens = _MARKDOWN.parse("\n".join(visible))
        for index, token in enumerate(tokens):
            if token.level != 0 or token.map is None:
                continue  # Headings inside lists and quotes are part of those blocks.

            if token.type == "heading_open":
                title = _heading_title(tokens[index + 1])
                source = _source_slice(visible, token.map)
                if title and source is not None:
                    tracker.add_heading(int(token.tag[1:]), title, source[1], source[2])
                continue

            kind = _BLOCK_KINDS.get(token.type)
            source = _source_slice(visible, token.map) if kind else None
            if kind is not None and source is not None:
                tracker.add_block(kind, source[0], source[1], source[2])

        return ParseOutput(tracker.finish())
