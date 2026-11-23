"""Measure search quality on a project's own questions (M9). Read-only, like search.

The questions live in the home folder, never in the repo: <home>/eval/<project>.toml. Each lists the
documents that answer it, as search shows their paths, and a folder counts for every document in
it. A question with nothing expected is one the documents don't answer. Its top result shows how
similar an irrelevant chunk can look, which is what a similarity cut-off would have to reject.
"""

import math
import statistics
import time
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from irisk_context_rag.index import schema
from irisk_context_rag.retrieval.overlap import near_identical, word_runs
from irisk_context_rag.retrieval.search import (
    MAX_QUERY_CHARS,
    QueryEmbedder,
    SearchInputError,
    SearchTarget,
    normalize_path_prefix,
    search,
)

EVAL_DIR_NAME = "eval"
RANKS_CHECKED = 10  # Mean reciprocal rank looks this far down.
HIT_AT = 5


class EvaluationError(Exception):
    """The question file can't be used. `problems` lists each issue."""

    def __init__(self, message: str, problems: list[str] | None = None) -> None:
        super().__init__(message)
        self.problems = problems or []


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    text: Annotated[str, Field(min_length=1, max_length=MAX_QUERY_CHARS)]
    expect: list[str] = []

    @field_validator("text")
    @classmethod
    def _has_words(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be empty")
        return value

    @field_validator("expect")
    @classmethod
    def _paths(cls, values: list[str]) -> list[str]:
        try:
            return [normalize_path_prefix(value) for value in values]
        except SearchInputError:
            raise ValueError("each entry must be a path as search shows it, without '..'") from None


class _QuestionFile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    query: Annotated[list[Question], Field(min_length=1, max_length=1000)]


def questions_path(home: Path, project_id: str) -> Path:
    return home / EVAL_DIR_NAME / f"{project_id}.toml"


def load_questions(path: Path) -> list[Question]:
    try:
        with path.open("rb") as file:
            data = tomllib.load(file)
    except FileNotFoundError:
        raise EvaluationError(f"No questions at {path}") from None
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise EvaluationError(f"Can't read {path}: {exc}") from None
    try:
        return list(_QuestionFile.model_validate(data).query)
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in error['loc'])}: "
            f"{'unknown setting' if error['type'] == 'extra_forbidden' else error['msg']}"
            for error in exc.errors(include_input=False)
        ]
        raise EvaluationError(f"The questions in {path} can't be used", problems) from None


@dataclass(frozen=True)
class QuestionResult:
    number: int
    answerable: bool
    rank: int | None  # Of the first expected document, counting from 1, within RANKS_CHECKED.
    paths: tuple[str, ...]  # The results' paths, in rank order.
    top_similarity: float | None  # Dense similarity of the top result to the question.
    relevant_similarity: float | None  # Dense similarity of the first expected result.
    near_duplicates: int  # Results in the top HIT_AT that nearly repeat a higher one.
    seconds: float
    # Of the first result listing an expected document among its copies (D28), when no result
    # at or above it shows one. That result's text nearly repeats the expected document's.
    copy_rank: int | None = None


def is_expected(path: str, expect: Sequence[str]) -> bool:
    return any(path == item or path.startswith(f"{item}/") for item in expect)


def unmatched_expectations(
    questions: Sequence[Question], indexed_paths: Sequence[str]
) -> list[tuple[int, str]]:
    """Each question number and `expect` entry that matches no indexed document. Paths must match
    exactly, so a typo or a renamed file would otherwise never match, without a word (M9)."""
    return [
        (number, item)
        for number, question in enumerate(questions, start=1)
        for item in question.expect
        if not any(is_expected(path, [item]) for path in indexed_paths)
    ]


def near_duplicates(texts: Sequence[str]) -> int:
    """Count texts that share most of their three-word runs with an earlier text."""
    seen: list[frozenset[tuple[str, ...]]] = []
    count = 0
    for text in texts:
        runs = word_runs(text)
        if any(near_identical(runs, earlier) for earlier in seen):
            count += 1
        seen.append(runs)
    return count


