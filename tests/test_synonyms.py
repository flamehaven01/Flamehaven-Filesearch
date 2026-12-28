"""Synonyms of the user (QUERY_EXPANSION_PATH): asked in one word, found by another."""

import json

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch.engine.query_expansion import (
    QueryExpander,
    load_query_expander,
)

SYNONYMS = {
    "vacation": ["annual leave"],
    "sick note": ["medical certificate"],
    "\ud734\uac00": ["\uc5f0\ucc28"],
}
DOCUMENTS = {
    "leave.txt": "Annual leave: every employee gets 26 days.",
    "doctor.txt": "Hand in the medical certificate on the third day.",
    "korean.txt": "\uc5f0\ucc28\ub294 1\ub144\uc5d0 15\uc77c\uc774\uba70 \ud300\uc7a5\uc5d0\uac8c \uc2e0\uccad\ud55c\ub2e4.",
    "lounge.txt": "\ud734\uac8c\uc2e4\uc740 3\uce35\uc5d0 \uc788\ub2e4.",
    "lunch.txt": "The cafeteria opens at eight. Lunch is served until two.",
}


def _search(folder, synonyms):
    path = None
    if synonyms:
        path = folder / "synonyms.json"
        path.write_text(json.dumps(synonyms), encoding="utf-8")
    config = Config(query_expansion_path=path and str(path))
    search = FlamehavenFileSearch(config=config, allow_offline=True)
    search.create_store("team")
    for name, text in DOCUMENTS.items():
        (folder / name).write_text(text, encoding="utf-8")
        search.upload_file(str(folder / name), store_name="team")
    return search


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
@pytest.mark.parametrize(
    "question, name",
    [
        ("How much vacation do I get?", "leave.txt"),
        ("Are vacations paid?", "leave.txt"),
        ("Where do sick notes go?", "doctor.txt"),
        ("\ud734\uac00\ub294?", "korean.txt"),
    ],
)
def test_found_by_a_synonym(tmp_path, mode, question, name):
    def first(synonyms):
        folder = tmp_path / str(bool(synonyms))
        folder.mkdir()
        found = _search(folder, synonyms).search(
            question, store_name="team", search_mode=mode
        )
        return [source["title"] for source in found["sources"][:1]]

    assert first(SYNONYMS) == [name]
    assert first(None) != [name]


def test_passages_for_an_ai_use_them_too(tmp_path):
    found = _search(tmp_path, SYNONYMS).find_passages(
        "\ud734\uac00\ub294?", store_name="team"
    )
    assert [p["title"] for p in found["passages"]] == ["korean.txt"]


def test_only_whole_words_count():
    expander = QueryExpander({"art": ["painting"], "sick note": ["certificate"]})
    assert expander.expand(["start"], "start of the party") == []
    assert expander.expand(["sick"], "note: he is sick") == []


def test_first_words_first_and_no_more_than_the_limit():
    expander = QueryExpander({"b": ["3", "4"], "a": ["1", "2"]}, max_extra=3)
    assert expander.expand(["a", "b"], "a b") == ["1", "2", "3"]


def test_file_with_a_byte_order_mark(tmp_path):
    path = tmp_path / "synonyms.json"
    path.write_text(json.dumps({"car": ["vehicle"]}), encoding="utf-8-sig")
    assert load_query_expander(str(path)).expand(["cars"], "cars") == ["vehicle"]
