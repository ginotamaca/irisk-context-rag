"""Find exact identifiers in text. Used on chunks at ingest and on queries at search time."""

import re

_MAX_LENGTH = 200

# Raise this whenever a change here can find different identifiers in the same text. It's part of
# each document's pipeline fingerprint, so the next ingest re-indexes every document.
IDENTIFIERS_VERSION = 1

_FILE_EXTENSIONS = (
    "java|kt|kts|groovy|gradle|xml|yml|yaml|properties|json|sql|md|txt|pdf|docx|xlsx|csv|log|"
    "conf|cfg|ini|toml|sh|py|ts|js|html|css|jar|war"
)

_PATTERNS = (
    # Fully qualified names: com.irisk.payment.RetryJob. Starts only at the start of a dotted
    # chain, which also keeps long chains from getting slow.
    re.compile(r"(?<![\w.])(?:[a-z][a-z0-9_]*\.)+[A-Z]\w*(?:\.[A-Z]\w*)*"),
    # Class members: RetryJob#schedule, RetryJob.schedule
    re.compile(r"\b[A-Z]\w*[#.][a-z_]\w*"),
    # Ticket keys and error codes: IRISK-1234, ERR-4012, ERR4012
    re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b"),
    re.compile(r"\b[A-Z]{2,}\d{2,}\b"),
    # Config keys and package names: app.retry.enabled. Two-letter segments rule out "e.g".
    re.compile(r"\b[a-z][a-z0-9_-]+(?:\.[a-z0-9][a-z0-9_-]+)+\b"),
    # File names: RetryJob.java, application-dev.yml
    re.compile(rf"(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.(?:{_FILE_EXTENSIONS})\b", re.IGNORECASE),
    # API paths: /api/v1/retries. The lookbehind rules out "and/or", dates, URLs and ~/folders.
    re.compile(r"(?<![\w/.:<~-])/(?:[A-Za-z0-9_.{}:-]+/)*[A-Za-z0-9_{}-]{3,}"),
)
_METHOD_CALL = re.compile(r"\b([A-Za-z_]\w*)\(\)")
_WORD = re.compile(r"\b[A-Za-z_]\w*\b")
_CASE_CHANGE = re.compile(r"[a-z0-9][A-Z]|[A-Z]{2}[a-z]{2}")  # RetryJob, scheduleRetry, HTTPClient


def _is_code_word(word: str) -> bool:
    """Tell names like RetryJob or MAX_COUNT from ordinary words, including URLs and PDFs."""
    return "_" in word.strip("_") or _CASE_CHANGE.search(word) is not None


def extract_identifiers(text: str) -> tuple[str, ...]:
    """Return the exact identifiers in some text, lowercased, sorted and without duplicates."""
    found: set[str] = set()
    for pattern in _PATTERNS:
        found.update(pattern.findall(text))
    found.update(_METHOD_CALL.findall(text))
    found.update(word for word in _WORD.findall(text) if _is_code_word(word))
    return tuple(sorted({item.lower() for item in found if len(item) <= _MAX_LENGTH}))
