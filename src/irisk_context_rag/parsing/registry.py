"""Pick the parser for a file type."""

from irisk_context_rag.parsing.base import ParseError, Parser

# Raise a file type's number whenever its parser's output changes, including after a library update
# that changes the text it extracts. It's part of each document's pipeline fingerprint, so the next
# ingest re-indexes the documents of that type, and only those.
PARSER_VERSIONS = {".md": 1, ".txt": 1, ".pdf": 1, ".docx": 1}
SUPPORTED_FILE_TYPES = frozenset(PARSER_VERSIONS)


def parser_for(file_type: str) -> Parser:
    # Imported here because the PDF and DOCX libraries are slow to load, and every command would
    # otherwise pay for them. Only the parse worker ever calls this.
    if file_type == ".md":
        from irisk_context_rag.parsing.markdown_parser import MarkdownParser

        return MarkdownParser()
    if file_type == ".txt":
        from irisk_context_rag.parsing.text_parser import TextParser

        return TextParser()
    if file_type == ".pdf":
        from irisk_context_rag.parsing.pdf_parser import PdfParser

        return PdfParser()
    if file_type == ".docx":
        from irisk_context_rag.parsing.docx_parser import DocxParser

        return DocxParser()
    raise ParseError(f"no parser for {file_type} files")
