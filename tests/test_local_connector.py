import hashlib
import os
import unicodedata
from datetime import UTC
from pathlib import Path

import pytest

from irisk_context_rag.connectors import local
from irisk_context_rag.connectors.base import SourceRefusedError
from irisk_context_rag.connectors.local import (
    REASON_EMPTY,
    REASON_EXCLUDED_FOLDER,
    REASON_FILE_TYPE,
    REASON_LINK,
    REASON_NOT_FOUND,
    REASON_NOT_REGULAR,
    REASON_OUTSIDE,
    REASON_SECRET_NAME,
    REASON_TOO_LARGE,
    LocalConnector,
)
from irisk_context_rag.models import Resolution
from tests.conftest import make_dir_link, make_file_link, make_scope

connector = LocalConnector()


def write(path: Path, content: str = "synthetic text") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def accepted_names(resolution: Resolution) -> list[str]:
    return [item.display_path for item in resolution.accepted]


def refusal_reasons(resolution: Resolution) -> dict[str, str]:
    return {refused.display_path: refused.reason for refused in resolution.refused}


def assert_refused(ref: Path | str, root: Path, reason: str) -> None:
    resolution = connector.resolve(str(ref), make_scope(root))
    assert resolution.accepted == ()
    assert [refused.reason for refused in resolution.refused] == [reason]


class TestCanHandle:
    @pytest.mark.parametrize(
        "ref",
        ["docs/a.md", "/abs/a.md", "~/a.md", "a.md", "C:\\docs\\a.md", "C:/docs/a.md", ".env"],
    )
    def test_accepts_paths(self, ref: str) -> None:
        assert connector.can_handle(ref)

    @pytest.mark.parametrize(
        "ref",
        [
            "https://example.sharepoint.com/a.md",
            "HTTPS://example.sharepoint.com/a.md",
            "http://example.com/a.md",
            "file:///etc/passwd",
            "file:/etc/passwd",
            "ftp://example.com/a.md",
            "  https://example.com/a.md",
        ],
    )
    def test_leaves_urls_to_other_connectors(self, ref: str) -> None:
        assert not connector.can_handle(ref)


