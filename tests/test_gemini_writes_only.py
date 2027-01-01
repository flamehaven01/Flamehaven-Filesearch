"""The API server with Gemini: documents stay here, Gemini writes the answer."""

import sys
import types

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch import api as api_module


class FakeModels:
    def __init__(self):
        self.asked = []
        self.text = "The fee is 12 euros."

    def generate_content(self, model, contents, config):
        self.asked.append((model, contents, config))
        return types.SimpleNamespace(
            text=self.text, candidates=[types.SimpleNamespace(finish_reason="STOP")]
        )

    def generate_content_stream(self, model, contents, config):
        self.asked.append((model, contents, config))
        for piece in ("The fee ", "is 12 euros."):
            yield types.SimpleNamespace(text=piece)


@pytest.fixture
def google(monkeypatch):
    """The package of Google, with no more than what the provider may use."""
    models = FakeModels()
    genai = types.ModuleType("google.genai")
    genai.types = types.ModuleType("google.genai.types")
    genai.types.GenerateContentConfig = lambda **given: given
    genai.Client = lambda **given: types.SimpleNamespace(models=models)
    package = types.ModuleType("google")
    package.genai = genai
    monkeypatch.setitem(sys.modules, "google", package)
    monkeypatch.setitem(sys.modules, "google.genai", genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", genai.types)
    return models


def with_a_document(tmp_path, **settings):
    searcher = FlamehavenFileSearch(
        config=Config(api_key="key", **settings), keep_documents_here=True
    )
    for name, text in (
        ("fees.txt", "The late fee of the library is 12 euros."),
        ("garden.txt", "Tomatoes need sun and a lot of water."),
    ):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        assert searcher.upload_file(str(path), "default")["status"] == "success"
    return searcher


def test_gemini_gets_the_passages_and_writes_the_answer(google, tmp_path):
    searcher = with_a_document(tmp_path)
    assert google.asked == []  # an upload sends nothing
    found = searcher.search("How much is the late fee of the library?")
    assert found["answer"] == "The fee is 12 euros."
    assert found["sources"][0]["title"] == "fees.txt"
    assert found["model"] == "gemini/" + searcher.config.default_model
    ((model, prompt, _),) = google.asked
    assert model == searcher.config.default_model
    assert "late fee of the library is 12 euros" in prompt


def test_streamed(google, tmp_path):
    searcher = with_a_document(tmp_path)
    answer = "".join(searcher.search_stream("How much is the late fee?"))
    assert answer == "The fee is 12 euros."


def test_gemini_has_room_to_think(google, tmp_path):
    with_a_document(tmp_path).search("How much is the late fee?", max_tokens=100)
    assert google.asked[0][2]["max_output_tokens"] > 1000


def test_an_empty_answer_is_an_error(google, tmp_path):
    searcher = with_a_document(tmp_path)
    google.text = None
    found = searcher.search("How much is the late fee?")
    assert found["status"] == "error" and found["provider_failed"]


def test_documents_are_there_after_a_restart(google, tmp_path):
    folder = str(tmp_path / "index")
    with_a_document(tmp_path, persist_path=folder)
    again = FlamehavenFileSearch(
        config=Config(api_key="key", persist_path=folder), keep_documents_here=True
    )
    assert again.search("late fee of the library")["sources"][0]["title"] == "fees.txt"


def test_without_the_package_of_google_answers_are_passages(monkeypatch, tmp_path):
    for name in ("google", "google.genai"):
        monkeypatch.setitem(sys.modules, name, None)
    searcher = with_a_document(tmp_path)
    found = searcher.search("late fee of the library")
    assert searcher._llm_provider is None and "12 euros" in found["answer"]


def test_offline_never_asks_gemini(google, tmp_path):
    searcher = FlamehavenFileSearch(config=Config(api_key="key"), allow_offline=True)
    path = tmp_path / "fees.txt"
    path.write_text("The late fee is 12 euros.", encoding="utf-8")
    searcher.upload_file(str(path), "default")
    searcher.search("late fee")
    assert google.asked == []


def test_the_server_uses_it(google, monkeypatch, client):
    monkeypatch.setenv("GEMINI_API_KEY", "key")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    api_module.initialize_services(force=True)
    sent = client.post(
        "/api/upload/single",
        files={"file": ("fees.txt", b"The late fee of the library is 12 euros.")},
        data={"store": "fees"},
    )
    assert sent.status_code == 200, sent.text
    found = client.post(
        "/api/search", json={"query": "late fee of the library", "store": "fees"}
    ).json()
    assert found["answer"] == "The fee is 12 euros."
    health = client.get("/health").json()
    assert health["llm_model"].startswith("gemini/")


def test_health_names_no_model_when_there_is_none(monkeypatch, public_client):
    for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    api_module.initialize_services(force=True)
    assert public_client.get("/health").json()["llm_model"] is None
