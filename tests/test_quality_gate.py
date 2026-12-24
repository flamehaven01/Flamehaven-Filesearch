"""
Tests for engine/quality_gate.py
Covers: word_coverage, SearchQualityGate, SearchMetaLearner.
"""

import pytest
from flamehaven_filesearch.engine.hybrid_search import BM25
from flamehaven_filesearch.engine.quality_gate import (
    SearchMetaLearner,
    SearchQualityGate,
    word_coverage,
)

# ---------------------------------------------------------------------------
# word_coverage
# ---------------------------------------------------------------------------


def _coverage(question, *passages, others=()):
    """word_coverage() of `passages` in an index that also has `others`."""
    counts = [BM25.count_terms(text) for text in passages]
    index = BM25()
    index.fit_counts(counts + [BM25.count_terms(text) for text in others])
    return word_coverage(question, counts, index)


class TestWordCoverage:
    def test_all_words_found(self):
        assert _coverage("refund period", "The refund period is 14 days") == 1.0

    def test_no_word_found(self):
        assert _coverage("volcano height", "The refund period is 14 days") == 0.0

    def test_other_forms_of_a_word_count(self):
        assert _coverage("changing tyres", "How to change a tyre") == 1.0

    def test_words_of_every_question_do_not_count(self):
        text = "Refund within 14 days"
        assert _coverage("how long do I have for a refund?", text) == 1.0
        # what the sources cannot have in ASCII: "refund when can-do?"
        refund, when = "\ud658\ubd88", "\uc5b8\uc81c"
        can_i = "\ud560 \uc218 \uc788\ub098\uc694?"
        assert _coverage(f"{refund} {when} {can_i}", f"{refund} 14") == 1.0

    def test_only_words_of_every_question(self):
        assert _coverage("what is it?", "Refund within 14 days") == 0.0
        assert _coverage("who are you?", "who are you") == 1.0

    def test_rare_words_count_more(self):
        others = ["price of bread", "price of milk", "price of salt"]
        common = _coverage("price forklift", "price of eggs", others=others)
        rare = _coverage("price forklift", "forklift rules", others=others)
        assert common < 0.45 < rare

    def test_best_passage_counts_not_all_of_them_together(self):
        assert _coverage("red lamp", "a red door", "a lamp") == pytest.approx(0.5)

    @pytest.mark.parametrize("question", ["", "?!"])
    def test_nothing_to_look_for(self, question):
        assert _coverage(question, "Refund within 14 days") == 0.0

    def test_no_passage(self):
        assert _coverage("refund") == 0.0


# ---------------------------------------------------------------------------
# SearchQualityGate
# ---------------------------------------------------------------------------


class TestSearchQualityGate:
    def setup_method(self):
        self.gate = SearchQualityGate()

    def test_pass_above_theta_pass(self):
        assert self.gate.evaluate(0.80) == "PASS"
        assert self.gate.evaluate(1.00) == "PASS"
        assert self.gate.evaluate(0.76) == "PASS"

    def test_forge_between_thresholds(self):
        assert self.gate.evaluate(0.75) == "FORGE"
        assert self.gate.evaluate(0.60) == "FORGE"
        assert self.gate.evaluate(0.46) == "FORGE"

    def test_inhibit_at_or_below_theta_forge(self):
        assert self.gate.evaluate(0.45) == "INHIBIT"
        assert self.gate.evaluate(0.00) == "INHIBIT"

    def test_ds_score_complements_confidence(self):
        assert self.gate.ds_score(0.8) == pytest.approx(0.2, abs=1e-4)
        assert self.gate.ds_score(0.0) == pytest.approx(1.0, abs=1e-4)
        assert self.gate.ds_score(1.0) == pytest.approx(0.0, abs=1e-4)

    def test_custom_thresholds(self):
        gate = SearchQualityGate(theta_pass=0.9, theta_forge=0.6)
        assert gate.evaluate(0.95) == "PASS"
        assert gate.evaluate(0.75) == "FORGE"
        assert gate.evaluate(0.55) == "INHIBIT"


# ---------------------------------------------------------------------------
# SearchMetaLearner
# ---------------------------------------------------------------------------


class TestSearchMetaLearner:
    def setup_method(self):
        self.ml = SearchMetaLearner(adapt_every=10, momentum=0.70)

    def _fill(self, store, mode, confidence, n):
        for _ in range(n):
            self.ml.record(store, mode, confidence)

    def test_should_adapt_triggers_at_multiple(self):
        for i in range(10):
            self.ml.record("s", "keyword", 0.5)
        assert self.ml.should_adapt()

    def test_should_not_adapt_before_cycle(self):
        for i in range(9):
            self.ml.record("s", "keyword", 0.5)
        assert not self.ml.should_adapt()

    def test_recommend_alpha_insufficient_data(self):
        for _ in range(5):
            self.ml.record("s", "semantic", 0.9)
        result = self.ml.recommend_alpha("s", 0.5)
        assert result == 0.5

    def test_alpha_increases_when_semantic_dominant(self):
        self._fill("s", "semantic", 0.9, 50)
        self._fill("s", "keyword", 0.4, 50)
        new_alpha = self.ml.recommend_alpha("s", 0.5)
        assert new_alpha > 0.5

    def test_alpha_decreases_when_keyword_dominant(self):
        self._fill("s", "keyword", 0.9, 50)
        self._fill("s", "semantic", 0.4, 50)
        new_alpha = self.ml.recommend_alpha("s", 0.5)
        assert new_alpha < 0.5

    def test_alpha_clamped_to_bounds(self):
        self._fill("s", "semantic", 0.99, 200)
        alpha = self.ml.recommend_alpha("s", 0.8)
        assert alpha <= 0.8

    def test_store_trend_insufficient_data(self):
        self._fill("s", "keyword", 0.5, 10)
        assert self.ml.store_trend("s") == "insufficient_data"

    def test_store_trend_improving(self):
        self._fill("s", "keyword", 0.4, 10)
        self._fill("s", "keyword", 0.8, 10)
        assert self.ml.store_trend("s") == "improving"

    def test_store_trend_declining(self):
        self._fill("s", "keyword", 0.8, 10)
        self._fill("s", "keyword", 0.3, 10)
        assert self.ml.store_trend("s") == "declining"

    def test_store_trend_stable(self):
        self._fill("s", "keyword", 0.5, 20)
        assert self.ml.store_trend("s") == "stable"

    def test_summary_keys(self):
        self._fill("s", "hybrid", 0.7, 5)
        summary = self.ml.summary("s")
        assert "store" in summary
        assert "total_queries" in summary
        assert "avg_confidence" in summary
        assert "trend" in summary

    def test_summary_empty_store(self):
        summary = self.ml.summary("nonexistent")
        assert summary["total_queries"] == 0
        assert summary["avg_confidence"] == 0.0
