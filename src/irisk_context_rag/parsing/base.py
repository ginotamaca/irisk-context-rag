"""The interface every parser implements, and the helpers they share."""

import unicodedata
from dataclasses import dataclass
from typing import Protocol

from irisk_context_rag.models import Block, ParseOutput


class ParseError(Exception):
    """A document can't be parsed. The message is safe to show: it never holds document text."""


class Parser(Protocol):
    def parse(self, content: bytes) -> ParseOutput: ...


def normalize_text(text: str) -> str:
    """Use one line ending and one Unicode form, so a file gives the same text on any machine."""
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def decode_text(content: bytes) -> str:
    """Decode a text file, refusing anything that isn't UTF-8 rather than guessing."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ParseError("not valid UTF-8 text") from None
    if "\0" in text:
        raise ParseError("contains binary data, not text")
    return normalize_text(text)


@dataclass
class _OpenHeading:
    level: int
    title: str
    start_line: int | None
    end_line: int | None
    page: int | None
    is_empty: bool = True  # No body text and no subsections so far.


class SectionTracker:
    """Build blocks under their heading path, as headings and content arrive in reading order."""

    def __init__(self) -> None:
        self._blocks: list[Block] = []
        self._headings: list[_OpenHeading] = []

    def _path(self) -> tuple[str, ...]:
        return tuple(heading.title for heading in self._headings)

    def _close_headings(self, level: int) -> None:
        while self._headings and self._headings[-1].level >= level:
            heading = self._headings[-1]
            # A heading with nothing under it would otherwise vanish from the index.
            if heading.is_empty:
                self._blocks.append(
                    Block(
                        "heading",
                        heading.title,
                        self._path(),
                        heading.start_line,
                        heading.end_line,
                        heading.page,
                    )
                )
            self._headings.pop()

    def add_heading(
        self,
        level: int,
        title: str,
        start_line: int | None = None,
        end_line: int | None = None,
        page: int | None = None,
    ) -> None:
        self._close_headings(level)
        if self._headings:
            self._headings[-1].is_empty = False
        self._headings.append(_OpenHeading(level, title, start_line, end_line, page))

    def add_block(
        self,
        kind: str,
        text: str,
        start_line: int | None = None,
        end_line: int | None = None,
        page: int | None = None,
    ) -> None:
        self._blocks.append(Block(kind, text, self._path(), start_line, end_line, page))
        if self._headings:
            self._headings[-1].is_empty = False

    def finish(self) -> tuple[Block, ...]:
        self._close_headings(0)
        return tuple(self._blocks)
