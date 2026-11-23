"""Search quality with the real embedding models, against an in-memory Qdrant. Run with:
uv run pytest -m models
"""

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from irisk_context_rag.connectors.local import LocalConnector
from irisk_context_rag.embedding.embedder import Embedder, load_embedder
from irisk_context_rag.index import schema
from irisk_context_rag.index.manifest import open_manifest
from irisk_context_rag.index.writer import IndexWriter
from irisk_context_rag.ingest.pipeline import IndexTarget, run_ingest
from irisk_context_rag.retrieval.search import SearchTarget, project_filter, search
from tests.conftest import DEFAULT_MODELS, make_scope
from tests.index_helpers import memory_client, write

pytestmark = pytest.mark.models
COLLECTION = schema.collection_name(DEFAULT_MODELS)

TOPICS = {
    "payments.md": "# Payments\n\nA failed card payment is attempted again every night, "
    "up to three times, before the customer is told.\n",
    "holidays.md": "# Holidays\n\nThe office closes between Christmas and the new year, "
    "and staff take the days as leave.\n",
    "backups.md": "# Backups\n\nThe database is copied to cold storage every Sunday, "
    "and copies are kept for ninety days.\n",
    "onboarding.md": "# Onboarding\n\nNew starters get a laptop on their first day "
    "and meet their buddy in the first week.\n",
}

# Twenty chunks about retrying payments, none naming the class, and one about something else
# that does. Meaning alone ranks the twenty first; the exact name has to lift the other one.
DISTRACTORS = [
    f"# Retries {n}\n\nWhen a card payment fails overnight, the retry is scheduled "
    f"for the next batch window, attempt {n} of the retry policy for failed payments.\n"
    for n in range(1, 21)
]
NAMED = "# Calendar\n\nThe holiday calendar loader is started by PaymentRetryScheduler.\n"
QUERY = "How are failed card payments retried overnight by PaymentRetryScheduler?"


@pytest.fixture(scope="module")
def embedder(ready_models: Path) -> Embedder:
    return load_embedder(ready_models, DEFAULT_MODELS)


def build(root: Path, state: Path, embedder: Embedder, files: dict[str, str]) -> SearchTarget:
    for name, text in files.items():
        write(root / name, text)
    client = memory_client()
    IndexWriter(client).ensure_collection(COLLECTION, DEFAULT_MODELS, embedder.dimensions)
    manifest = open_manifest(state)
    scope = make_scope(root)
    try:
        target = IndexTarget(
            IndexWriter(client), manifest, COLLECTION, DEFAULT_MODELS, embedder, 60
        )
        connector = LocalConnector()
        accepted = connector.resolve(str(root), scope).accepted
        run_ingest(accepted, connector, scope, target, (), None, list().append)
    finally:
        manifest.close()
    return SearchTarget(client, COLLECTION, DEFAULT_MODELS.dense, len(files))


def dense_only(target: SearchTarget, embedder: Embedder, query: str, limit: int) -> list[Any]:
    vector = list(embedder.embed_query(query).dense)
    return target.client.query_points(
        COLLECTION,
        query=vector,
        using=schema.DENSE_VECTOR,
        query_filter=project_filter("demo"),
        limit=limit,
        with_payload=True,
    ).points


def test_a_question_in_other_words_finds_its_passage(
    tmp_path: Path, approved_root: Path, embedder: Embedder
) -> None:
    target = build(approved_root, tmp_path / "state", embedder, TOPICS)
    evidence = search(target, embedder, "demo", "how often do we try a declined card again")
    assert evidence.results[0].source.path == "payments.md"
    evidence = search(target, embedder, "demo", "when is the office shut for the holidays")
    assert evidence.results[0].source.path == "holidays.md"


def test_an_exact_name_finds_a_chunk_that_meaning_alone_misses(
    tmp_path: Path, approved_root: Path, embedder: Embedder
) -> None:
    files = {f"retries-{n:02}.md": text for n, text in enumerate(DISTRACTORS, start=1)}
    files["calendar.md"] = NAMED
    target = build(approved_root, tmp_path / "state", embedder, files)

    by_meaning = [point.payload[schema.PATH] for point in dense_only(target, embedder, QUERY, 8)]
    assert "calendar.md" not in by_meaning  # The setup works: meaning alone misses it.

    evidence = search(target, embedder, "demo", QUERY)
    assert evidence.query_identifiers == ["paymentretryscheduler"]
    paths = [result.source.path for result in evidence.results]
    assert "calendar.md" in paths[:3]
    named = evidence.results[paths.index("calendar.md")]
    assert named.matched_identifiers == ["paymentretryscheduler"]


def test_the_other_project_s_copy_stays_out(
    tmp_path: Path, approved_root: Path, embedder: Embedder
) -> None:
    target = build(approved_root, tmp_path / "state", embedder, TOPICS)
    manifest = open_manifest(tmp_path / "state")
    scope = replace(make_scope(approved_root), project_id="other")
    try:
        other = IndexTarget(
            IndexWriter(target.client), manifest, COLLECTION, DEFAULT_MODELS, embedder, 60
        )
        connector = LocalConnector()
        accepted = connector.resolve(str(approved_root), scope).accepted
        run_ingest(accepted, connector, scope, other, (), None, list().append)
    finally:
        manifest.close()
    evidence = search(target, embedder, "demo", "declined card", top_k=20)
    assert len(evidence.results) == len(TOPICS)  # One chunk each, and none of other's copies.
