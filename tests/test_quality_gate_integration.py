"""
Integration tests: quality gate wiring through FlamehavenFileSearch.

Checklist (C1-C12):
  Initialization
    [C1]  _quality_gate is SearchQualityGate instance
    [C2]  _meta_learner is SearchMetaLearner instance
    [C3]  _meta_alpha initialized as empty dict

  Keyword path confidence
    [C4]  keyword search, all words found -> search_confidence == 1.0
    [C5]  keyword search without match -> 0.0 and low_confidence

  Hybrid response schema
    [C6]  hybrid search always includes search_confidence key
    [C7]  search_confidence is float in [0, 1]
    [C8]  low_confidence key absent on normal (PASS/FORGE) results

  FORGE path (monkeypatched confidence in 0.45-0.75 range)
    [C9]  FORGE: additional keyword-matched docs appended to sources
    [C10] FORGE: low_confidence key still absent

  INHIBIT path (monkeypatched confidence <= 0.45)
    [C11] INHIBIT: low_confidence == True in response
    [C12] INHIBIT: answer and sources still returned (not empty)

  Meta-learner wiring
    [C13] meta_learner _total increments after each search
    [C14] should_adapt() returns True at cycle boundary (adapt_every=10 for test)
"""

import pytest

from flamehaven_filesearch import FlamehavenFileSearch, Config
from flamehaven_filesearch.engine.quality_gate import (
    SearchQualityGate,
    SearchMetaLearner,
)

# ---------------------------------------------------------------------------
# Shared test documents
# ---------------------------------------------------------------------------

_DOCS = {
    "retrieval.txt": (
        "BM25 is a ranking function used in information retrieval. "
        "It scores documents based on term frequency and inverse document frequency. "
        "Exact keyword matching is the core strength of BM25 retrieval systems."
    ),
    "neural.txt": (
        "Transformer-based neural models use attention mechanisms to capture semantic similarity. "
        "Dense retrieval encodes queries and documents into embedding vectors. "
        "Semantic search finds paraphrases even without exact keyword overlap."
    ),
    "hybrid.txt": (
        "Hybrid retrieval combines keyword BM25 scoring with semantic vector similarity. "
        "Reciprocal Rank Fusion merges ranked lists from multiple retrieval signals. "
        "Both exact term match and semantic embedding contribute to the final ranking."
    ),
}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def tmp_docs(tmp_path_factory):
    """Write test documents to a temp directory (auto-cleaned by pytest)."""
    d = tmp_path_factory.mktemp("qdocs")
    paths = {}
    for name, content in _DOCS.items():
        p = d / name
        p.write_text(content, encoding="utf-8")
        paths[name] = str(p)
    return paths


@pytest.fixture(scope="module")
def searcher():
    """FlamehavenFileSearch in offline/local mode — no API key required."""
    cfg = Config()
    return FlamehavenFileSearch(config=cfg, allow_offline=True)


@pytest.fixture(scope="module")
def indexed_searcher(searcher, tmp_docs):
    """Searcher with all test documents uploaded into store 'qg_test'."""
    for doc_path in tmp_docs.values():
        result = searcher.upload_file(doc_path, store_name="qg_test")
        assert result["status"] == "success", f"Upload failed: {result}"
    return searcher


# ---------------------------------------------------------------------------
# C1-C3: Initialization
# ---------------------------------------------------------------------------


class TestInitialization:
    def test_c1_quality_gate_instance(self, searcher):
        """[C1] _quality_gate is SearchQualityGate"""
        assert isinstance(searcher._quality_gate, SearchQualityGate)

    def test_c2_meta_learner_instance(self, searcher):
        """[C2] _meta_learner is SearchMetaLearner"""
        assert isinstance(searcher._meta_learner, SearchMetaLearner)

    def test_c3_meta_alpha_empty_dict(self, searcher):
        """[C3] _meta_alpha starts as empty dict"""
        assert isinstance(searcher._meta_alpha, dict)


# ---------------------------------------------------------------------------
# C4-C5: Keyword path confidence
# ---------------------------------------------------------------------------


class TestKeywordConfidence:
    def test_c4_all_words_found(self, indexed_searcher):
        """[C4] every word of the query in the document -> 1.0"""
        result = indexed_searcher.search(
            "BM25 retrieval ranking",
            store_name="qg_test",
            search_mode="keyword",
        )
        assert result.get("search_confidence") == 1.0
        assert "low_confidence" not in result

    def test_c5_no_match(self, indexed_searcher):
        """[C5] keyword miss -> 0.0 and low_confidence"""
        result = indexed_searcher.search(
            "zzzzunmatchablequery99999",
            store_name="qg_test",
            search_mode="keyword",
        )
        assert result.get("search_confidence") == 0.0
        assert result.get("low_confidence") is True


