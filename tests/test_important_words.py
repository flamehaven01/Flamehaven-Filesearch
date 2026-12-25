"""The built-in vectors: rare words of a question count more than common ones,
Korean words are found joined or apart, and the end of a passage counts too."""

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch.engine.embedding_generator import EmbeddingGenerator
from flamehaven_filesearch.engine.hybrid_search import BM25


def _similar(a, b):
    return sum(float(x) * float(y) for x, y in zip(a, b))


@pytest.fixture
def search(tmp_path):
    fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)

    def upload(**texts):
        for name, text in texts.items():
            path = tmp_path / f"{name}.txt"
            path.write_text(text, encoding="utf-8")
            assert fs.upload_file(str(path), store_name="s")["status"] == "success"

    def first(question):
        result = fs.search(question, store_name="s", search_mode="semantic")
        return result["sources"][0]["title"].partition("#")[0]

    upload.first = first
    return upload


def test_importance_is_how_rare_a_word_is():
    bm25 = BM25()
    bm25.fit(["report on whales", "report on trains", "report on money"])
    known = [bm25.importance(word) for word in ("report", "whales", "zebra")]
    assert 0 < known[0] < known[1] < known[2] == 1.0
    assert bm25.importance("whale") == known[1]
    assert BM25().importance("anything") == 1.0


def test_importance_changes_what_a_question_is_near_to():
    vectors = EmbeddingGenerator()
    report = vectors.generate("quarterly report")
    whale = vectors.generate("whale watching")
    question = "whale report"
    rare = vectors.generate(question, importance={"whale": 1.0, "report": 0.1}.get)
    assert _similar(rare, whale) > 2 * _similar(rare, report)
    plain = vectors.generate(question)
    assert _similar(plain, whale) < 2 * _similar(plain, report)


def test_the_rare_word_decides(search):
    texts = {
        f"r{i}": f"Annual report of department {i}, annual figures" for i in "abcdef"
    }
    search(**texts, w="Whales near the coast, seen by the ferry crew in autumn")
    assert search.first("annual report about whales") == "w.txt"


def test_korean_joined_and_apart():
    vectors = EmbeddingGenerator()
    # "refund period", "refund receipt" + "please", "delivery address change"
    apart = vectors.generate("\ud658\ubd88 \uae30\uac04 \uc548\ub0b4")
    joined = vectors.generate("\ud658\ubd88\uae30\uac04 \uc548\ub0b4")
    other = vectors.generate("\ubc30\uc1a1 \uc8fc\uc18c \ubcc0\uacbd \uc548\ub0b4")
    assert _similar(apart, joined) > 0.6
    assert _similar(apart, joined) > 2 * _similar(apart, other)


def test_the_end_of_a_passage_counts():
    vectors = EmbeddingGenerator()
    start = "The committee met on Monday and talked about the usual matters. " * 12
    assert _similar(
        vectors.generate(start + "Zebra crossing repairs begin."),
        vectors.generate("zebra crossing repairs"),
    ) > 2 * _similar(
        vectors.generate(start), vectors.generate("zebra crossing repairs")
    )


@pytest.mark.parametrize(
    "right, typo", [("embedding", "embeding"), ("capsule", "capsuel")]
)
def test_a_typo_is_still_near(right, typo):
    vectors = EmbeddingGenerator()
    near = _similar(vectors.generate(right), vectors.generate(typo))
    assert (
        near > 0.2 > abs(_similar(vectors.generate(right), vectors.generate("river")))
    )


def test_chinese_does_not_depend_on_an_installed_package():
    """The same text has the same vector on every computer."""
    vectors = EmbeddingGenerator()
    # "document search engine" and "search engine"
    whole = vectors.generate("\u6587\u6863\u641c\u7d22\u5f15\u64ce")
    part = vectors.generate("\u641c\u7d22\u5f15\u64ce")
    assert _similar(whole, part) > 0.6
