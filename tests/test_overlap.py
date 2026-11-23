"""How much two chunk texts repeat each other: search merges on it (D28) and evaluate counts it."""

from irisk_context_rag.retrieval.overlap import NEAR_IDENTICAL, near_identical, word_runs


def runs(count: int, prefix: str = "r") -> set[tuple[str, ...]]:
    return {(f"{prefix}{number}",) for number in range(count)}


class TestWordRuns:
    def test_runs_of_three_words_ignore_case_and_punctuation(self) -> None:
        assert word_runs("The job, the JOB!  runs") == {
            ("the", "job", "the"),
            ("job", "the", "job"),
            ("the", "job", "runs"),
        }

    def test_a_text_of_fewer_words_is_one_run(self) -> None:
        assert word_runs("Two words") == {("two", "words")}
        assert word_runs("...") == {()}


class TestNearIdentical:
    def test_the_share(self) -> None:
        assert NEAR_IDENTICAL == 0.8

    def test_exactly_the_share_counts(self) -> None:
        first = frozenset(runs(45))
        second = frozenset(runs(40) | runs(5, "x"))  # 40 shared of 50.
        assert near_identical(first, second) and near_identical(second, first)

    def test_just_under_the_share_doesn_t(self) -> None:
        first = frozenset(runs(45))
        second = frozenset(runs(39) | runs(6, "x"))  # 39 shared of 51.
        assert not near_identical(first, second) and not near_identical(second, first)

    def test_a_text_inside_a_longer_one(self) -> None:
        """The size check that skips the counting must give the same answer as counting."""
        assert near_identical(frozenset(runs(40)), frozenset(runs(50)))  # 40 of 50.
        assert not near_identical(frozenset(runs(40)), frozenset(runs(51)))  # 40 of 51.

    def test_the_same_text(self) -> None:
        text = word_runs("the payment retry job runs at night")
        assert near_identical(text, text)
