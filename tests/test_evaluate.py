"""`irisk-rag evaluate`: search quality on Gino's own questions, kept in the home folder.

Offline tests use an in-memory Qdrant with the stand-in embedder. The last test uses the real
models: uv run pytest -m models
"""

import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from irisk_context_rag import cli
from irisk_context_rag.cli import app
from irisk_context_rag.index import schema
from irisk_context_rag.index.writer import IndexWriter
from irisk_context_rag.ingest import pipeline
from irisk_context_rag.retrieval.evaluate import (
    EvaluationError,
    Question,
    QuestionResult,
    Spread,
    evaluate,
    is_expected,
    load_questions,
    near_duplicates,
    questions_path,
    summarize,
    unmatched_expectations,
)
from irisk_context_rag.service.qdrant_process import ServiceNotRunningError
from tests.conftest import DEFAULT_MODELS, REPO_ROOT
from tests.index_helpers import FAKE_DIMENSIONS, FakeEmbedder, memory_client, write
from tests.test_pipeline import parse_in_process
from tests.test_search import TARGET_TEXT, Index

runner = CliRunner()
COLLECTION = schema.collection_name(DEFAULT_MODELS)


def question_file(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class TestQuestionFile:
    def test_the_example_in_the_repo_is_valid(self) -> None:
        questions = load_questions(REPO_ROOT / "eval.example.toml")
        assert len(questions) == 4
        assert questions[1].expect == ["architecture/payments.md", "decisions/retries"]
        assert questions[3].expect == []

    def test_lives_in_the_home_folder(self, tmp_path: Path) -> None:
        assert questions_path(tmp_path, "demo") == tmp_path / "eval" / "demo.toml"

    def test_expected_paths_are_normalized(self, tmp_path: Path) -> None:
        path = question_file(
            tmp_path / "q.toml", '[[query]]\ntext = "q"\nexpect = ["./docs/", "a\\\\b.md"]\n'
        )
        assert load_questions(path)[0].expect == ["docs", "a/b.md"]

    def test_a_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(EvaluationError, match="No questions at"):
            load_questions(tmp_path / "missing.toml")

    @pytest.mark.parametrize(
        ("text", "problem"),
        [
            ('[[query]]\ntext = ""\n', "query.0.text"),
            ('[[query]]\ntext = "  "\n', "must not be empty"),
            ('[[query]]\ntext = "q"\nexpected = ["a"]\n', "query.0.expected: unknown setting"),
            ('[[query]]\ntext = "q"\nexpect = ["../secret"]\n', "without '..'"),
            ('[[query]]\ntext = "q"\nexpect = "a.md"\n', "query.0.expect"),
            ("title = 'no questions'\n", "query"),
            (f'[[query]]\ntext = "{"a" * 2001}"\n', "query.0.text"),
        ],
    )
    def test_problems_are_listed(self, tmp_path: Path, text: str, problem: str) -> None:
        with pytest.raises(EvaluationError) as error:
            load_questions(question_file(tmp_path / "q.toml", text))
        assert any(problem in item for item in error.value.problems)

    def test_invalid_toml(self, tmp_path: Path) -> None:
        with pytest.raises(EvaluationError, match="Can't read"):
            load_questions(question_file(tmp_path / "q.toml", "[[query]\n"))


class TestMeasures:
    @pytest.mark.parametrize(
        ("path", "expected"),
        [
            ("docs/a.md", True),
            ("docs/sub/b.md", True),
            ("docsets/a.md", False),
            ("other.md", False),
        ],
    )
    def test_a_folder_counts_for_every_document_in_it(self, path: str, expected: bool) -> None:
        assert is_expected(path, ["docs", "other.txt"]) is expected

    def test_near_duplicates(self) -> None:
        """An older version of a chunk, with one word changed in about 60, counts. A chunk that
        only shares a sentence with another doesn't."""
        text = " ".join(
            f"Step {n}: the payment retry job runs at night and tries the failed card again."
            for n in range(1, 5)
        )
        older = text.replace("Step 3", "Stage 3")
        shares_a_sentence = "Step 1: the payment retry job runs at night. Holidays are long."
        assert near_duplicates([text, older]) == 1
        assert near_duplicates([text, shares_a_sentence]) == 0
        assert near_duplicates([text, shares_a_sentence, older, text]) == 2

    def test_unmatched_expectations(self) -> None:
        indexed = ["docs/a.md", "docs/sub/b.md", "guide-v2.md"]
        questions = [
            Question(text="one", expect=["docs/a.md", "docs/sub", "guide v2.md"]),
            Question(text="two", expect=[]),
            Question(text="three", expect=["docs", "doc", "docs/a"]),
        ]
        assert unmatched_expectations(questions, indexed) == [
            (1, "guide v2.md"),
            (3, "doc"),
            (3, "docs/a"),
        ]
        assert unmatched_expectations(questions[:1], []) == [
            (1, "docs/a.md"),
            (1, "docs/sub"),
            (1, "guide v2.md"),
        ]

    def test_summary_numbers(self) -> None:
        def result(number: int, rank: int | None, answerable: bool = True, **kw: Any) -> Any:
            return QuestionResult(
                number=number, answerable=answerable, rank=rank, paths=("a.md",),
                top_similarity=kw.get("top", 0.5), relevant_similarity=kw.get("relevant"),
                near_duplicates=kw.get("dups", 0), seconds=kw.get("seconds", 0.01),
            )  # fmt: skip

        summary = summarize(
            [
                result(1, 1, relevant=0.8, top=0.8, dups=2),
                result(2, 3, relevant=0.6, top=0.7),
                result(3, None, top=0.65),
                result(5, 5, relevant=0.55, top=0.9),
                result(6, 6, relevant=0.5, top=0.9),
                result(4, None, answerable=False, top=0.4, seconds=0.03),
            ]
        )
        assert (summary.questions, summary.answerable) == (6, 5)
        assert (summary.hits_at_1, summary.hits_at_5) == (1, 3)  # Rank 5 counts; rank 6 doesn't.
        assert summary.mean_reciprocal_rank == pytest.approx((1 + 1 / 3 + 1 / 5 + 1 / 6) / 5)
        assert (summary.near_duplicates, summary.questions_with_near_duplicates) == (2, 1)
        assert summary.relevant_similarity == Spread(0.5, 0.575, 0.8)
        assert summary.wrong_top_similarity == Spread(0.65, 0.8, 0.9)
        assert summary.unanswerable_top_similarity == Spread(0.4, 0.4, 0.4)
        assert summary.search_ms.highest == pytest.approx(30)

    def test_with_no_answerable_questions(self) -> None:
        summary = summarize([QuestionResult(1, False, None, (), None, None, 0, 0.01)])
        assert (summary.answerable, summary.mean_reciprocal_rank) == (0, 0.0)
        assert summary.relevant_similarity is None


@pytest.fixture
def indexed(
    monkeypatch: pytest.MonkeyPatch,
    isolated_home: Path,
    valid_config_text: str,
    approved_root: Path,
) -> Index:
    isolated_home.mkdir()
    (isolated_home / "config.toml").write_text(valid_config_text, encoding="utf-8")
    monkeypatch.setattr(pipeline, "parse_document", parse_in_process)
    client = memory_client()
    IndexWriter(client).ensure_collection(COLLECTION, DEFAULT_MODELS, FAKE_DIMENSIONS)
    index = Index(approved_root, isolated_home / "state", client, FakeEmbedder())
    write(approved_root / "payments.md", f"# Payments\n\n## Retries\n\n{TARGET_TEXT}\n")
    old = write(
        approved_root / "old" / "payments-v1.md", f"# Payments\n\n## Retries\n\n{TARGET_TEXT}\n"
    )
    os.utime(old, (1_700_000_000, 1_700_000_000))  # Older than payments.md, so merged into it.
    write(approved_root / "notes" / "holidays.txt", "The office closes over the new year.\n")
    index.add()
    monkeypatch.setattr(client, "close", lambda: None)
    monkeypatch.setattr(cli, "open_reader", lambda _paths: client)
    monkeypatch.setattr(cli, "load_embedder", lambda _folder, _models: index.embedder)
    return index


QUESTIONS = """
[[query]]
text = "RetryJob"
expect = ["payments.md"]

[[query]]
text = "RetryJob ERR-4012"
expect = ["notes"]

[[query]]
text = "zeppelin hangar"
expect = []
"""


class TestEvaluate:
    def test_ranks_similarities_and_duplicates(self, indexed: Index) -> None:
        path = question_file(indexed.root.parent / "q.toml", QUESTIONS)
        results = evaluate(indexed.target(), indexed.embedder, "demo", load_questions(path))
        first, second, third = results
        assert first.paths == ("payments.md", "notes/holidays.txt")  # The old version merged.
        assert (first.rank, first.copy_rank, first.near_duplicates) == (1, None, 0)
        assert second.rank == second.paths.index("notes/holidays.txt") + 1
        assert second.rank > 1  # The identifiers lift the payments chunks above it.
        assert second.relevant_similarity != second.top_similarity
        assert third.answerable is False and third.rank is None
        for result in results:
            assert result.top_similarity is not None and -1 <= result.top_similarity <= 1
        assert first.relevant_similarity is not None

    def test_the_command_prints_each_question_and_a_summary(self, indexed: Index) -> None:
        question_file(indexed.state.parent / "eval" / "demo.toml", QUESTIONS)
        result = runner.invoke(app, ["evaluate", "--project", "demo"])
        assert result.exit_code == 0, result.output
        output = result.output
        assert "Evaluating project 'demo' with BAAI/bge-small-en-v1.5, 3 question(s)" in output
        assert "  Q1   rank " in output
        assert "  Q3   no answer expected: top result " in output
        summary = output.split("Summary.")[1]
        assert "questions: 3, 2 with an expected answer" in summary
        assert "hit rate at 1: " in summary and "hit rate at 5: " in summary
        assert "mean reciprocal rank, top 10: " in summary
        assert "near-duplicates in the top 5: " in summary
        assert "index: 3 document(s), 3 chunk(s)" in summary
        for private in ("RetryJob", "payments", "holidays", "zeppelin", "office"):
            assert private not in summary

    def test_an_expected_document_merged_into_a_newer_copy_is_noted(self, indexed: Index) -> None:
        """Its text nearly repeats the copy shown, so the question may need both paths listed."""
        path = question_file(
            indexed.root.parent / "q.toml",
            '[[query]]\ntext = "RetryJob"\nexpect = ["old/payments-v1.md"]\n'
            '[[query]]\ntext = "RetryJob"\nexpect = ["old", "notes"]\n',
        )
        only_old, either = evaluate(
            indexed.target(), indexed.embedder, "demo", load_questions(path)
        )
        assert (only_old.rank, only_old.copy_rank) == (None, 1)
        assert (either.rank, either.copy_rank) == (2, 1)
        question_file(indexed.state.parent / "eval" / "demo.toml", path.read_text("utf-8"))
        output = runner.invoke(app, ["evaluate", "--project", "demo"]).output
        assert (
            "  Q1   not in the top 10: top result payments.md, similarity "
        ) in output and "; rank 1 lists an expected document as a copy\n" in output
        assert "  Q2   rank 2   similarity " in output

    def test_a_shown_expected_document_needs_no_note(self, indexed: Index) -> None:
        path = question_file(
            indexed.root.parent / "q.toml",
            '[[query]]\ntext = "RetryJob"\nexpect = ["payments.md", "old/payments-v1.md"]\n',
        )
        (result,) = evaluate(indexed.target(), indexed.embedder, "demo", load_questions(path))
        assert (result.rank, result.copy_rank) == (1, None)

    def test_an_expected_path_matching_no_document_is_warned_about(self, indexed: Index) -> None:
        question_file(
            indexed.state.parent / "eval" / "demo.toml",
            '[[query]]\ntext = "RetryJob"\nexpect = ["payments.md"]\n'
            '[[query]]\ntext = "office"\nexpect = ["notes", "payments v2.md"]\n',
        )
        result = runner.invoke(app, ["evaluate", "--project", "demo"])
        assert result.exit_code == 0, result.output
        assert (
            '  Q2   warning: expect "payments v2.md" matches no indexed document. '
            "Compare it with: irisk-rag sources list --project demo\n"
        ) in result.output
        assert result.output.count("warning:") == 1
        assert result.output.index("warning:") < result.output.index("  Q1   rank ")

    def test_another_question_file(self, indexed: Index) -> None:
        path = question_file(indexed.root.parent / "elsewhere.toml", QUESTIONS)
        result = runner.invoke(app, ["evaluate", "--project", "demo", "--questions", str(path)])
        assert result.exit_code == 0, result.output

    def test_no_question_file_says_where_to_put_one(self, indexed: Index) -> None:
        result = runner.invoke(app, ["evaluate", "--project", "demo"])
        assert result.exit_code == 1
        assert "No questions at" in result.output
        assert "Copy eval.example.toml from the repo to that path" in result.output

    def test_bad_questions_are_listed(self, indexed: Index) -> None:
        question_file(indexed.state.parent / "eval" / "demo.toml", '[[query]]\ntext = ""\n')
        result = runner.invoke(app, ["evaluate", "--project", "demo"])
        assert result.exit_code == 1
        assert "can't be used" in result.output
        assert "  - query.0.text" in result.output

    def test_the_service_must_be_running(
        self, indexed: Index, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        question_file(indexed.state.parent / "eval" / "demo.toml", QUESTIONS)

        def stopped(_paths: object) -> None:
            raise ServiceNotRunningError()

        monkeypatch.setattr(cli, "open_reader", stopped)
        result = runner.invoke(app, ["evaluate", "--project", "demo"])
        assert result.exit_code == 1
        assert "isn't running" in result.output


@pytest.mark.models
def test_with_the_real_models_answers_rank_first_and_look_more_similar(
    tmp_path: Path, approved_root: Path, ready_models: Path
) -> None:
    from irisk_context_rag.embedding.embedder import load_embedder
    from tests.test_search_models import TOPICS, build

    embedder = load_embedder(ready_models, DEFAULT_MODELS)
    target = build(approved_root, tmp_path / "state", embedder, TOPICS)
    path = question_file(
        tmp_path / "q.toml",
        '[[query]]\ntext = "how often do we try a declined card again"\nexpect = ["payments.md"]\n'
        '[[query]]\ntext = "when is the office shut for the holidays"\nexpect = ["holidays.md"]\n'
        '[[query]]\ntext = "what colour is the company logo"\nexpect = []\n',
    )
    summary = summarize(evaluate(target, embedder, "demo", load_questions(path)))
    assert (summary.hits_at_1, summary.mean_reciprocal_rank) == (2, 1.0)
    assert summary.relevant_similarity is not None
    assert summary.unanswerable_top_similarity is not None
    assert summary.relevant_similarity.lowest > summary.unanswerable_top_similarity.highest
