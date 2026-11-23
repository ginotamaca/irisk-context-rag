import time

import pytest

from irisk_context_rag.chunking.identifiers import extract_identifiers


class TestFound:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            # Fully qualified names, classes and members.
            ("Uses com.irisk.payment.RetryJob today.", "com.irisk.payment.retryjob"),
            ("Uses com.irisk.payment.RetryJob today.", "retryjob"),
            ("See java.util.Map.Entry for this.", "java.util.map.entry"),
            ("The RetryJob class.", "retryjob"),
            ("An HTTPClient call.", "httpclient"),
            ("Throws IOException here.", "ioexception"),
            ("Version RetryJobV2 runs.", "retryjobv2"),
            ("Call RetryJob#schedule next.", "retryjob#schedule"),
            ("Call RetryJob.schedule next.", "retryjob.schedule"),
            # Methods, constants and config keys.
            ("Call scheduleRetry() first.", "scheduleretry"),
            ("Call schedule() first.", "schedule"),
            ("The scheduleRetry method.", "scheduleretry"),
            ("Set MAX_RETRY_COUNT to 3.", "max_retry_count"),
            ("The retry_count column.", "retry_count"),
            ("Set app.retry.enabled to true.", "app.retry.enabled"),
            ("Set server.port and go.", "server.port"),
            ("Set app.retry-count.max now.", "app.retry-count.max"),
            # Ticket keys and error codes.
            ("Fixed in IRISK-1234 yesterday.", "irisk-1234"),
            ("Returned ERR-4012 again.", "err-4012"),
            ("Returned ERR4012 again.", "err4012"),
            # File names and API paths.
            ("Open RetryJob.java now.", "retryjob.java"),
            ("Open application-dev.yml now.", "application-dev.yml"),
            ("Edit pom.xml first.", "pom.xml"),
            ("Call /api/v1/retries now.", "/api/v1/retries"),
            ("Call /retries/{id}/cancel now.", "/retries/{id}/cancel"),
            ("Call /health now.", "/health"),
        ],
    )
    def test_each_form(self, text: str, expected: str) -> None:
        assert expected in extract_identifiers(text)

    def test_results_are_lowercase_sorted_and_unique(self) -> None:
        found = extract_identifiers("RetryJob and retryJob and RETRYJOB and RetryJob")
        assert found == ("retryjob",)
        assert list(extract_identifiers("ZetaJob AlphaJob")) == ["alphajob", "zetajob"]

    def test_sentence_punctuation_is_left_out(self) -> None:
        assert "app.retry.enabled" in extract_identifiers("Set app.retry.enabled.")
        assert "/api/v1/retries" in extract_identifiers("Call /api/v1/retries, then wait.")
        assert "retryjob.java" in extract_identifiers("Open RetryJob.java.")

    def test_code_blocks_work_the_same_way(self) -> None:
        found = extract_identifiers("```java\nnew RetryJob().scheduleRetry(MAX_COUNT);\n```")
        assert {"retryjob", "scheduleretry", "max_count"} <= set(found)


class TestNotFound:
    @pytest.mark.parametrize(
        "text",
        [
            "The quick brown fox jumps over the lazy dog.",
            "Retry and Schedule are ordinary words.",
            "PDFs, URLs and APIs are plural acronyms.",
            "TODO: review the HTTP and JSON sections.",
            "For example, e.g. this and i.e. that.",
            "Version 1.2.3 shipped on 12/05/2024.",
            "Choose and/or decide, N/A otherwise.",
            "See ~/docs and ./local for details.",
            "An underscore _ alone, or __ twice.",
            "",
        ],
    )
    def test_ordinary_prose(self, text: str) -> None:
        assert extract_identifiers(text) == ()

    def test_url_paths_are_not_api_paths(self) -> None:
        found = extract_identifiers("See https://example.com/docs/guide for more.")
        assert not [item for item in found if item.startswith("/")]

    def test_html_closing_tags_are_not_paths(self) -> None:
        assert extract_identifiers("<div>text</div>") == ()

    def test_very_long_matches_are_skipped(self) -> None:
        assert extract_identifiers("x_" * 150) == ()


class TestWorstCase:
    """Each input is about 2,000 characters, more than a chunk can hold, so this is the ceiling."""

    @pytest.mark.parametrize(
        "text",
        [
            "a." * 1000,
            "a-" * 1000,
            "Aa" * 1000,
            "/a" * 1000,
            "a_" * 1000,
            "x" * 2000,
            "." * 2000,
        ],
    )
    def test_pathological_text_stays_fast(self, text: str) -> None:
        started = time.perf_counter()
        extract_identifiers(text)
        assert time.perf_counter() - started < 1.0
