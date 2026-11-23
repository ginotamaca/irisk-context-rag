import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from irisk_context_rag.cli import _format_size, _printable, app
from irisk_context_rag.ingest import pipeline
from irisk_context_rag.service import qdrant_process
from tests.file_builders import GAP, IMAGE_ONLY, build_pdf, docx_bytes, new_docx

runner = CliRunner()


def write(path: Path, content: str = "synthetic text") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def snapshot(folder: Path) -> dict[str, bytes]:
    """Capture every file's path and bytes, to prove a command changed nothing."""
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


@pytest.fixture
def home_config(isolated_home: Path, valid_config_text: str) -> Path:
    isolated_home.mkdir()
    config = isolated_home / "config.toml"
    config.write_text(valid_config_text, encoding="utf-8")
    return config


@pytest.mark.usefixtures("home_config")
class TestDryRun:
    def test_reports_accepted_and_refused_files_with_reasons(self, approved_root: Path) -> None:
        write(approved_root / "guide.md", "12345")
        write(approved_root / "sub" / "notes.txt")
        write(approved_root / ".env")
        write(approved_root / "app.exe")
        write(approved_root / "blank.txt", "")

        result = runner.invoke(
            app, ["ingest", str(approved_root), "--project", "demo", "--dry-run"]
        )

        assert result.exit_code == 0
        assert "Dry run for project 'demo'" in result.output
        assert "Accepted (2):" in result.output
        assert "guide.md (5 B)" in result.output
        assert "sub/notes.txt" in result.output
        assert "Refused (3):" in result.output
        assert ".env: name commonly holds secrets" in result.output
        assert "app.exe: file type not allowed" in result.output
        assert "blank.txt: file is empty" in result.output

    def test_single_accepted_file(self, approved_root: Path) -> None:
        path = write(approved_root / "guide.md")
        result = runner.invoke(app, ["ingest", str(path), "--project", "demo", "--dry-run"])
        assert result.exit_code == 0
        assert "Accepted (1):" in result.output

    def test_exit_code_is_1_when_nothing_is_accepted(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        path = write(tmp_path / "elsewhere" / "a.md")
        result = runner.invoke(app, ["ingest", str(path), "--project", "demo", "--dry-run"])
        assert result.exit_code == 1
        assert "outside this project's approved folders" in result.output

    def test_empty_folder_says_so(self, approved_root: Path) -> None:
        result = runner.invoke(
            app, ["ingest", str(approved_root), "--project", "demo", "--dry-run"]
        )
        assert result.exit_code == 1
        assert "No files found" in result.output

    def test_changes_nothing_on_disk(self, isolated_home: Path, approved_root: Path) -> None:
        write(approved_root / "guide.md")
        write(approved_root / ".env")
        home_before = snapshot(isolated_home)
        docs_before = snapshot(approved_root)

        runner.invoke(app, ["ingest", str(approved_root), "--project", "demo", "--dry-run"])

        assert snapshot(isolated_home) == home_before
        assert list(home_before) == ["config.toml"]
        assert snapshot(approved_root) == docs_before

    def test_opens_only_the_config_file(
        self, home_config: Path, approved_root: Path, opened_paths: list[str]
    ) -> None:
        write(approved_root / "guide.md")
        write(approved_root / ".env")
        write(approved_root / "app.exe")
        opened_paths.clear()

        result = runner.invoke(
            app, ["ingest", str(approved_root), "--project", "demo", "--dry-run"]
        )

        assert result.exit_code == 0
        assert str(home_config) in opened_paths
        assert [path for path in opened_paths if str(approved_root) in path] == []


@pytest.mark.usefixtures("home_config")
class TestShowChunks:
    def run(self, *args: str):
        return runner.invoke(app, ["ingest", *args, "--project", "demo", "--dry-run"])

    def test_shows_each_chunk_with_its_location_and_identifiers(self, approved_root: Path) -> None:
        guide = "# Guide\n\n## Retries\n\nRetryJob calls scheduleRetry().\n"
        write(approved_root / "guide.md", guide)

        result = self.run(str(approved_root), "--show-chunks")

        assert result.exit_code == 0
        assert "Accepted files were read" in result.output
        assert "No content was read" not in result.output
        assert "guide.md: 1 chunk(s)" in result.output
        assert "[1] lines 5-5" in result.output
        assert "section: Guide > Retries" in result.output
        assert "identifiers: retryjob, scheduleretry" in result.output
        assert "RetryJob calls scheduleRetry()." in result.output

    def test_without_models_token_counts_are_estimates(self, approved_root: Path) -> None:
        write(approved_root / "guide.md", "# Guide\n\nSome text.\n")
        result = self.run(str(approved_root), "--show-chunks")
        assert result.exit_code == 0
        assert "Token counts are estimates" in result.output
        assert "run: irisk-rag setup models" in result.output
        assert ", about " in result.output

    def test_text_file_has_no_heading(self, approved_root: Path) -> None:
        path = write(approved_root / "notes.txt", "Plain notes.\n")
        result = self.run(str(path), "--show-chunks")
        assert result.exit_code == 0
        assert "section: (no heading)" in result.output

    def test_long_previews_are_cut(self, approved_root: Path) -> None:
        path = write(approved_root / "notes.txt", "word " * 200)
        output = self.run(str(path), "--show-chunks").output
        assert "..." in output
        assert max(len(line) for line in output.splitlines()) < 200

    def test_a_bad_file_is_reported_and_the_others_continue(self, approved_root: Path) -> None:
        write(approved_root / "good.md", "Good text.\n")
        (approved_root / "bad.txt").write_bytes(b"caf\xe9 private words")
        write(approved_root / "blank.md", "---\n")
        write(approved_root / "spec.pdf", "not really a pdf")
        write(approved_root / "memo.docx", "not really a docx")

        result = self.run(str(approved_root), "--show-chunks")

        assert result.exit_code == 0
        assert "good.md: 1 chunk(s)" in result.output
        assert "Couldn't chunk (4):" in result.output
        assert "bad.txt: not valid UTF-8 text" in result.output
        assert "blank.md: no text found" in result.output
        assert "spec.pdf: not a readable PDF" in result.output
        assert "memo.docx: not a valid DOCX file" in result.output
        assert "private words" not in result.output

    def test_pdf_chunks_show_pages(self, approved_root: Path) -> None:
        (approved_root / "spec.pdf").write_bytes(
            build_pdf(
                [
                    [(16, "Retries"), GAP, (10, "RetryJob text on the first page of this file.")],
                    [(10, "More retry text on the second page of the same file.")],
                ]
            )
        )
        result = self.run(str(approved_root), "--show-chunks")
        assert result.exit_code == 0
        assert "spec.pdf: 1 chunk(s)" in result.output
        assert "[1] pages 1-2" in result.output
        assert "section: Retries" in result.output
        assert "identifiers: retryjob" in result.output

    def test_single_page_pdf_shows_one_page(self, approved_root: Path) -> None:
        (approved_root / "spec.pdf").write_bytes(build_pdf([[(10, "Only one page of text.")]]))
        assert "[1] page 1," in self.run(str(approved_root), "--show-chunks").output

    def test_docx_chunks_have_no_page_or_line_numbers(self, approved_root: Path) -> None:
        document = new_docx()
        document.add_heading("Limits", 1)
        document.add_paragraph("MAX_RETRY_COUNT is three.")
        (approved_root / "memo.docx").write_bytes(docx_bytes(document))
        result = self.run(str(approved_root), "--show-chunks")
        assert result.exit_code == 0
        assert "memo.docx: 1 chunk(s)" in result.output
        assert "[1] no page or line numbers" in result.output
        assert "section: Limits" in result.output
        assert "identifiers: max_retry_count" in result.output

    def test_warnings_are_shown(self, approved_root: Path) -> None:
        pages = [[(10, "Some real text.")], IMAGE_ONLY]
        (approved_root / "spec.pdf").write_bytes(build_pdf(pages))
        output = self.run(str(approved_root), "--show-chunks").output
        assert "Warning: 1 page(s) are images with no text" in output

    def test_scanned_and_encrypted_pdfs_are_reported(self, approved_root: Path) -> None:
        (approved_root / "scan.pdf").write_bytes(build_pdf([IMAGE_ONLY]))
        locked = build_pdf([[(10, "Hidden.")]], encrypted=True)
        (approved_root / "locked.pdf").write_bytes(locked)
        result = self.run(str(approved_root), "--show-chunks")
        assert result.exit_code == 1
        assert "scan.pdf: no extractable text" in result.output
        assert "locked.pdf: encrypted or password protected" in result.output

    def test_the_configured_time_limit_is_used(
        self, home_config: Path, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home_config.write_text(
            "[limits]\nparse_timeout_seconds = 7\n" + home_config.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        write(approved_root / "good.md", "Good text.\n")
        seen = []
        real = pipeline.parse_document

        def spy(document: object, timeout_seconds: int) -> object:
            seen.append(timeout_seconds)
            return real(document, timeout_seconds)

        monkeypatch.setattr(pipeline, "parse_document", spy)
        assert self.run(str(approved_root), "--show-chunks").exit_code == 0
        assert seen == [7]

    def test_exit_code_is_1_when_no_file_gives_chunks(self, approved_root: Path) -> None:
        path = approved_root / "bad.txt"
        path.write_bytes(b"caf\xe9")
        assert self.run(str(path), "--show-chunks").exit_code == 1

    def test_opens_accepted_files_only_and_writes_nothing(
        self, isolated_home: Path, approved_root: Path, opened_paths: list[str]
    ) -> None:
        good = write(approved_root / "good.md", "Good text.\n")
        write(approved_root / ".env", "SYNTHETIC=1\n")
        write(approved_root / "app.exe", "binary\n")
        before = snapshot(approved_root), snapshot(isolated_home)
        opened_paths.clear()

        result = self.run(str(approved_root), "--show-chunks")

        assert result.exit_code == 0
        assert [path for path in opened_paths if str(approved_root) in path] == [
            str(good.resolve())
        ]
        assert (snapshot(approved_root), snapshot(isolated_home)) == before

    def test_without_the_flag_no_document_is_opened_or_chunked(
        self, approved_root: Path, opened_paths: list[str]
    ) -> None:
        write(approved_root / "good.md", "Good text.\n")
        opened_paths.clear()
        result = self.run(str(approved_root))
        assert "chunk(s)" not in result.output
        assert [path for path in opened_paths if str(approved_root) in path] == []

    def test_still_needs_dry_run(self, approved_root: Path) -> None:
        result = runner.invoke(
            app, ["ingest", str(approved_root), "--project", "demo", "--show-chunks"]
        )
        assert result.exit_code == 2
        assert "--show-chunks works only with --dry-run." in result.output


@pytest.mark.usefixtures("home_config")
class TestRefusedInputs:
    def test_unknown_project(self, approved_root: Path) -> None:
        result = runner.invoke(
            app, ["ingest", str(approved_root), "--project", "other", "--dry-run"]
        )
        assert result.exit_code == 1
        assert "Unknown project 'other'" in result.output
        assert "Configured projects: demo" in result.output
        assert "Accepted" not in result.output

    def test_sharepoint_url_is_not_enabled_yet_and_is_not_echoed(self) -> None:
        url = "https://example.sharepoint.com/sites/Demo/a.docx?token=abc123"
        result = runner.invoke(app, ["ingest", url, "--project", "demo", "--dry-run"])
        assert result.exit_code == 1
        assert "isn't enabled yet" in result.output
        assert "abc123" not in result.output

    @pytest.mark.parametrize("url", ["file:///etc/passwd", "http://example.com/a.md"])
    def test_other_urls_are_unsupported(self, url: str) -> None:
        result = runner.invoke(app, ["ingest", url, "--project", "demo", "--dry-run"])
        assert result.exit_code == 1
        assert "Only local paths and allowlisted SharePoint" in result.output

    def test_project_is_required(self, approved_root: Path) -> None:
        result = runner.invoke(app, ["ingest", str(approved_root), "--dry-run"])
        assert result.exit_code == 2


class TestWithoutDryRun:
    @pytest.mark.parametrize("args", [["docs-folder"], ["--refresh"]])
    def test_with_the_service_stopped_it_explains_and_starts_nothing(
        self,
        home_config: Path,
        isolated_home: Path,
        approved_root: Path,
        opened_paths: list[str],
        monkeypatch: pytest.MonkeyPatch,
        args: list[str],
    ) -> None:
        def refuse(*_args: object, **_kwargs: object) -> None:
            raise AssertionError("a process was started")

        monkeypatch.setattr(qdrant_process, "_spawn", refuse)
        monkeypatch.setattr(subprocess, "Popen", refuse)
        write(approved_root / "guide.md")
        before = snapshot(isolated_home)
        opened_paths.clear()
        args = [str(approved_root) if arg == "docs-folder" else arg for arg in args]

        result = runner.invoke(app, ["ingest", *args, "--project", "demo"])

        assert result.exit_code == 1
        assert "The Qdrant service isn't running. Starting it takes: irisk-rag start" in (
            result.output
        )
        assert "Nothing was read or written." in result.output
        assert snapshot(isolated_home) == before
        assert [path for path in opened_paths if str(approved_root) in path] == []


class TestConfigProblems:
    def test_missing_config_explains_what_to_do(
        self, isolated_home: Path, approved_root: Path
    ) -> None:
        result = runner.invoke(
            app, ["ingest", str(approved_root), "--project", "demo", "--dry-run"]
        )
        assert result.exit_code == 1
        assert "No config file" in result.output
        assert not isolated_home.exists()

    def test_invalid_config_lists_the_problem(
        self, isolated_home: Path, approved_root: Path
    ) -> None:
        isolated_home.mkdir()
        (isolated_home / "config.toml").write_text("surprise = 1\n", encoding="utf-8")
        result = runner.invoke(
            app, ["ingest", str(approved_root), "--project", "demo", "--dry-run"]
        )
        assert result.exit_code == 1
        assert "surprise: unknown setting" in result.output


class TestOutputHelpers:
    def test_control_characters_are_replaced(self) -> None:
        assert _printable("evil\x1b[2Jname\n.md") == "evil?[2Jname?.md"

    def test_normal_names_are_unchanged(self) -> None:
        assert _printable("sub/café notes.md") == "sub/café notes.md"

    @pytest.mark.parametrize(
        ("size", "text"), [(5, "5 B"), (2048, "2.0 KB"), (3 * 1024 * 1024, "3.0 MB")]
    )
    def test_sizes(self, size: int, text: str) -> None:
        assert _format_size(size) == text