class TestAcceptedFile:
    @pytest.mark.parametrize("name", ["a.md", "a.txt", "a.pdf", "a.docx", "UPPER.MD", "a.b.c.md"])
    def test_allowed_types(self, approved_root: Path, name: str) -> None:
        path = write(approved_root / name)
        assert accepted_names(connector.resolve(str(path), make_scope(approved_root))) == [name]

    def test_item_metadata(self, approved_root: Path) -> None:
        path = write(approved_root / "sub" / "Guide.MD", "12345")
        item = connector.resolve(str(path), make_scope(approved_root)).accepted[0]
        assert item.source_type == "local"
        assert item.display_path == "sub/Guide.MD"
        assert item.file_type == ".md"
        assert item.size_bytes == 5
        assert item.source_key == path.resolve().as_posix()
        assert item.modified_at.tzinfo == UTC

    def test_relative_path_uses_the_current_folder(
        self, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write(approved_root / "sub" / "a.md")
        monkeypatch.chdir(approved_root)
        resolution = connector.resolve("sub/a.md", make_scope(approved_root))
        assert accepted_names(resolution) == ["sub/a.md"]

    def test_tilde_path_is_expanded(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home = tmp_path / "user"
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("USERPROFILE", str(home))
        write(home / "docs" / "a.md")
        resolution = connector.resolve("~/docs/a.md", make_scope(home / "docs"))
        assert accepted_names(resolution) == ["a.md"]

    def test_two_roots_with_the_same_file_name_get_different_keys(self, tmp_path: Path) -> None:
        first = write(tmp_path / "one" / "README.md")
        second = write(tmp_path / "two" / "README.md")
        scope = make_scope(tmp_path / "one", tmp_path / "two")
        first_item = connector.resolve(str(first), scope).accepted[0]
        second_item = connector.resolve(str(second), scope).accepted[0]
        assert first_item.display_path == second_item.display_path == "README.md"
        assert first_item.source_key != second_item.source_key

    def test_overlapping_roots_use_the_most_specific_one(self, tmp_path: Path) -> None:
        path = write(tmp_path / "outer" / "inner" / "a.md")
        scope = make_scope(tmp_path / "outer", tmp_path / "outer" / "inner")
        assert accepted_names(connector.resolve(str(path), scope)) == ["a.md"]

    def test_decomposed_unicode_names_are_normalized(self, approved_root: Path) -> None:
        decomposed = unicodedata.normalize("NFD", "café.md")
        path = write(approved_root / decomposed)
        item = connector.resolve(str(path), make_scope(approved_root)).accepted[0]
        assert item.display_path == unicodedata.normalize("NFC", "café.md")
        assert unicodedata.is_normalized("NFC", item.source_key)

    def test_file_at_exactly_the_limit_is_accepted(self, approved_root: Path) -> None:
        path = write(approved_root / "a.md", "x" * 100)
        resolution = connector.resolve(str(path), make_scope(approved_root, max_file_bytes=100))
        assert accepted_names(resolution) == ["a.md"]


class TestRefusedFile:
    def test_outside_the_root(self, tmp_path: Path, approved_root: Path) -> None:
        assert_refused(write(tmp_path / "elsewhere" / "a.md"), approved_root, REASON_OUTSIDE)

    def test_sibling_folder_sharing_the_root_prefix(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        sibling = write(tmp_path / f"{approved_root.name}-private" / "a.md")
        assert_refused(sibling, approved_root, REASON_OUTSIDE)

    def test_missing_outside_gives_the_same_answer_as_existing_outside(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        assert_refused(tmp_path / "no-such-file.md", approved_root, REASON_OUTSIDE)

    @pytest.mark.parametrize("ref", ["{root}/../a.md", "{root}/sub/../a.md", "../a.md"])
    def test_parent_segments(self, approved_root: Path, ref: str) -> None:
        write(approved_root / "a.md")
        write(approved_root.parent / "a.md")
        (approved_root / "sub").mkdir()
        assert_refused(ref.format(root=approved_root), approved_root, "must not contain '..'")

    @pytest.mark.parametrize(
        "name",
        [
            ".env",
            ".env.local",
            ".ENV.md",
            ".env.txt",
            "secret.pem",
            "server.KEY",
            "id_rsa",
            "id_rsa.txt",
            "credentials",
            "credentials.md",
            "Credentials.TXT",
        ],
    )
    def test_names_that_commonly_hold_secrets(self, approved_root: Path, name: str) -> None:
        assert_refused(write(approved_root / name), approved_root, REASON_SECRET_NAME)

    @pytest.mark.parametrize(
        "name", ["a.exe", "a.md.exe", "Makefile", "App.java", "a.markdown", "a.doc"]
    )
    def test_wrong_extensions(self, approved_root: Path, name: str) -> None:
        assert_refused(write(approved_root / name), approved_root, REASON_FILE_TYPE)

    def test_extension_outside_a_narrowed_allowlist(self, approved_root: Path) -> None:
        path = write(approved_root / "a.pdf")
        scope = make_scope(approved_root, extensions=frozenset({".md"}))
        resolution = connector.resolve(str(path), scope)
        assert [refused.reason for refused in resolution.refused] == [REASON_FILE_TYPE]

    @pytest.mark.parametrize("folder", [".git", ".GIT", "sub/.git"])
    def test_inside_git_folder(self, approved_root: Path, folder: str) -> None:
        path = write(approved_root / folder / "notes.md")
        assert_refused(path, approved_root, REASON_EXCLUDED_FOLDER)

    def test_over_the_size_limit(self, approved_root: Path) -> None:
        path = write(approved_root / "a.md", "x" * 101)
        resolution = connector.resolve(str(path), make_scope(approved_root, max_file_bytes=100))
        assert [refused.reason for refused in resolution.refused] == [REASON_TOO_LARGE]

    def test_empty_file(self, approved_root: Path) -> None:
        assert_refused(write(approved_root / "a.md", ""), approved_root, REASON_EMPTY)

    def test_missing_inside_the_root(self, approved_root: Path) -> None:
        assert_refused(approved_root / "absent.md", approved_root, REASON_NOT_FOUND)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="named pipes need macOS or Linux")
    def test_named_pipe_is_refused_without_hanging(self, approved_root: Path) -> None:
        pipe = approved_root / "pipe.md"
        os.mkfifo(pipe)
        assert_refused(pipe, approved_root, REASON_NOT_REGULAR)

    @pytest.mark.parametrize("ref", ["", "   ", "bad\0name.md"])
    def test_invalid_references(self, approved_root: Path, ref: str) -> None:
        assert_refused(ref, approved_root, "not a valid path")


class TestLinks:
    def test_file_symlink_leading_outside_is_refused(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        secret = write(tmp_path / "elsewhere" / "secret.md")
        link = approved_root / "link.md"
        make_file_link(link, secret)
        assert_refused(link, approved_root, REASON_OUTSIDE)

    def test_file_symlink_staying_inside_uses_the_real_file(self, approved_root: Path) -> None:
        real = write(approved_root / "real.md")
        link = approved_root / "link.md"
        make_file_link(link, real)
        item = connector.resolve(str(link), make_scope(approved_root)).accepted[0]
        assert item.display_path == "real.md"

    def test_file_symlink_to_a_denied_name_is_refused(self, approved_root: Path) -> None:
        secret = write(approved_root / ".env")
        link = approved_root / "notes.md"
        make_file_link(link, secret)
        assert_refused(link, approved_root, REASON_SECRET_NAME)

    def test_path_through_a_linked_folder_leading_outside_is_refused(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        write(tmp_path / "elsewhere" / "secret.md")
        make_dir_link(approved_root / "linked", tmp_path / "elsewhere")
        assert_refused(approved_root / "linked" / "secret.md", approved_root, REASON_OUTSIDE)

    def test_linked_folder_itself_leading_outside_is_refused(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        write(tmp_path / "elsewhere" / "secret.md")
        make_dir_link(approved_root / "linked", tmp_path / "elsewhere")
        assert_refused(approved_root / "linked", approved_root, REASON_OUTSIDE)

    def test_root_reached_through_a_link_still_works(self, tmp_path: Path) -> None:
        real = tmp_path / "real-root"
        write(real / "a.md")
        make_dir_link(tmp_path / "root-link", real)
        scope = make_scope(tmp_path / "root-link")
        resolution = connector.resolve(str(tmp_path / "root-link" / "a.md"), scope)
        assert accepted_names(resolution) == ["a.md"]


class TestFolderWalk:
    def test_finds_files_recursively_in_sorted_order(self, approved_root: Path) -> None:
        write(approved_root / "b.md")
        write(approved_root / "a.txt")
        write(approved_root / "sub" / "deep" / "c.pdf")
        resolution = connector.resolve(str(approved_root), make_scope(approved_root))
        assert accepted_names(resolution) == ["a.txt", "b.md", "sub/deep/c.pdf"]
        assert resolution.refused == ()

    def test_subfolder_keeps_paths_relative_to_the_root(self, approved_root: Path) -> None:
        write(approved_root / "skip.md")
        write(approved_root / "sub" / "a.md")
        resolution = connector.resolve(str(approved_root / "sub"), make_scope(approved_root))
        assert accepted_names(resolution) == ["sub/a.md"]

    def test_reports_each_refused_file_with_a_reason(self, approved_root: Path) -> None:
        write(approved_root / "ok.md")
        write(approved_root / ".env")
        write(approved_root / "app.exe")
        write(approved_root / "blank.txt", "")
        write(approved_root / "big.md", "x" * 101)
        scope = make_scope(approved_root, max_file_bytes=100)
        resolution = connector.resolve(str(approved_root), scope)
        assert accepted_names(resolution) == ["ok.md"]
        assert refusal_reasons(resolution) == {
            ".env": REASON_SECRET_NAME,
            "app.exe": REASON_FILE_TYPE,
            "blank.txt": REASON_EMPTY,
            "big.md": REASON_TOO_LARGE,
        }

    def test_git_folder_is_reported_once_and_not_entered(self, approved_root: Path) -> None:
        write(approved_root / ".git" / "one.md")
        write(approved_root / ".git" / "sub" / "two.md")
        write(approved_root / "sub" / ".GIT" / "three.md")
        resolution = connector.resolve(str(approved_root), make_scope(approved_root))
        assert resolution.accepted == ()
        assert refusal_reasons(resolution) == {
            ".git": REASON_EXCLUDED_FOLDER,
            "sub/.GIT": REASON_EXCLUDED_FOLDER,
        }

    def test_linked_folder_is_not_followed(self, tmp_path: Path, approved_root: Path) -> None:
        write(tmp_path / "elsewhere" / "secret.md")
        write(approved_root / "ok.md")
        make_dir_link(approved_root / "linked", tmp_path / "elsewhere")
        resolution = connector.resolve(str(approved_root), make_scope(approved_root))
        assert accepted_names(resolution) == ["ok.md"]
        assert refusal_reasons(resolution) == {"linked": REASON_LINK}

    def test_linked_folder_inside_the_root_is_not_followed_either(
        self, approved_root: Path
    ) -> None:
        write(approved_root / "real" / "a.md")
        make_dir_link(approved_root / "linked", approved_root / "real")
        resolution = connector.resolve(str(approved_root), make_scope(approved_root))
        assert accepted_names(resolution) == ["real/a.md"]

    def test_file_symlink_is_not_followed(self, tmp_path: Path, approved_root: Path) -> None:
        secret = write(tmp_path / "elsewhere" / "secret.md")
        make_file_link(approved_root / "link.md", secret)
        resolution = connector.resolve(str(approved_root), make_scope(approved_root))
        assert resolution.accepted == ()
        assert refusal_reasons(resolution) == {"link.md": REASON_LINK}

    def test_file_reported_as_a_link_is_refused_in_a_walk(
        self, approved_root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Runs on any machine, including one that can't create file symlinks."""
        write(approved_root / "pretend-link.md")
        write(approved_root / "ok.md")
        real_is_link = local._is_link
        monkeypatch.setattr(
            local, "_is_link", lambda path: path.name == "pretend-link.md" or real_is_link(path)
        )
        resolution = connector.resolve(str(approved_root), make_scope(approved_root))
        assert accepted_names(resolution) == ["ok.md"]
        assert refusal_reasons(resolution) == {"pretend-link.md": REASON_LINK}

    def test_parent_of_the_root_is_refused(self, approved_root: Path) -> None:
        write(approved_root / "a.md")
        assert_refused(approved_root.parent, approved_root, REASON_OUTSIDE)

    def test_empty_folder_gives_an_empty_result(self, approved_root: Path) -> None:
        assert connector.resolve(str(approved_root), make_scope(approved_root)) == Resolution()


class TestApprovalNeverOpensFiles:
    def test_spy_detects_opening_a_file(self, approved_root: Path, opened_paths: list[str]) -> None:
        """Guards the tests below: reading a file through each route must be recorded."""
        path = approved_root / "a.md"
        path.write_text("x", encoding="utf-8")
        path.read_bytes()
        with open(path, "rb"):
            pass
        os.close(os.open(path, os.O_RDONLY))
        assert len(opened_paths) == 4

    def test_folder_walk_opens_nothing(self, approved_root: Path, opened_paths: list[str]) -> None:
        write(approved_root / "ok.md")
        write(approved_root / ".env")
        write(approved_root / "app.exe")
        write(approved_root / ".git" / "config.md")
        opened_paths.clear()
        resolution = connector.resolve(str(approved_root), make_scope(approved_root))
        assert accepted_names(resolution) == ["ok.md"]
        assert opened_paths == []

    @pytest.mark.parametrize("name", [".env", "app.exe", "ok.md"])
    def test_single_file_opens_nothing(
        self, approved_root: Path, opened_paths: list[str], name: str
    ) -> None:
        path = write(approved_root / name)
        opened_paths.clear()
        connector.resolve(str(path), make_scope(approved_root))
        assert opened_paths == []


class TestFetch:
    def approved_item(self, path: Path, root: Path):
        return connector.resolve(str(path), make_scope(root)).accepted[0]

    def test_returns_bytes_and_hash(self, approved_root: Path) -> None:
        path = approved_root / "a.md"
        path.write_bytes(b"line one\r\nline two\n")
        item = self.approved_item(path, approved_root)
        document = connector.fetch(item, make_scope(approved_root))
        assert document.content == b"line one\r\nline two\n"
        assert document.sha256 == hashlib.sha256(b"line one\r\nline two\n").hexdigest()
        assert document.item.display_path == "a.md"

    def test_opens_only_the_approved_file(
        self, approved_root: Path, opened_paths: list[str]
    ) -> None:
        path = write(approved_root / "a.md")
        write(approved_root / "b.md")
        item = self.approved_item(path, approved_root)
        opened_paths.clear()
        connector.fetch(item, make_scope(approved_root))
        assert opened_paths == [str(path.resolve())]

    def test_reads_a_decomposed_unicode_name(self, approved_root: Path) -> None:
        path = write(approved_root / unicodedata.normalize("NFD", "café.md"), "bonjour")
        item = self.approved_item(path, approved_root)
        document = connector.fetch(item, make_scope(approved_root))
        assert document.content == b"bonjour"

    def test_refuses_when_the_scope_no_longer_approves_it(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        item = self.approved_item(write(approved_root / "a.md"), approved_root)
        with pytest.raises(SourceRefusedError, match="outside"):
            connector.fetch(item, make_scope(tmp_path / "other-root"))

    def test_refuses_a_forged_item_outside_the_root(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        item = self.approved_item(write(approved_root / "a.md"), approved_root)
        secret = write(tmp_path / "elsewhere" / "secret.md")
        forged = type(item)(**{**item.__dict__, "locator": str(secret)})
        with pytest.raises(SourceRefusedError, match="outside"):
            connector.fetch(forged, make_scope(approved_root))

    def test_refuses_a_forged_item_with_a_denied_name(self, approved_root: Path) -> None:
        item = self.approved_item(write(approved_root / "a.md"), approved_root)
        secret = write(approved_root / ".env")
        forged = type(item)(**{**item.__dict__, "locator": str(secret)})
        with pytest.raises(SourceRefusedError, match="secrets"):
            connector.fetch(forged, make_scope(approved_root))

    def test_refuses_a_file_deleted_after_approval(self, approved_root: Path) -> None:
        path = write(approved_root / "a.md")
        item = self.approved_item(path, approved_root)
        path.unlink()
        with pytest.raises(SourceRefusedError, match="not found"):
            connector.fetch(item, make_scope(approved_root))

    def test_refuses_a_file_that_grew_past_the_limit(self, approved_root: Path) -> None:
        path = write(approved_root / "a.md", "small")
        scope = make_scope(approved_root, max_file_bytes=10)
        item = connector.resolve(str(path), scope).accepted[0]
        path.write_text("x" * 11, encoding="utf-8")
        with pytest.raises(SourceRefusedError, match="size limit"):
            connector.fetch(item, scope)

    def test_size_limit_holds_even_if_a_file_grows_while_being_read(
        self, approved_root: Path
    ) -> None:
        path = write(approved_root / "a.md", "x" * 11)
        with pytest.raises(SourceRefusedError, match="size limit"):
            local._read_capped(path, 10)

    def test_refuses_a_file_swapped_for_a_symlink_after_approval(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        path = write(approved_root / "a.md")
        item = self.approved_item(path, approved_root)
        secret = write(tmp_path / "elsewhere" / "secret.md")
        path.unlink()
        make_file_link(path, secret)
        with pytest.raises(SourceRefusedError, match="outside"):
            connector.fetch(item, make_scope(approved_root))

    def test_read_itself_refuses_a_last_moment_symlink(
        self, tmp_path: Path, approved_root: Path
    ) -> None:
        if not getattr(os, "O_NOFOLLOW", 0):
            pytest.skip("this operating system has no O_NOFOLLOW, so this runs on the Mac")
        secret = write(tmp_path / "elsewhere" / "secret.md")
        link = approved_root / "link.md"
        make_file_link(link, secret)
        with pytest.raises(SourceRefusedError, match="can't be read"):
            local._read_capped(link, 1024)