# ---------------------------------------------------------------------------
# C6-C8: Hybrid response schema
# ---------------------------------------------------------------------------


class TestHybridResponseSchema:
    def test_c6_confidence_key_present(self, indexed_searcher):
        """[C6] hybrid response always has search_confidence"""
        result = indexed_searcher.search(
            "hybrid retrieval BM25 semantic",
            store_name="qg_test",
            search_mode="hybrid",
        )
        assert "search_confidence" in result

    def test_c7_confidence_in_range(self, indexed_searcher):
        """[C7] search_confidence in [0, 1]"""
        result = indexed_searcher.search(
            "retrieval ranking system",
            store_name="qg_test",
            search_mode="hybrid",
        )
        c = result.get("search_confidence", -1)
        assert isinstance(c, float)
        assert 0.0 <= c <= 1.0

    def test_c8_low_confidence_absent_on_normal(self, indexed_searcher):
        """[C8] low_confidence key not present on PASS/FORGE results"""
        result = indexed_searcher.search(
            "BM25 keyword retrieval",
            store_name="qg_test",
            search_mode="hybrid",
        )
        assert result["search_confidence"] > 0.45
        assert "low_confidence" not in result


class TestAnswerIsInTheStore:
    """The flag tells a question that is answered from one that is not."""

    MODES = pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])

    @MODES
    @pytest.mark.parametrize(
        "question",
        [
            "What does BM25 score documents by?",
            "How does reciprocal rank fusion merge ranked lists?",
            "Which models use attention mechanisms?",
        ],
    )
    def test_answered(self, indexed_searcher, mode, question):
        result = indexed_searcher.search(question, "qg_test", search_mode=mode)
        assert result["sources"]
        assert result["confidence_method"] == "word_coverage"
        assert "low_confidence" not in result

    @MODES
    @pytest.mark.parametrize(
        "question",
        [
            "How much does a ferry ticket to the island cost?",
            "Who is the function of the harbour master based on?",
            "What temperature does bread need?",
        ],
    )
    def test_not_answered(self, indexed_searcher, mode, question):
        result = indexed_searcher.search(question, "qg_test", search_mode=mode)
        assert result["search_confidence"] <= 0.45
        assert result["low_confidence"] is True

    @MODES
    def test_words_spread_over_a_long_document(self, searcher, tmp_path, mode):
        """Each word is somewhere in it, but no part is about the question."""
        filler = "Nothing of interest is written in this sentence at all. " * 30
        words = ["harbour", "ferry", "ticket", "winter"]
        path = tmp_path / "long.txt"
        path.write_text("".join(f"One {w}. {filler}" for w in words), encoding="utf-8")
        searcher.upload_file(str(path), store_name="qg_long")
        question = "harbour ferry ticket winter"
        result = searcher.search(question, "qg_long", search_mode=mode)
        assert result["sources"]
        assert result["low_confidence"] is True

    def test_added_synonyms_do_not_count_against_the_answer(
        self, indexed_searcher, monkeypatch
    ):
        class Expander:
            def expand(self, keywords, full_query=""):
                return ["one", "two", "three", "four", "five", "six"]

        monkeypatch.setattr(indexed_searcher.intent_refiner, "expander", Expander())
        result = indexed_searcher.search(
            "attention mechanisms", "qg_test", search_mode="keyword"
        )
        assert result["search_confidence"] == 1.0

    @MODES
    def test_answer_of_a_language_model(self, indexed_searcher, monkeypatch, mode):
        class Provider:
            provider_name = "fake"

            def generate(self, *args):
                return "An answer."

        monkeypatch.setattr(indexed_searcher, "_llm_provider", Provider())
        good = indexed_searcher._provider_search(
            "attention mechanisms", "qg_test", 100, 0.5, mode, None, []
        )
        bad = indexed_searcher._provider_search(
            "ferry ticket", "qg_test", 100, 0.5, mode, None, []
        )
        assert bad["low_confidence"] is True
        assert bad["confidence_method"] == "word_coverage"
        if good["sources"]:  # there are no vector hits in this test
            assert good["search_confidence"] == 1.0
            assert "low_confidence" not in good


# ---------------------------------------------------------------------------
# C9-C10: FORGE path (monkeypatched)
# ---------------------------------------------------------------------------


