"""How much two chunk texts repeat each other, measured by their runs of three words.

Search merges near-identical results with it (D28), and `evaluate` counts any left in the top
results. Runs ignore case and punctuation, so an older version with a few words changed still
matches, while two chunks that only share a sentence don't.
"""

import re

NEAR_IDENTICAL = 0.8  # Runs two texts share, as a share of all the runs in either.
_WORDS = re.compile(r"\w+")

type WordRuns = frozenset[tuple[str, ...]]


def word_runs(text: str) -> WordRuns:
    """The text's runs of three words. A text of fewer words is one run."""
    words = _WORDS.findall(text.lower())
    return frozenset(zip(words, words[1:], words[2:], strict=False)) or frozenset({tuple(words)})


def near_identical(first: WordRuns, second: WordRuns) -> bool:
    smaller, larger = sorted((len(first), len(second)))
    if smaller < NEAR_IDENTICAL * larger:
        return False  # The shared runs can't reach the share, so skip counting them.
    shared = len(first & second)
    return shared >= NEAR_IDENTICAL * (len(first) + len(second) - shared)
