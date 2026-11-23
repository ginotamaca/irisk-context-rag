"""Split a parsed document into chunks, following its structure first.

Blocks that fit stay whole. A block that doesn't fit is cut at the gentlest boundary that works,
and pieces are then packed back together up to the target size within each section.
"""

import re
from bisect import bisect_left
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import groupby, pairwise

from irisk_context_rag.chunking.identifiers import extract_identifiers
from irisk_context_rag.models import Block, Chunk, ParsedDocument

TokenCounter = Callable[[str], int]

# Raise this whenever a change here can split the same document differently. It's part of each
# document's pipeline fingerprint, so the next ingest re-indexes every document.
CHUNKER_VERSION = 1

_TOKEN = re.compile(r"\w+|[^\w\s]")
_SENTENCE_GAP = re.compile(r"(?<=[.!?])\s+")
_LINE_BREAK = re.compile(r"\n")
_WORD = re.compile(r"\S+")
_FENCE = re.compile(r" {0,3}(?:`{3,}|~{3,})")

_WRAPPED_KINDS = frozenset({"code", "table"})  # Each part repeats the fence or table header.
_OVERLAP_KINDS = frozenset({"paragraph", "list", "quote"})


def estimate_tokens(text: str) -> int:
    """Estimate a token count, usually on the high side, for previews made before the models are
    set up. Anything that's embedded is counted with the model's own tokenizer instead."""
    return sum(1 + len(match.group()) // 4 for match in _TOKEN.finditer(text))


@dataclass(frozen=True)
class ChunkingSettings:
    target_tokens: int = 350
    max_tokens: int = 480  # The embedding model reads at most 512.
    overlap_tokens: int = 50
    small_tokens: int = 40  # A section below this merges with a neighbour if it can.
    max_heading_tokens: int = 60  # Keeps a very long heading from crowding out the text.

    def __post_init__(self) -> None:
        if not 0 <= self.overlap_tokens < self.target_tokens <= self.max_tokens:
            raise ValueError("settings need 0 <= overlap_tokens < target_tokens <= max_tokens")
        if not 0 < self.max_heading_tokens < self.max_tokens:
            raise ValueError("settings need 0 < max_heading_tokens < max_tokens")


DEFAULT_SETTINGS = ChunkingSettings()


@dataclass(frozen=True)
class _Piece:
    """An indivisible part of a block. Offsets are None if the text isn't a plain slice."""

    text: str
    block_index: int
    start: int | None
    end: int | None
    start_line: int | None
    end_line: int | None
    kind: str
    page: int | None
    tokens: int


@dataclass(frozen=True)
class _Draft:
    section_path: tuple[str, ...]
    text: str
    start_line: int | None
    end_line: int | None
    page: int | None
    end_page: int | None


def _hard_spans(
    text: str, start: int, end: int, limit: int, count: TokenCounter
) -> list[tuple[int, int]]:
    """Cut text with no usable boundaries, such as one enormous word."""
    spans = []
    position = start
    while position < end:
        size = min(end - position, limit * 4)
        while size > 1 and count(text[position : position + size]) > limit:
            size //= 2
        spans.append((position, position + size))
        position += size
    return spans


def _word_spans(
    text: str, start: int, end: int, limit: int, budget: int, count: TokenCounter
) -> list[tuple[int, int]]:
    """Group words into small runs, so a long unpunctuated text doesn't make a piece per word."""
    spans: list[tuple[int, int]] = []
    group: tuple[int, int] | None = None
    tokens = 0
    for match in _WORD.finditer(text, start, end):
        word_tokens = count(match.group())
        if word_tokens > limit:
            if group is not None:
                spans.append(group)
                group = None
            spans.extend(_hard_spans(text, match.start(), match.end(), limit, count))
        elif group is not None and tokens + word_tokens <= budget:
            group = (group[0], match.end())
            tokens += word_tokens
        else:
            if group is not None:
                spans.append(group)
            group = match.span()
            tokens = word_tokens
    if group is not None:
        spans.append(group)
    return spans


def _flowing_spans(
    text: str,
    start: int,
    end: int,
    splitters: Sequence[re.Pattern[str]],
    limit: int,
    budget: int,
    count: TokenCounter,
) -> list[tuple[int, int]]:
    """Split at the first boundary type that makes the text fit, then the next, then words."""
    if count(text[start:end]) <= limit:
        return [(start, end)]
    if not splitters:
        return _word_spans(text, start, end, limit, budget, count)
    spans = []
    position = start
    for match in splitters[0].finditer(text, start, end):
        if match.start() > position:
            spans.extend(
                _flowing_spans(
                    text, position, match.start(), splitters[1:], limit, budget, count
                )
            )
        position = match.end()
    if position < end:
        spans.extend(_flowing_spans(text, position, end, splitters[1:], limit, budget, count))
    return spans


def _flowing_pieces(
    index: int, block: Block, limit: int, settings: ChunkingSettings, count: TokenCounter
) -> list[_Piece]:
    splitters = (
        (_SENTENCE_GAP, _LINE_BREAK)
        if block.kind == "paragraph"
        else (_LINE_BREAK, _SENTENCE_GAP)
    )
    text = block.text
    spans = _flowing_spans(text, 0, len(text), splitters, limit, settings.overlap_tokens, count)
    newlines = [match.start() for match in _LINE_BREAK.finditer(text)]

    def line_of(offset: int) -> int | None:
        if block.start_line is None:
            return None
        return block.start_line + bisect_left(newlines, offset)

    return [
        _Piece(
            text[start:end],
            index,
            start,
            end,
            line_of(start),
            line_of(end - 1),
            block.kind,
            block.page,
            count(text[start:end]),
        )
        for start, end in spans
        if text[start:end].strip()
    ]


def _wrapped_pieces(
    index: int, block: Block, limit: int, settings: ChunkingSettings, count: TokenCounter
) -> list[_Piece]:
    """Split code on lines and tables on rows, repeating the fence or header in each part."""
    lines = block.text.split("\n")
    head: list[str] = []
    tail: list[str] = []
    if block.kind == "table" and len(lines) > 2:
        head = lines[:2]
    elif block.kind == "code" and _FENCE.match(lines[0]):
        head = lines[:1]
        if len(lines) > 1 and _FENCE.match(lines[-1]):
            tail = lines[-1:]
    wrapper_tokens = count("\n".join(head + tail))
    if wrapper_tokens > limit // 4:  # Too large to repeat, so leave the parts unwrapped.
        head, tail, wrapper_tokens = [], [], 0

    first_body = len(head)
    last_body = len(lines) - len(tail)
    room = limit - wrapper_tokens
    goal = min(settings.target_tokens, limit) - wrapper_tokens

    pieces: list[_Piece] = []
    current: list[str] = []
    current_tokens = 0
    current_first = current_last = first_body

    def flush() -> None:
        text = "\n".join(head + current + tail)
        start_line = end_line = None
        if block.start_line is not None:
            start_line = block.start_line + current_first
            end_line = block.start_line + current_last
        pieces.append(
            _Piece(
                text, index, None, None, start_line, end_line, block.kind, block.page, count(text)
            )
        )

    for line_index in range(first_body, last_body):
        line = lines[line_index]
        parts = [line[a:b] for a, b in _hard_spans(line, 0, len(line), room, count)] or [""]
        for part in parts:
            tokens = count(part)
            if current and current_tokens + tokens > goal:
                flush()
                current = []
                current_tokens = 0
                current_first = line_index
            current.append(part)
            current_tokens += tokens
            current_last = line_index
    if current:
        flush()

    if pieces and block.start_line is not None:
        # The first part includes the opening fence or header, and the last the closing fence.
        pieces[0] = _replace_lines(pieces[0], block.start_line, pieces[0].end_line)
        pieces[-1] = _replace_lines(pieces[-1], pieces[-1].start_line, block.end_line)
    return pieces


def _replace_lines(piece: _Piece, start_line: int | None, end_line: int | None) -> _Piece:
    return _Piece(
        piece.text,
        piece.block_index,
        piece.start,
        piece.end,
        start_line,
        end_line,
        piece.kind,
        piece.page,
        piece.tokens,
    )


def _pieces_for_block(
    index: int, block: Block, limit: int, settings: ChunkingSettings, count: TokenCounter
) -> list[_Piece]:
    tokens = count(block.text)
    if tokens <= limit:
        return [
            _Piece(
                block.text,
                index,
                0,
                len(block.text),
                block.start_line,
                block.end_line,
                block.kind,
                block.page,
                tokens,
            )
        ]
    if block.kind in _WRAPPED_KINDS:
        return _wrapped_pieces(index, block, limit, settings, count)
    return _flowing_pieces(index, block, limit, settings, count)


def _heading_line(path: tuple[str, ...], limit: int, count: TokenCounter) -> str:
    """Return the heading path, keeping the innermost headings if the whole path is too long."""
    if not path:
        return ""
    for start in range(len(path)):
        line = " > ".join(path[start:])
        if count(line) <= limit:
            return line
    first_start, first_end = _hard_spans(path[-1], 0, len(path[-1]), limit, count)[0]
    return path[-1][first_start:first_end]


def _embed_text(
    path: tuple[str, ...], text: str, settings: ChunkingSettings, count: TokenCounter
) -> str:
    heading = _heading_line(path, settings.max_heading_tokens, count)
    return f"{heading}\n\n{text}" if heading else text


def _render(path: tuple[str, ...], blocks: Sequence[Block], pieces: Sequence[_Piece]) -> _Draft:
    """Join pieces, restoring the original spacing between pieces cut from the same block."""
    parts = [pieces[0].text]
    for previous, piece in pairwise(pieces):
        same_block = previous.block_index == piece.block_index
        if same_block and previous.end is not None and piece.start is not None:
            parts.append(blocks[piece.block_index].text[previous.end : piece.start])
        else:
            parts.append("\n\n")
        parts.append(piece.text)
    starts = [piece.start_line for piece in pieces if piece.start_line is not None]
    ends = [piece.end_line for piece in pieces if piece.end_line is not None]
    pages = [piece.page for piece in pieces if piece.page is not None]
    return _Draft(
        path,
        "".join(parts),
        min(starts) if starts else None,
        max(ends) if ends else None,
        min(pages) if pages else None,
        max(pages) if pages else None,
    )


def _overlap_tail(
    previous: Sequence[_Piece], piece: _Piece, limit: int, settings: ChunkingSettings
) -> list[_Piece]:
    """Return the end of the last chunk to repeat at the start of the next, if that makes sense."""
    if piece.kind not in _OVERLAP_KINDS:
        return []
    tail: list[_Piece] = []
    tokens = 0
    for candidate in reversed(previous):
        if candidate.kind not in _OVERLAP_KINDS:
            break
        if tokens + candidate.tokens > settings.overlap_tokens:
            break
        tail.insert(0, candidate)
        tokens += candidate.tokens
    return tail if tokens + piece.tokens <= limit else []


def _pack_section(
    path: tuple[str, ...],
    blocks: Sequence[Block],
    settings: ChunkingSettings,
    count: TokenCounter,
) -> list[_Draft]:
    heading = _heading_line(path, settings.max_heading_tokens, count)
    limit = settings.max_tokens - count(heading)
    pieces = [
        piece
        for index, block in enumerate(blocks)
        for piece in _pieces_for_block(index, block, limit, settings, count)
    ]

    drafts: list[_Draft] = []
    current: list[_Piece] = []
    current_tokens = 0
    for piece in pieces:
        total = current_tokens + piece.tokens
        over_target = total > settings.target_tokens and current_tokens >= settings.small_tokens
        if current and (total > limit or over_target):
            drafts.append(_render(path, blocks, current))
            current = _overlap_tail(current, piece, limit, settings)
            current_tokens = sum(part.tokens for part in current)
        current.append(piece)
        current_tokens += piece.tokens
    if current:
        drafts.append(_render(path, blocks, current))
    return drafts


def _common_prefix(first: tuple[str, ...], second: tuple[str, ...]) -> tuple[str, ...]:
    shared = []
    for a, b in zip(first, second, strict=False):
        if a != b:
            break
        shared.append(a)
    return tuple(shared)


def _labelled(draft: _Draft, common: tuple[str, ...]) -> str:
    """Keep the headings that a merged chunk's shorter section path no longer shows."""
    relative = draft.section_path[len(common) :]
    if not relative:
        return draft.text
    label = " > ".join(relative)
    if draft.text == draft.section_path[-1]:  # A heading with no body is just its own label.
        return label
    return f"{label}\n\n{draft.text}"


def _merged(
    first: _Draft, second: _Draft, settings: ChunkingSettings, count: TokenCounter
) -> _Draft | None:
    """Merge neighbouring sections if one is very small, they share a parent, and they fit."""
    if first.section_path == second.section_path:
        return None
    if min(count(first.text), count(second.text)) >= settings.small_tokens:
        return None
    common = _common_prefix(first.section_path, second.section_path)
    if not common:
        return None
    text = f"{_labelled(first, common)}\n\n{_labelled(second, common)}"
    if count(_embed_text(common, text, settings, count)) > settings.target_tokens:
        return None
    return _Draft(
        common,
        text,
        first.start_line if first.start_line is not None else second.start_line,
        second.end_line if second.end_line is not None else first.end_line,
        first.page if first.page is not None else second.page,
        second.end_page if second.end_page is not None else first.end_page,
    )


def chunk_document(
    parsed: ParsedDocument,
    settings: ChunkingSettings = DEFAULT_SETTINGS,
    count_tokens: TokenCounter = estimate_tokens,
) -> tuple[Chunk, ...]:
    drafts: list[_Draft] = []
    for path, section_blocks in groupby(parsed.blocks, key=lambda block: block.section_path):
        for draft in _pack_section(path, tuple(section_blocks), settings, count_tokens):
            merged = _merged(drafts[-1], draft, settings, count_tokens) if drafts else None
            if merged is not None:
                drafts[-1] = merged
            else:
                drafts.append(draft)

    chunks = []
    for ordinal, draft in enumerate(drafts):
        embed_text = _embed_text(draft.section_path, draft.text, settings, count_tokens)
        chunks.append(
            Chunk(
                ordinal=ordinal,
                text=draft.text,
                embed_text=embed_text,
                section_path=draft.section_path,
                start_line=draft.start_line,
                end_line=draft.end_line,
                page=draft.page,
                end_page=draft.end_page,
                token_count=count_tokens(embed_text),
                identifiers=extract_identifiers(embed_text),
            )
        )
    return tuple(chunks)