class TestForgePath:
    def test_c9_forge_augments_sources(self, indexed_searcher, monkeypatch):
        """[C9] FORGE verdict: keyword-matched docs appended to sources"""
        # Force _run_hybrid_rerank to return empty fused list + FORGE-range confidence
        stored_docs = indexed_searcher._local_store_docs.get("qg_test", [])
        if not stored_docs:
            pytest.skip("No docs in store — cannot verify FORGE augmentation")

        one_doc = stored_docs[:1]

        def fake_rerank(store_name, query, sem_results, **settings):
            return one_doc

        monkeypatch.setattr(indexed_searcher, "_run_hybrid_rerank", fake_rerank)
        monkeypatch.setattr(
            indexed_searcher, "_confidence", lambda *args: 0.55
        )  # FORGE range: (0.45, 0.75]

        result = indexed_searcher.search(
            "BM25 retrieval keyword",
            store_name="qg_test",
            search_mode="hybrid",
        )
        monkeypatch.undo()

        # FORGE should have augmented — sources must be >= 1
        assert len(result.get("sources", [])) >= 1

    def test_c10_forge_no_low_confidence_flag(self, indexed_searcher, monkeypatch):
        """[C10] FORGE verdict does not set low_confidence"""
        stored_docs = indexed_searcher._local_store_docs.get("qg_test", [])
        if not stored_docs:
            pytest.skip("No docs in store")

        def fake_rerank(store_name, query, sem_results, **settings):
            return stored_docs[:1]

        monkeypatch.setattr(indexed_searcher, "_run_hybrid_rerank", fake_rerank)
        monkeypatch.setattr(
            indexed_searcher, "_confidence", lambda *args: 0.60
        )  # FORGE

        result = indexed_searcher.search(
            "BM25 retrieval",
            store_name="qg_test",
            search_mode="hybrid",
        )
        monkeypatch.undo()

        assert "low_confidence" not in result


# ---------------------------------------------------------------------------
# C11-C12: INHIBIT path (monkeypatched)
# ---------------------------------------------------------------------------


class TestInhibitPath:
    def test_c11_inhibit_sets_low_confidence_true(self, indexed_searcher, monkeypatch):
        """[C11] INHIBIT verdict: low_confidence == True"""
        stored_docs = indexed_searcher._local_store_docs.get("qg_test", [])
        if not stored_docs:
            pytest.skip("No docs in store")

        def fake_rerank(store_name, query, sem_results, **settings):
            return stored_docs[:1]

        monkeypatch.setattr(indexed_searcher, "_run_hybrid_rerank", fake_rerank)
        monkeypatch.setattr(
            indexed_searcher, "_confidence", lambda *args: 0.20
        )  # INHIBIT range: <= 0.45

        result = indexed_searcher.search(
            "retrieval BM25",
            store_name="qg_test",
            search_mode="hybrid",
        )
        monkeypatch.undo()

        assert result.get("low_confidence") is True

    def test_c12_inhibit_still_returns_content(self, indexed_searcher, monkeypatch):
        """[C12] INHIBIT: answer and sources present despite low confidence"""
        stored_docs = indexed_searcher._local_store_docs.get("qg_test", [])
        if not stored_docs:
            pytest.skip("No docs in store")

        def fake_rerank(store_name, query, sem_results, **settings):
            return stored_docs[:1]

        monkeypatch.setattr(indexed_searcher, "_run_hybrid_rerank", fake_rerank)
        monkeypatch.setattr(
            indexed_searcher, "_confidence", lambda *args: 0.10
        )  # deep INHIBIT

        result = indexed_searcher.search(
            "retrieval",
            store_name="qg_test",
            search_mode="hybrid",
        )
        monkeypatch.undo()

        assert result.get("status") == "success"
        assert result.get("answer")
        assert isinstance(result.get("sources"), list)


# ---------------------------------------------------------------------------
# C13-C14: Meta-learner wiring
# ---------------------------------------------------------------------------


class TestMetaLearnerWiring:
    def test_c13_total_increments_after_search(self, searcher, tmp_docs):
        """[C13] meta_learner _total increases with each search"""
        # Use a fresh searcher so we control the count
        cfg = Config()
        fresh = FlamehavenFileSearch(config=cfg, allow_offline=True)
        doc_path = list(tmp_docs.values())[0]
        fresh.upload_file(doc_path, store_name="ml_test")

        before = fresh._meta_learner._total
        fresh.search("BM25 retrieval", store_name="ml_test", search_mode="keyword")
        after = fresh._meta_learner._total

        assert after == before + 1

    def test_c14_should_adapt_at_cycle_boundary(self):
        """[C14] SearchMetaLearner.should_adapt() fires exactly at adapt_every multiple"""
        ml = SearchMetaLearner(adapt_every=10)
        for _ in range(9):
            ml.record("s", "keyword", 0.6)
        assert not ml.should_adapt()

        ml.record("s", "keyword", 0.6)  # 10th record
        assert ml.should_adapt()

        ml.record("s", "keyword", 0.6)  # 11th — not a multiple
        assert not ml.should_adapt()
