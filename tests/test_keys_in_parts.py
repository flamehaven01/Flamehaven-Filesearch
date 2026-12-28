"""A key that is cut into several passages stays hidden in all of them."""

import json
import random
import time

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch.guard import hide_keys

SIGNS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
LINES = ["".join(random.Random(i).choices(SIGNS, k=64)) for i in range(25)]
BEGIN, END = (f"-----{word} RSA PRIVATE " + "KEY-----" for word in ("BEGIN", "END"))
PROSE = "The harbour server keeps its deployment settings in this file. " * 6
TITLE = "harbour deployment key"
SHOWN = 8  # so many characters of a key in a row must not be seen


def _document(line_break="\n"):
    key = line_break.join([BEGIN, *LINES, END])
    return f"{PROSE}\n\n# Harbour key\n\n{TITLE}\n\n{key}\n\n{PROSE}"


def _leaks(answer):
    """Lines of the key of which a part stands in the answer."""
    if isinstance(answer, dict):
        asked = ("query", "searched", "refined_query", "search_intent", "missing_words")
        answer = {k: v for k, v in answer.items() if k not in asked}
    text = json.dumps(answer, default=str)
    return [
        line
        for line in LINES
        if any(line[i : i + SHOWN] in text for i in range(len(line) - SHOWN + 1))
    ]


class Model:
    provider_name = "stand-in"

    def __init__(self):
        self.prompts = []

    def generate(self, prompt, max_tokens, temperature):
        self.prompts.append(prompt)
        return "ok"

    def stream(self, prompt, max_tokens, temperature):
        yield self.generate(prompt, max_tokens, temperature)


@pytest.fixture(params=["a.txt", "note.md", "account.txt"])
def fs(request, tmp_path):
    """The key as a file, in a note, and on one line as in the files of Google."""
    config = Config(api_key=None, obsidian_light_mode=request.param == "note.md")
    fs = FlamehavenFileSearch(config=config, allow_offline=True)
    path = tmp_path / request.param
    text = _document("\\n" if request.param == "account.txt" else "\n")
    path.write_text(text, encoding="utf-8")
    assert fs.upload_file(str(path))["status"] == "success"
    return fs


# The second question is a line of the key: it leads to a passage from its middle
QUESTIONS = [
    pytest.param(TITLE, id="title"),
    pytest.param(LINES[12], id="line of the key"),
]


@pytest.mark.parametrize("question", QUESTIONS)
def test_passages(fs, question):
    found = fs.find_passages(question)
    assert found["passages"]
    assert not _leaks(found)


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
@pytest.mark.parametrize("question", QUESTIONS)
def test_answer_without_a_model(fs, question, mode):
    found = fs.search(question, search_mode=mode)
    assert found["status"] == "success" and found["answer"]
    assert not _leaks(found)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("question", QUESTIONS)
def test_prompt(fs, question, stream):
    fs._llm_provider, fs._use_provider_rag = Model(), True
    list(fs.search_stream(question)) if stream else fs.search(question)
    (prompt,) = fs._llm_provider.prompts
    documents = prompt.rpartition("Question: ")[0]
    assert "harbour" in documents or "removed]" in documents
    assert not _leaks(documents)


@pytest.mark.parametrize("model", [False, True])
def test_the_section_asked_for(tmp_path, model):
    fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)
    key = "\n".join([BEGIN, *LINES[:4], END])
    path = tmp_path / "Harbour Report.txt"
    path.write_text(
        f"Harbour Report\n\nAbstract\n{PROSE}\n\n1 Introduction\n{PROSE * 4}\n\n"
        f"2 Conclusion\nThe harbour works.\n{key}\n",
        encoding="utf-8",
    )
    fs.upload_file(str(path))
    if model:
        fs._llm_provider, fs._use_provider_rag = Model(), True
    found = fs.search("What is the conclusion of the Harbour Report?")
    text = fs._llm_provider.prompts[0] if model else found["answer"]
    assert "The harbour works. [private key removed]" in " ".join(text.split())
    assert not _leaks(text)


def test_a_key_without_spaces_that_is_cut_in_two():
    key = "sk-ant-api03-" + "a1B2c3D4" * 6
    document = f"The key is {key}. Keep it."
    for cut in range(20, 50):
        for part in (document[:cut], document[cut:]):
            shown = hide_keys(part, document)
            assert not any(
                key[i : i + SHOWN] in shown for i in range(len(key) - SHOWN + 1)
            )


def test_the_rest_of_the_document_stays():
    document = _document()
    assert hide_keys(PROSE, document) == PROSE
    hidden = hide_keys(document)
    assert hidden.count(PROSE) == 2 and TITLE in hidden and not _leaks(hidden)
    text = f"A file that begins with {BEGIN} has a key in it. {PROSE}"
    assert hide_keys(text) == text


def test_a_key_without_its_last_line():
    hidden = hide_keys("\n".join([BEGIN, *LINES, "", PROSE]))
    assert not _leaks(hidden) and PROSE in hidden


def test_text_beside_a_hit(fs):
    hit = {"uri": "local://default/a.png", "vision_text": f"{BEGIN}\n{LINES[0]}"}
    ((shown, score),) = fs._hits_without_keys("default", [(hit, 0.5)])
    assert score == 0.5 and shown["vision_text"] == "[private key removed]"


def test_other_kinds_of_private_keys():
    body = "\n".join(LINES)
    for kind in ("", "EC ", "OPENSSH ", "ENCRYPTED "):
        key = (
            f"-----BEGIN {kind}PRIVATE " + f"KEY-----\n{body}\n-----END {kind}PRIVATE "
        )
        assert not _leaks(hide_keys(key + "KEY-----"))
    pgp = (
        "-----BEGIN PGP PRIVATE "
        + f"KEY BLOCK-----\nVersion: GnuPG v2 (Linux)\n\n{body}"
    )
    assert not _leaks(hide_keys(f"{pgp}\n-----END PGP PRIVATE " + "KEY BLOCK-----"))


@pytest.mark.parametrize("piece", [BEGIN, "sk-", "sk-a1", "xoxb-", BEGIN + LINES[0]])
def test_the_time_grows_with_the_length_only(piece):
    text = piece * (1_000_000 // len(piece))
    start = time.perf_counter()
    hide_keys("a short passage", text)
    hide_keys(text)
    assert time.perf_counter() - start < 10
