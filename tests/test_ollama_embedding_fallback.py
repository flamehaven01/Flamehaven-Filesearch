"""
Ollama embeddings: long texts with the same start, and Ollama failing while the
index already holds its vectors. No server is needed; HTTP calls are replaced.
"""

import hashlib
from types import SimpleNamespace

import pytest

from flamehaven_filesearch.config import Config
from flamehaven_filesearch.core import FlamehavenFileSearch
from flamehaven_filesearch.engine.embedding_generator import (
    EmbeddingGenerator,
    OllamaEmbeddingProvider,
)

RENT = "Invoice for the March rent of the office. Payment is due on the first day. "
ASYNC = "The asyncio event loop schedules coroutines and callbacks in one thread. "


class FakeServer:
    """Answers the two Ollama endpoints with 768 values made from the prompt."""

    def __init__(self):
        self.down = False
        self.prompts = []
        self.requests = 0

    def get(self, url, **kwargs):
        names = ("embeddinggemma:latest", "nomic-embed-text:latest")
        return self._reply({"models": [{"name": name} for name in names]})

    def post(self, url, json, **kwargs):
        if self.down:
            raise ConnectionError("server is down")
        self.requests += 1
        self.prompts += json["input"]
        return self._reply({"embeddings": [self.vector(t) for t in json["input"]]})

    @staticmethod
    def vector(text):
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return [float(b) - 127.5 for b in digest] * 24

    @staticmethod
    def _reply(body):
        return SimpleNamespace(status_code=200, text="", json=lambda: body)


@pytest.fixture
def server(monkeypatch):
    requests = pytest.importorskip("requests")
    fake = FakeServer()
    monkeypatch.setattr(requests, "get", fake.get)
    monkeypatch.setattr(requests, "post", fake.post)
    return fake


def test_texts_with_the_same_start_get_their_own_vectors(server):
    provider = OllamaEmbeddingProvider()
    header = "Company handbook. " * 20
    first = provider.generate(header + "rent")
    second = provider.generate(header + "holidays")
    assert list(first) != list(second)


def test_repeated_text_is_served_from_the_cache(server):
    provider = OllamaEmbeddingProvider()
    provider.generate("same text")
    calls = len(server.prompts)
    provider.generate("same text")
    assert len(server.prompts) == calls


@pytest.fixture
def searcher(tmp_path, server):
    fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)
    fs.embedding_generator = OllamaEmbeddingProvider()

    def upload(name, text):
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        assert fs.upload_file(str(path), "default")["status"] == "success"

    fs.upload = upload
    return fs


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_search_still_works_when_ollama_stops(searcher, server, mode):
    searcher.upload("rent.txt", RENT * 3)
    searcher.upload("async.txt", ASYNC * 3)
    server.down = True
    result = searcher.search("asyncio coroutines", "default", search_mode=mode)
    assert result["status"] == "success"
    assert "async.txt" in result["sources"][0]["title"]


def test_substitute_vectors_are_never_as_long_as_those_of_a_model():
    """Vectors of another kind are told apart by their length."""
    assert EmbeddingGenerator.VECTOR_DIM % 128 != 0  # models: 384, 768, 1024...


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_search_works_after_one_upload_fell_back(searcher, server, mode):
    searcher.upload("rent.txt", RENT * 3)
    server.down = True
    searcher.upload("async.txt", ASYNC * 3)
    server.down = False
    result = searcher.search("asyncio coroutines", "default", search_mode=mode)
    assert result["status"] == "success"
