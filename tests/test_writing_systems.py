"""Keyword search in texts that are not written in plain Latin letters or Hangul."""

import unicodedata

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch.engine.hybrid_search import BM25
from flamehaven_filesearch.engine.letters import plain

INDEPENDENCE = "\u7368\u7acb\u5ba3\u8a00\u66f8"  # Chinese characters
INDEPENDENCE_HANGUL = "\ub3c5\ub9bd\uc120\uc5b8\uc11c"


def test_chinese_characters_become_their_korean_reading():
    words = {
        INDEPENDENCE: INDEPENDENCE_HANGUL,
        "\u671d\u9bae\u6c11\u65cf": "\uc870\uc120\ubbfc\uc871",
        # l and n at the start of a word: history, woman, theory, and inside: experience
        "\u6b77\u53f2": "\uc5ed\uc0ac",
        "\u5973\u5b50": "\uc5ec\uc790",
        "\u8ad6\u7406": "\ub17c\ub9ac",
        "\u7d93\u6b77": "\uacbd\ub825",
        # "ryul", "ryeol" after a vowel or n: ratio, series, probability
        "\u6bd4\u7387": "\ube44\uc728",
        "\u7cfb\u5217": "\uacc4\uc5f4",
        "\u78ba\u7387": "\ud655\ub960",
        # "not" before d and j: injustice, and before others: impossible
        "\u4e0d\u6b63": "\ubd80\uc815",
        "\u4e0d\u53ef": "\ubd88\uac00",
    }
    for signs, hangul in words.items():
        assert plain(signs) == hangul


def test_plain_keeps_every_place():
    text = "Caf\u00e9 \u00c5 10m\u00b2 \ufb01n " + INDEPENDENCE + " \u3042 \u0439\u0451"
    assert len(plain(text)) == len(text)
    assert plain(text).startswith("cafe a 10m  ")


@pytest.mark.parametrize(
    "written, asked",
    [
        ("caf\u00e9", "cafe"),
        ("K\u00fcndigungsfrist", "kundigungsfrist"),
        ("stra\u00dfe", "Stra\u00dfe"),
        (
            "\u0414\u043e\u0433\u043e\u0432\u043e\u0440",
            "\u0434\u043e\u0433\u043e\u0432\u043e\u0440",
        ),
        (
            "\u03c3\u03cd\u03bc\u03b2\u03b1\u03c3\u03b7",
            "\u03a3\u03a5\u039c\u0392\u0391\u03a3\u0397",
        ),
        (
            "\u0939\u093f\u0928\u094d\u0926\u0940",
            "\u0939\u093f\u0928\u094d\u0926\u0940",
        ),
        ("\u0639\u0642\u062f", "\u0639\u0642\u062f"),
        ("\u5951\u7d04\u89e3\u9664\u901a\u77e5", "\u89e3\u9664"),  # inside a word
        ("\u5408\u540c\u7b7e\u8ba2\u65e5\u671f", "\u7b7e\u8ba2"),  # simplified
        ("\u6771\u4eac\u306e\u6b74\u53f2", "\u6b74\u53f2"),  # Japanese
        ("\u30ec\u30b7\u30fc\u30c8", "\u30ec\u30b7\u30fc\u30c8"),
        (INDEPENDENCE + "\ub97c", INDEPENDENCE_HANGUL),
        (INDEPENDENCE_HANGUL, INDEPENDENCE),
        (unicodedata.normalize("NFD", INDEPENDENCE_HANGUL), INDEPENDENCE_HANGUL),
        (unicodedata.normalize("NFD", "caf\u00e9"), "caf\u00e9"),
        ("TGF\u03b2", "tgf"),
        ("source\u00b9", "source"),  # a footnote
    ],
)
def test_word_is_found(written, asked):
    index = BM25()
    index.fit(["nothing of it here", f"one {written} two", "\uc5c6\ub294 \uae00"])
    assert [hit["id"] for hit in index.search(asked)] == [1]


def test_english_and_korean_terms_are_as_before():
    text = "The snake_case refunds of v1.9, \ud658\ubd88 \uae30\uac04\uc740 14\uc77c"
    assert BM25._tokenize(text) == [
        *["the", "snak", "case", "refund", "of", "v1", "9"],
        *["\ud658\ubd88", "\uae30\uac04", "14", "\uc77c"],
    ]


def test_answer_shows_the_place_and_no_word_is_missing(tmp_path):
    searcher = FlamehavenFileSearch(config=Config(), allow_offline=True)
    texts = {
        "declaration.txt": "\uae00 \uc55e " * 200
        + f"{INDEPENDENCE}\ub97c \uc77d\ub2e4. "
        "\uadf8\ub9ac\uace0 caf\u00e9\uc5d0 \uac14\ub2e4. " + "\uae00 \ub4a4 " * 200,
        "tokyo.txt": "\u6771\u4eac\u306e\u6b74\u53f2\u3092\u8aad\u3080\u3002" * 5,
        "contract.txt": "\u5408\u540c\u7b7e\u8ba2\u540e\u53ef\u4ee5\u9000\u6b3e\u3002"
        * 5,
    }
    for name, text in texts.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
        searcher.upload_file(str(tmp_path / name))
    for question, name, shown in (
        (INDEPENDENCE_HANGUL, "declaration.txt", INDEPENDENCE),
        (INDEPENDENCE_HANGUL + "\ub294 \uc5b8\uc81c", "declaration.txt", INDEPENDENCE),
        ("cafe", "declaration.txt", "caf\u00e9"),
        ("\u6b74\u53f2", "tokyo.txt", "\u6b74\u53f2"),
        ("\u7b7e\u8ba2 \u9000\u6b3e", "contract.txt", "\u7b7e\u8ba2"),
    ):
        for mode in ("keyword", "hybrid"):
            result = searcher.search(question, search_mode=mode)
            assert result["sources"][0]["title"].split("#")[0] == name, (question, mode)
            assert shown in result["answer"].split("\n\n")[0], (question, mode)
            assert not result["missing_words"], (question, mode)
            assert not result.get("low_confidence"), (question, mode)
