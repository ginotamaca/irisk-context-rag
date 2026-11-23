"""Parse plain text into paragraphs, separated by blank lines."""

from irisk_context_rag.models import Block, ParseOutput
from irisk_context_rag.parsing.base import decode_text


class TextParser:
    def parse(self, content: bytes) -> ParseOutput:
        lines = decode_text(content).split("\n")
        blocks = []
        start = None
        # The extra blank line closes a paragraph that runs to the end of the file.
        for number, line in enumerate([*lines, ""], start=1):
            if line.strip():
                if start is None:
                    start = number
            elif start is not None:
                text = "\n".join(lines[start - 1 : number - 1])
                blocks.append(Block("paragraph", text, (), start, number - 1))
                start = None
        return ParseOutput(tuple(blocks))
