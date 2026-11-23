import io
import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from irisk_context_rag.models import Block, ParseOutput
from irisk_context_rag.parsing import runner, worker
from irisk_context_rag.parsing.base import ParseError
from irisk_context_rag.parsing.docx_parser import DocxParser
from irisk_context_rag.parsing.markdown_parser import MarkdownParser
from irisk_context_rag.parsing.pdf_parser import PdfParser
from irisk_context_rag.parsing.registry import parser_for
from irisk_context_rag.parsing.runner import parse_document
from irisk_context_rag.parsing.text_parser import TextParser
from tests.conftest import make_document
from tests.file_builders import GAP, build_pdf, docx_bytes, new_docx

TIMEOUT = 60


def sample_docx() -> bytes:
    document = new_docx()
    document.add_heading("Guide", 1)
    document.add_paragraph("Body text with café.")
    return docx_bytes(document)


SAMPLES = {
    ".md": "# Guide\n\nBody text with café.\n".encode(),
    ".txt": "Body text with café.\n".encode(),
    ".pdf": build_pdf([[(16, "Guide"), GAP, (10, "Body text that is long enough for the body.")]]),
    ".docx": sample_docx(),
}


def use_worker(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    """Replace the worker with a small program, to test how the parent handles its behaviour."""
    monkeypatch.setattr(runner, "_worker_command", lambda _type: [sys.executable, "-c", code])


class TestRealWorker:
    @pytest.mark.parametrize("file_type", SAMPLES)
    def test_gives_the_same_result_as_parsing_directly(self, file_type: str) -> None:
        document = make_document(SAMPLES[file_type], file_type)
        parsed = parse_document(document, TIMEOUT)
        direct = parser_for(file_type).parse(SAMPLES[file_type])
        assert parsed.blocks == direct.blocks
        assert parsed.warnings == direct.warnings
        assert parsed.item == document.item
        assert parsed.blocks

    def test_non_ascii_text_survives(self) -> None:
        parsed = parse_document(make_document(SAMPLES[".md"], ".md"), TIMEOUT)
        assert parsed.blocks[0].text == "Body text with café."

    def test_section_path_comes_back_as_a_tuple(self) -> None:
        parsed = parse_document(make_document(SAMPLES[".md"], ".md"), TIMEOUT)
        assert parsed.blocks[0].section_path == ("Guide",)

    def test_warnings_come_through(self) -> None:
        document = new_docx()
        document.add_paragraph("Body.")
        from docx.oxml import parse_xml
        from docx.oxml.ns import nsdecls

        document.paragraphs[0]._p.append(
            parse_xml(f'<w:ins {nsdecls("w")} w:id="1" w:author="T"></w:ins>')
        )
        parsed = parse_document(make_document(docx_bytes(document), ".docx"), TIMEOUT)
        assert parsed.warnings == ("tracked changes were left out",)

    @pytest.mark.parametrize(
        ("content", "file_type", "reason"),
        [
            (b"caf\xe9", ".txt", "not valid UTF-8 text"),
            (b"caf\xe9", ".md", "not valid UTF-8 text"),
            (b"not a pdf", ".pdf", "not a readable PDF"),
            (b"not a docx", ".docx", "not a valid DOCX file"),
        ],
    )
    def test_a_parser_refusal_comes_through(
        self, content: bytes, file_type: str, reason: str
    ) -> None:
        with pytest.raises(ParseError) as caught:
            parse_document(make_document(content, file_type), TIMEOUT)
        assert str(caught.value) == reason

    def test_a_module_planted_in_the_current_folder_is_not_imported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        marker = tmp_path / "planted-code-ran"
        for name in ("json", "docx", "markdown_it"):
            (tmp_path / f"{name}.py").write_text(
                f"open({str(marker)!r}, 'w').close()\nraise SystemExit('planted')\n",
                encoding="utf-8",
            )
        monkeypatch.chdir(tmp_path)
        parsed = parse_document(make_document(SAMPLES[".md"], ".md"), TIMEOUT)
        assert parsed.blocks
        assert not marker.exists()

    def test_python_path_settings_are_ignored(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        marker = tmp_path / "planted-code-ran"
        (tmp_path / "json.py").write_text(
            f"open({str(marker)!r}, 'w').close()\nraise SystemExit('planted')\n", encoding="utf-8"
        )
        monkeypatch.setenv("PYTHONPATH", str(tmp_path))
        assert parse_document(make_document(SAMPLES[".md"], ".md"), TIMEOUT).blocks
        assert not marker.exists()


class TestUnsupportedTypes:
    def test_no_worker_is_started(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("no worker should start for an unsupported type")

        monkeypatch.setattr(subprocess, "run", fail)
        with pytest.raises(ParseError, match="no parser for .exe files"):
            parse_document(make_document(b"x", ".exe"), TIMEOUT)


class TestTimeLimit:
    def test_a_hung_parser_is_stopped_at_the_limit(self, monkeypatch: pytest.MonkeyPatch) -> None:
        use_worker(monkeypatch, "import time; time.sleep(120)")
        started = time.perf_counter()
        with pytest.raises(ParseError, match="took longer than the 1-second parse limit"):
            parse_document(make_document(b"x", ".md"), 1)
        assert time.perf_counter() - started < 30

    def test_the_hung_process_is_really_gone(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        heartbeat = tmp_path / "heartbeat"
        use_worker(
            monkeypatch,
            "import time\n"
            f"path = {str(heartbeat)!r}\n"
            "while True:\n"
            "    open(path, 'a').write('.')\n"
            "    time.sleep(0.1)\n",
        )
        with pytest.raises(ParseError, match="parse limit"):
            parse_document(make_document(b"x", ".md"), 2)
        size_after_kill = heartbeat.stat().st_size
        assert size_after_kill > 0
        time.sleep(1)
        assert heartbeat.stat().st_size == size_after_kill

    def test_a_parser_in_time_is_not_affected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        use_worker(
            monkeypatch,
            "import sys; sys.stdin.buffer.read(); print('{\"blocks\": [], \"warnings\": []}')",
        )
        assert parse_document(make_document(b"x", ".md"), TIMEOUT).blocks == ()


class TestWorkerFailures:
    @pytest.mark.parametrize(
        "code",
        [
            "raise SystemExit(3)",
            "print('not json')",
            "print('')",
            "print('[]')",
            "print('{}')",
            "print('{\"blocks\": [], \"warning\": []}')",
            "print('{\"blocks\": [{\"unknown\": 1}], \"warnings\": []}')",
            "print('{\"blocks\": [{\"kind\": \"paragraph\"}], \"warnings\": []}')",
            "print('{\"blocks\": 5, \"warnings\": []}')",
        ],
        ids=[
            "crash",
            "not json",
            "no output",
            "wrong shape",
            "empty object",
            "missing key",
            "unknown field",
            "missing field",
            "wrong type",
        ],
    )
    def test_are_reported_safely(self, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
        use_worker(monkeypatch, f"import sys; sys.stdin.buffer.read(); {code}")
        with pytest.raises(ParseError, match="the parser stopped unexpectedly"):
            parse_document(make_document(b"x", ".md"), TIMEOUT)

    def test_a_crash_message_is_not_passed_on(self, monkeypatch: pytest.MonkeyPatch) -> None:
        use_worker(
            monkeypatch,
            "import sys; print('private document words', file=sys.stderr); raise SystemExit(1)",
        )
        with pytest.raises(ParseError) as caught:
            parse_document(make_document(b"x", ".md"), TIMEOUT)
        assert "private" not in str(caught.value)

    def test_a_worker_that_cannot_start_is_reported(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "_worker_command", lambda _type: ["no-such-program-xyz"])
        with pytest.raises(ParseError, match="the parser stopped unexpectedly"):
            parse_document(make_document(b"x", ".md"), TIMEOUT)


class TestWorkerProcess:
    """The worker's own logic, run in this process so a fake parser can be swapped in."""

    def run_worker(self, monkeypatch: pytest.MonkeyPatch, parser: object) -> dict:
        output = io.BytesIO()
        monkeypatch.setattr(sys, "argv", ["worker", ".md"])
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b"content")))
        monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=output))
        monkeypatch.setattr(worker, "parser_for", lambda _type: parser)
        assert worker.main() == 0
        return json.loads(output.getvalue())

    def test_a_library_printing_cannot_corrupt_the_result(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class NoisyParser:
            def parse(self, content: bytes) -> ParseOutput:
                print("a library wrote this to stdout")
                return ParseOutput((Block("paragraph", content.decode()),))

        result = self.run_worker(monkeypatch, NoisyParser())
        assert result["blocks"][0]["text"] == "content"

    def test_an_unexpected_error_message_is_not_passed_on(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        class BrokenParser:
            def parse(self, _content: bytes) -> ParseOutput:
                raise RuntimeError("private document words")

        result = self.run_worker(monkeypatch, BrokenParser())
        assert result == {"error": "can't be read as a .md file"}

    def test_running_out_of_recursion_is_reported(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class DeepParser:
            def parse(self, _content: bytes) -> ParseOutput:
                raise RecursionError

        assert "error" in self.run_worker(monkeypatch, DeepParser())

    def test_a_parse_error_keeps_its_message(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class RefusingParser:
            def parse(self, _content: bytes) -> ParseOutput:
                raise ParseError("a safe reason")

        assert self.run_worker(monkeypatch, RefusingParser()) == {"error": "a safe reason"}


class TestParserChoice:
    @pytest.mark.parametrize(
        ("file_type", "parser"),
        [(".md", MarkdownParser), (".txt", TextParser), (".pdf", PdfParser), (".docx", DocxParser)],
    )
    def test_each_supported_type(self, file_type: str, parser: type) -> None:
        assert isinstance(parser_for(file_type), parser)

    def test_an_unknown_type_is_refused(self) -> None:
        with pytest.raises(ParseError, match="no parser for .exe files"):
            parser_for(".exe")

    def test_importing_the_cli_does_not_load_the_heavy_libraries(self) -> None:
        code = (
            "import sys, irisk_context_rag.cli\n"
            "print(sorted({'pdfplumber', 'docx'} & set(sys.modules)))\n"
        )
        result = subprocess.run(
            [sys.executable, "-I", "-c", code], capture_output=True, text=True, check=True
        )
        assert result.stdout.strip() == "[]"
