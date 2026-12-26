"""The right document comes first, in every search mode."""

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch.engine.hybrid_search import BM25

NOISE = [
    "The office opens at nine and the policy team sits on floor two.",
    "Lunch policy: the canteen serves soup on Monday.",
    "Parking policy: visitors register their car at the desk.",
    "Travel policy: book trains through the portal.",
    "Password policy: change it when it has leaked.",
    "Holiday policy: ask your manager two weeks ahead.",
]
REFUND = "Refund policy: customers get their money back within thirty days."


@pytest.fixture
def fs(tmp_path):
    fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)
    # the answer is uploaded last: upload order must not decide
    for i, text in enumerate(NOISE + [REFUND]):
        path = tmp_path / f"note{i}.txt"
        path.write_text(text, encoding="utf-8")
        assert fs.upload_file(str(path), "s")["status"] == "success"
    return fs


ANSWER_FILE = f"note{len(NOISE)}.txt"


class FakeModel:
    provider_name = "fake/model"

    def __init__(self, answer="an answer"):
        self.answer, self.prompts = answer, []

    def generate(self, prompt, max_tokens, temperature):
        self.prompts.append(prompt)
        return self.answer

    def stream(self, prompt, max_tokens, temperature):
        self.prompts.append(prompt)
        yield self.answer


@pytest.fixture
def model(fs):
    fs._llm_provider, fs._use_provider_rag = FakeModel(), True
    return fs._llm_provider


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
class TestEveryMode:
    def test_best_document_is_first(self, fs, mode):
        found = fs.search("refund policy for customers", "s", search_mode=mode)
        assert found["sources"][0]["title"] == ANSWER_FILE
        assert "thirty days" in found["answer"]

    def test_language_model_gets_the_best_document_first(self, fs, model, mode):
        found = fs.search("refund policy for customers", "s", search_mode=mode)
        assert found["sources"][0]["title"] == ANSWER_FILE
        first = model.prompts[0].split("Title: ")[1]
        assert first.startswith(ANSWER_FILE)


def test_keyword_ranks_by_words_and_semantic_by_vectors(fs, monkeypatch):
    calls = []
    grid = fs.chronos_grid.seek_vector_resonance
    monkeypatch.setattr(
        fs.chronos_grid,
        "seek_vector_resonance",
        lambda *a, **k: calls.append(1) or grid(*a, **k),
    )
    fs.search("refund policy", "s", search_mode="keyword")
    assert not calls
    fs.search("refund policy", "s", search_mode="semantic")
    assert len(calls) == 1


def test_keyword_lists_each_document_once(fs, tmp_path):
    long = tmp_path / "long.txt"
    long.write_text("The refund desk handles each refund. " * 200, encoding="utf-8")
    fs.upload_file(str(long), "s")
    sources = fs.search("refund", "s")["sources"]
    assert sorted(s["title"] for s in sources) == ["long.txt", ANSWER_FILE]
    assert not any("#" in s["uri"] for s in sources)


def test_keyword_still_finds_part_of_a_word(fs):
    assert fs.search("ustomer", "s")["sources"][0]["title"] == ANSWER_FILE


def test_nothing_found_names_no_sources(fs):
    found = fs.search("xylophone", "s")
    assert found["answer"].startswith("No matching content")
    assert found["sources"] == []


def test_streaming_uses_the_ranked_documents(fs, model):
    assert "".join(fs.search_stream("refund policy", "s")) == "an answer"
    assert "thirty days" in model.prompts[0]


def test_language_model_sees_the_passage_deep_in_a_long_document(fs, model, tmp_path):
    long = tmp_path / "handbook.txt"
    filler = "The handbook describes rooms, chairs and lamps of the building. "
    text = filler * 100 + "The warranty of a boiler ends after 7 years. " + filler * 50
    long.write_text(text, encoding="utf-8")
    fs.upload_file(str(long), "s")
    for mode in ("keyword", "hybrid"):
        fs.search("boiler warranty", "s", search_mode=mode)
        assert "after 7 years" in model.prompts[-1]


def test_language_model_without_an_answer_is_an_error(fs, model):
    model.answer = ""
    found = fs.search("refund policy", "s")
    assert found["status"] == "error"
    assert "fake/model" in found["message"]


def test_language_model_does_not_block_other_searches(fs, model):
    import threading

    others = []

    def generate(prompt, max_tokens, temperature):
        other = threading.Thread(
            target=lambda: others.append(fs._local_search("s", "refund", 9, 0.0, "m"))
        )
        other.start()
        other.join(10)
        return "done"

    model.generate = generate
    assert fs.search("refund policy", "s")["answer"] == "done"
    assert len(others) == 1


class TestBM25:
    DOCS = ["a b c", "a a b", "c d", "", "a d d d e"]

    def test_search_gives_the_scores_of_score(self):
        bm25 = BM25()
        bm25.fit(self.DOCS)
        for query in ("a", "a d", "a a c", "x", "", "e b"):
            found = {hit["id"]: hit["score"] for hit in bm25.search(query, top_k=9)}
            expected = {i: bm25.score(query, i) for i in range(len(self.DOCS))}
            assert found == {i: s for i, s in expected.items() if s > 0}

    def test_equal_scores_keep_document_order(self):
        bm25 = BM25()
        bm25.fit(["x", "y", "x", "x"])
        assert [hit["id"] for hit in bm25.search("x", top_k=2)] == [0, 2]

    def test_only_documents_with_a_word_of_the_question_are_read(self):
        bm25 = BM25()
        bm25.fit(["whales", "trains", "whales and trains", "money"])
        expected = bm25.search("whales", top_k=9)
        bm25.doc_freqs[1] = bm25.doc_freqs[3] = None
        assert bm25.search("whales", top_k=9) == expected


def test_confidence_reads_only_the_first_document(fs):
    expected = fs.search("refund policy for tenants", "s")
    assert expected["missing_words"] == ["tenants"]
    counts = fs._bm25_counts["s"]
    for uri in [u for u in counts if ANSWER_FILE not in u]:
        counts[uri] = None
    found = fs.search("refund policy for tenants", "s")
    for key in ("missing_words", "search_confidence"):
        assert found[key] == expected[key]


def test_unchanged_documents_are_not_read_again(fs, tmp_path, monkeypatch):
    fs.search("refund", "s")
    read = []
    build = fs._build_bm25_corpus_text
    monkeypatch.setattr(
        fs, "_build_bm25_corpus_text", lambda d: read.append(d["title"]) or build(d)
    )
    new = tmp_path / "new.txt"
    new.write_text("A refund for the new product", encoding="utf-8")
    fs.upload_file(str(new), "s")
    titles = [s["title"] for s in fs.search("refund", "s")["sources"]]
    assert "new.txt" in titles
    assert set(read) == {"new.txt"}
