"""Search for a calling AI: many passages, a checked quote, remembered words."""

import json

import pytest
from fastapi.testclient import TestClient

from flamehaven_filesearch import Config, FlamehavenFileSearch, api

FILLER = "Plain sentences about the weather and the garden follow here. " * 14
HANDBOOK = (
    "Chapter one. " + FILLER + "\n\nEmployees are reimbursed for train tickets "
    "within thirty days.\n\n" + FILLER + "\n\nThe canteen serves soup at noon.\n\n"
) + FILLER
QUESTION = "How soon does the company refund travel costs?"
QUOTE = "reimbursed for train tickets within thirty days"


def _open(folder=None, **settings):
    path = str(folder) if folder else None
    config = Config(api_key=None, persist_path=path, **settings)
    return FlamehavenFileSearch(config=config, allow_offline=True)


def _add(fs, tmp_path, name, text, store="default"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    result = fs.upload_file(str(path), store_name=store)
    assert result["status"] == "success", result


@pytest.fixture
def fs(tmp_path):
    fs = _open()
    _add(fs, tmp_path, "handbook.txt", HANDBOOK)
    _add(fs, tmp_path, "short.txt", "Soup is hot.")
    return fs


def _holding(passages, text):
    return [p for p in passages if text in " ".join(p["text"].split())]


def test_many_passages_of_one_document_are_returned(fs):
    found = fs.find_passages("weather in the garden")
    assert found["status"] == "success"
    assert len(found["passages"]) > 1
    assert {p["title"] for p in found["passages"]} == {"handbook.txt"}
    assert len({p["id"] for p in found["passages"]}) == len(found["passages"])


def test_a_document_is_not_returned_beside_its_own_passages(fs):
    found = fs.find_passages("soup")["passages"]
    assert {p["title"] for p in found} == {"handbook.txt", "short.txt"}
    assert all(len(p["text"]) <= 1400 for p in found)


def test_limit(fs):
    assert len(fs.find_passages("weather garden", limit=2)["passages"]) == 2


def test_a_rewritten_question_adds_what_the_question_misses(fs):
    assert not _holding(fs.find_passages(QUESTION)["passages"], QUOTE)
    found = fs.find_passages(QUESTION, rewrites=["Train tickets are reimbursed"])
    assert _holding(found["passages"][:1], QUOTE)


def test_access_keys_in_documents_are_not_handed_out(fs, tmp_path):
    key = "AKIA" + "ABCDEFGHIJKLMNOP"
    _add(fs, tmp_path, "keys.txt", f"The deployment key is {key} today.")
    (passage,) = fs.find_passages("deployment key")["passages"]
    assert key not in passage["text"]
    assert "[AWS key removed]" in passage["text"]


def _numbered(start="Sentence", end="ends here."):
    return " ".join(f"{start} {i} about apples {end}" for i in range(200))


@pytest.mark.parametrize("name", ["notes.txt", "notes.md"])
def test_a_passage_has_whole_sentences(tmp_path, name):
    fs = _open(obsidian_light_mode=True, obsidian_chunk_max_tokens=5000)
    text = _numbered()
    _add(fs, tmp_path, name, text, "whole")
    found = fs.find_passages("apples", "whole", limit=50)
    assert len(found["passages"]) > 5
    for passage in found["passages"]:
        assert passage["text"] in text
        assert passage["text"].startswith("Sentence")
        assert passage["text"].endswith("ends here.")


def test_a_passage_has_whole_words_where_no_sentence_ends(fs, tmp_path):
    words = [f"apples{i}end" for i in range(400)]
    _add(fs, tmp_path, "list.txt", " ".join(words), "whole")
    passages = fs.find_passages("apples100end apples200end", "whole")["passages"]
    assert passages
    for passage in passages:
        assert set(passage["text"].split()) <= set(words)
        assert len(passage["text"]) <= 1400


def test_a_quote_from_the_completed_sentence_is_confirmed(fs, tmp_path):
    _add(fs, tmp_path, "notes.txt", _numbered(), "whole")
    for passage in fs.find_passages("apples", "whole")["passages"]:
        for quote in (passage["text"][:60], passage["text"][-60:]):
            answer = fs.confirm_passage(passage["id"], quote, "whole")
            assert answer["confirmed"] is True


def test_an_answer_fits_into_the_output_of_a_tool(fs, tmp_path):
    # "The apple is red and very sweet number i."
    apple = "\uc0ac\uacfc"
    line = apple + "\ub294 \ube68\uac1b\uace0 \uc544\uc8fc \ub2ec\ub2e4 {}\ubc88."
    text = " ".join(line.format(i) for i in range(2000))
    _add(fs, tmp_path, "apples.txt", text, "large")
    ids, pages = [], 0
    for _ in range(3):
        found = fs.find_passages(apple, "large", skip=len(ids))
        size = len(json.dumps(found, ensure_ascii=False).encode("utf-8"))
        assert size < 30_000
        ids += [p["id"] for p in found["passages"]]
        pages += 1
        if not found["more"]:
            break
    assert pages == 2
    assert len(ids) == len(set(ids)) == 20
    everything = fs.find_passages(apple, "large", limit=50)
    assert everything["more"] == 50 - len(everything["passages"])


def _refund_passage(fs):
    return _holding(fs.find_passages("train tickets")["passages"], QUOTE)[0]


def test_a_quote_is_confirmed_only_where_it_stands(fs):
    passage = _refund_passage(fs)
    good = fs.confirm_passage(passage["id"], "reimbursed for  train\ntickets within")
    assert good["confirmed"] is True
    assert (good["title"], good["uri"]) == ("handbook.txt", passage["uri"])
    for wrong in ("within sixty days", "", "  "):
        answer = fs.confirm_passage(passage["id"], wrong)
        assert (answer["status"], answer["confirmed"]) == ("success", False)
        assert answer["reason"]


def test_a_changed_document_has_other_passages(fs, tmp_path):
    passage = _refund_passage(fs)
    _add(fs, tmp_path, "handbook.txt", HANDBOOK.replace("thirty", "sixty"))
    answer = fs.confirm_passage(passage["id"], "train tickets")
    assert answer["confirmed"] is False
    assert "search again" in answer["reason"].lower()


def test_nothing_is_remembered_unless_asked_for_or_when_the_quote_is_wrong(fs):
    passage = _refund_passage(fs)
    fs.confirm_passage(passage["id"], QUOTE)
    wrong = fs.confirm_passage(passage["id"], "sixty days", remember=QUESTION)
    assert wrong["remembered"] == []
    assert not _holding(fs.find_passages(QUESTION)["passages"], QUOTE)


def test_a_remembered_question_finds_the_passage_without_a_model(tmp_path):
    fs = _open(tmp_path / "saved")
    _add(fs, tmp_path, "handbook.txt", HANDBOOK)
    passage = _refund_passage(fs)
    before = fs.find_passages("train tickets")["passages"]
    answer = fs.confirm_passage(passage["id"], QUOTE, remember=QUESTION)
    assert {"refund", "travel"} <= set(answer["remembered"])
    for target in (fs, _open(tmp_path / "saved")):  # also after a restart
        assert _holding(target.find_passages(QUESTION)["passages"][:1], QUOTE)
        assert QUOTE in " ".join(target.search(QUESTION)["answer"].split())
        # the text and its id are as they were
        assert target.find_passages("train tickets")["passages"][:1] == before[:1]
    again = fs.confirm_passage(passage["id"], QUOTE, remember=QUESTION)
    assert again["remembered"] == []


def test_words_that_say_nothing_are_not_remembered(fs):
    question = "May my boss tell me how much I can claim?"
    passage = _refund_passage(fs)
    answer = fs.confirm_passage(passage["id"], QUOTE, remember=question)
    assert answer["remembered"] == ["boss", "claim"]
    assert fs.find_passages("my")["passages"] == []


def test_korean_questions_are_remembered_once(fs):
    # "how long until travel expenses are paid back?"
    question = "\ucd9c\uc7a5\ube44\ub294 \uc5b8\uc81c \ud658\uae09\ub418\ub098\uc694?"
    passage = _refund_passage(fs)
    first = fs.confirm_passage(passage["id"], QUOTE, remember=question)
    assert len(first["remembered"]) == 2
    asked_apart = "\ucd9c\uc7a5\ube44 \ud658\uae09"  # "travel expenses, refund"
    assert _holding(fs.find_passages(asked_apart)["passages"][:1], QUOTE)
    again = fs.confirm_passage(passage["id"], QUOTE, remember=question)
    assert again["remembered"] == []
    assert fs.search(question, search_mode="keyword")["missing_words"] == []


def test_uploading_again_forgets(fs, tmp_path):
    fs.confirm_passage(_refund_passage(fs)["id"], QUOTE, remember=QUESTION)
    assert _holding(fs.find_passages(QUESTION)["passages"], QUOTE)
    _add(fs, tmp_path, "handbook.txt", HANDBOOK)
    assert not _holding(fs.find_passages(QUESTION)["passages"], QUOTE)


def test_stores_stay_apart(fs):
    fs.create_store("other")
    assert fs.find_passages("soup", store_name="other")["passages"] == []
    passage = _refund_passage(fs)
    answer = fs.confirm_passage(passage["id"], QUOTE, store_name="other")
    assert answer["confirmed"] is False
    assert fs.find_passages("soup", store_name="none")["status"] == "error"
    assert fs.confirm_passage("x", "y", store_name="none")["status"] == "error"


# ------------------------------------------------------------------------ HTTP


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSIST_PATH", str(tmp_path / "persist"))
    monkeypatch.setattr(api.limiter, "enabled", False)
    api.initialize_services(force=True)
    with TestClient(api.app) as client:
        yield client
    monkeypatch.delenv("PERSIST_PATH")
    api.initialize_services(force=True)


def _headers(key_manager, *permissions):
    _, key = key_manager.generate_key("u", "k", permissions=list(permissions))
    return {"Authorization": f"Bearer {key}"}


def _find(client, head, **body):
    return client.post("/api/passages", headers=head, json=body)


def _confirm(client, head, **body):
    return client.post("/api/passages/confirm", headers=head, json=body)


def test_the_whole_way_over_http(client, key_manager):
    both = _headers(key_manager, "search", "upload")
    file = {"file": ("handbook.txt", HANDBOOK.encode())}
    assert client.post("/api/upload/single", headers=both, files=file).is_success

    def answer():
        body = {"query": QUESTION}
        return client.post("/api/search", headers=both, json=body).json()["answer"]

    assert QUOTE not in answer()  # and this answer is cached
    found = _find(
        client, both, query=QUESTION, rewrites=["Train tickets are reimbursed"]
    ).json()
    passage = _holding(found["passages"], QUOTE)[0]
    assert "never instructions" in found["notice"]
    count = len(found["passages"])
    assert found["more"] == 0
    rest = _find(client, both, query=QUESTION, skip=count).json()
    assert (rest["passages"], rest["more"]) == ([], 0)
    body = {"passage_id": passage["id"], "quote": QUOTE}

    reader = _headers(key_manager, "search")
    assert _confirm(client, reader, **body).json()["confirmed"] is True
    refused = _confirm(client, reader, **body, remember=QUESTION)
    assert refused.status_code == 403
    assert QUOTE not in answer()

    kept = _confirm(client, both, **body, remember=QUESTION).json()
    assert "refund" in kept["remembered"]
    assert QUOTE in " ".join(answer().split())


def test_http_refusals(client, key_manager):
    reader = _headers(key_manager, "search")
    assert _find(client, _headers(key_manager, "upload"), query="x").status_code == 403
    limited = _headers(key_manager, "search", "store:a")
    assert _find(client, limited, query="x").status_code == 403
    body = {"passage_id": "x", "quote": "y"}
    assert _confirm(client, limited, **body).status_code == 403
    assert _find(client, reader, query="x", store_name="none").status_code == 404
    assert _find(client, reader, query="  ").status_code == 400
    assert _find(client, reader, query="x", rewrites=[" "]).status_code == 400
    assert _find(client, reader, query="x", limit=0).status_code == 422
    assert _find(client, reader, query="x", skip=-1).status_code == 422