def _cosine(first: Sequence[float], second: Sequence[float]) -> float:
    dot = sum(a * b for a, b in zip(first, second, strict=True))
    norms = math.sqrt(sum(a * a for a in first)) * math.sqrt(sum(b * b for b in second))
    return dot / norms if norms else 0.0


def _similarities(
    target: SearchTarget, query_vector: Sequence[float], chunk_ids: Sequence[str]
) -> dict[str, float]:
    if not chunk_ids:
        return {}
    points = target.client.retrieve(
        target.collection, ids=list(chunk_ids), with_vectors=[schema.DENSE_VECTOR]
    )
    similarities = {}
    for point in points:
        vector: Any = point.vector
        if isinstance(vector, dict) and schema.DENSE_VECTOR in vector:
            similarities[str(point.id)] = _cosine(query_vector, vector[schema.DENSE_VECTOR])
    return similarities


def evaluate(
    target: SearchTarget, embedder: QueryEmbedder, project_id: str, questions: Sequence[Question]
) -> list[QuestionResult]:
    """Search each question as an agent would, and measure where its documents rank."""
    results = []
    for number, question in enumerate(questions, start=1):
        start = time.perf_counter()
        evidence = search(target, embedder, project_id, question.text, top_k=RANKS_CHECKED)
        seconds = time.perf_counter() - start
        found = evidence.results
        paths = tuple(result.source.path for result in found)
        rank = next(
            (index for index, path in enumerate(paths, 1) if is_expected(path, question.expect)),
            None,
        )
        copy_rank = next(
            (
                index
                for index, result in enumerate(found[: rank - 1 if rank else None], 1)
                if any(is_expected(copy.source.path, question.expect) for copy in result.also_in)
            ),
            None,
        )
        query_vector = embedder.embed_query(question.text).dense
        similarity = _similarities(target, query_vector, [result.chunk_id for result in found])
        results.append(
            QuestionResult(
                number=number,
                answerable=bool(question.expect),
                rank=rank,
                paths=paths,
                top_similarity=similarity.get(found[0].chunk_id) if found else None,
                relevant_similarity=similarity.get(found[rank - 1].chunk_id) if rank else None,
                near_duplicates=near_duplicates([result.text for result in found[:HIT_AT]]),
                seconds=seconds,
                copy_rank=copy_rank,
            )
        )
    return results


@dataclass(frozen=True)
class Spread:
    lowest: float
    median: float
    highest: float


def _spread(values: Sequence[float | None]) -> Spread | None:
    present = [value for value in values if value is not None]
    if not present:
        return None
    return Spread(min(present), statistics.median(present), max(present))


@dataclass(frozen=True)
class Summary:
    questions: int
    answerable: int
    hits_at_1: int
    hits_at_5: int
    mean_reciprocal_rank: float
    near_duplicates: int
    questions_with_near_duplicates: int
    relevant_similarity: Spread | None  # Of the first expected result, where one was found.
    wrong_top_similarity: Spread | None  # Of the top result when it wasn't an expected one.
    unanswerable_top_similarity: Spread | None  # Of the top result of questions with no answer.
    search_ms: Spread


def summarize(results: Sequence[QuestionResult]) -> Summary:
    answerable = [result for result in results if result.answerable]
    ranks = [result.rank for result in answerable]
    return Summary(
        questions=len(results),
        answerable=len(answerable),
        hits_at_1=sum(1 for rank in ranks if rank == 1),
        hits_at_5=sum(1 for rank in ranks if rank is not None and rank <= HIT_AT),
        mean_reciprocal_rank=(
            sum(1 / rank for rank in ranks if rank is not None) / len(ranks) if ranks else 0.0
        ),
        near_duplicates=sum(result.near_duplicates for result in results),
        questions_with_near_duplicates=sum(1 for result in results if result.near_duplicates),
        relevant_similarity=_spread([result.relevant_similarity for result in answerable]),
        wrong_top_similarity=_spread(
            [result.top_similarity for result in answerable if result.rank != 1]
        ),
        unanswerable_top_similarity=_spread(
            [result.top_similarity for result in results if not result.answerable]
        ),
        search_ms=_spread([result.seconds * 1000 for result in results]) or Spread(0, 0, 0),
    )
