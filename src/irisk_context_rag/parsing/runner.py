"""Parse a document in a separate process with a time limit.

Python can't reliably stop a parser stuck inside a library, but it can kill a process. Every
format goes through this, so there's one route for documents and one way for parsing to fail.
"""

import json
import subprocess
import sys

from irisk_context_rag.models import Block, FetchedDocument, ParsedDocument
from irisk_context_rag.parsing.base import ParseError
from irisk_context_rag.parsing.registry import SUPPORTED_FILE_TYPES

_UNEXPECTED_FAILURE = "the parser stopped unexpectedly"


def _worker_command(file_type: str) -> list[str]:
    # -I ignores the current folder and PYTHON* settings. Without it, "python -m" puts the current
    # folder first on the import path, so a planted json.py among documents would run.
    return [sys.executable, "-I", "-m", "irisk_context_rag.parsing.worker", file_type]


def _block_from_json(data: dict) -> Block:
    return Block(**{**data, "section_path": tuple(data["section_path"])})


def parse_document(document: FetchedDocument, timeout_seconds: int) -> ParsedDocument:
    """Parse a document, raising ParseError if it can't be parsed or takes too long."""
    file_type = document.item.file_type
    if file_type not in SUPPORTED_FILE_TYPES:
        raise ParseError(f"no parser for {file_type} files")

    try:
        completed = subprocess.run(
            _worker_command(file_type),
            input=document.content,
            capture_output=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ParseError(f"took longer than the {timeout_seconds}-second parse limit") from None
    except OSError:
        raise ParseError(_UNEXPECTED_FAILURE) from None

    # stderr is deliberately ignored, because a library's message could quote document content.
    if completed.returncode != 0:
        raise ParseError(_UNEXPECTED_FAILURE)
    try:
        result = json.loads(completed.stdout)
        if "error" in result:
            raise ParseError(str(result["error"]))
        blocks = tuple(_block_from_json(block) for block in result["blocks"])
        warnings = tuple(str(warning) for warning in result["warnings"])
    except (ValueError, KeyError, TypeError):
        raise ParseError(_UNEXPECTED_FAILURE) from None
    return ParsedDocument(document.item, blocks, warnings)
