"""
A language model gets the passages that a program asking for passages gets, and the
vectors of a model that knows meaning count in every search. No server is needed.
"""

from types import SimpleNamespace

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch._retrieval import PASSAGES, estimated_tokens, spread
from flamehaven_filesearch.engine.embedding_generator import OllamaEmbeddingProvider
from flamehaven_filesearch.engine.llm_providers import create_llm_provider

FILLER = "The garden has apple trees, a pond and a shed for tools. "
# The words of the question stand in many places, the answer in one
DECOY = "The boiler stands in the cellar, and the boiler is blue. " + FILLER * 13
ANSWER = "Who repairs a broken boiler is the janitor, on any weekday. "
HOUSE = DECOY * 9 + FILLER * 20 + ANSWER + FILLER * 20
QUESTION = "boiler cellar blue: who fixes it?"


class Model:
    provider_name = "fake/model"

    def __init__(self):
        self.prompts = []

    def generate(self, prompt, max_tokens, temperature):
        self.prompts.append(prompt)
        return "an answer"

    def stream(self, prompt, max_tokens, temperature):
        self.prompts.append(prompt)
        yield "an answer"


class Meaning:
    """Knows that a holiday is a vacation, and nothing else."""

    KNOWS_MEANING = True
    vector_dim = 4

    def __init__(self):
        self.questions = []

    def generate(self, text, importance=None):
        if importance is not None:
            self.questions.append(text)
        near = "vacation" in text.lower() or "annual leave" in text.lower()
        return [1.0, 0.1, 0.0, 0.0] if near else [0.5, 0.0, 1.0, 0.2]

    def batch_generate(self, texts):
        return [self.generate(text) for text in texts]


def searcher(tmp_path, texts, generator=None, **settings):
    fs = FlamehavenFileSearch(config=Config(**settings), allow_offline=True)
    if generator:
        fs.embedding_generator = generator
    for name, text in texts.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
        assert fs.upload_file(str(tmp_path / name))["status"] == "success"
    return fs


def with_model(fs):
    fs._llm_provider, fs._use_provider_rag = Model(), True
    return fs._llm_provider


class TestTheModelGetsWhatAnAgentGets:
    @pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
    def test_an_answer_behind_the_first_passages(self, tmp_path, mode):
        fs = searcher(tmp_path, {"house.txt": HOUSE})
        passages = fs.find_passages(QUESTION)["passages"]
        assert any("janitor" in p["text"] for p in passages)
        assert not any("janitor" in p["text"] for p in passages[:5])
        model = with_model(fs)
        found = fs.search(QUESTION, search_mode=mode)
        assert "janitor" in model.prompts[0]
        assert len(found["sources"]) <= fs.config.max_sources
        assert len(found["evidence"]) == model.prompts[0].count("\nTitle: ")
        assert fs.config.max_sources < len(found["evidence"]) <= PASSAGES

    def test_also_when_the_answer_is_streamed(self, tmp_path):
        fs = searcher(tmp_path, {"house.txt": HOUSE})
        model = with_model(fs)
        assert "".join(fs.search_stream(QUESTION)) == "an answer"
        assert "janitor" in model.prompts[0]

    def test_no_passage_twice(self, tmp_path):
        fs = searcher(tmp_path, {"house.txt": HOUSE, "short.txt": ANSWER * 2})
        model = with_model(fs)
        fs.search(QUESTION, search_mode="hybrid")
        assert model.prompts[0].count("Title: short.txt") == 1

    def test_keys_in_further_passages_are_hidden(self, tmp_path):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        text = HOUSE.replace("the janitor", f"the janitor {key}")
        fs = searcher(tmp_path, {"house.txt": text})
        model = with_model(fs)
        fs.search(QUESTION)
        assert "janitor" in model.prompts[0]
        assert key not in model.prompts[0]


class TestWhatTheModelCanRead:
    def test_a_small_model_gets_fewer_but_never_less_than_before(self, tmp_path):
        fs = searcher(tmp_path, {"house.txt": HOUSE})
        counts = []
        for tokens in (100, 4096, 128_000):
            fs.config.llm_context_tokens = tokens
            with_model(fs)
            # the best documents, as max_sources says, whatever the setting
            counts.append(len(fs.search(QUESTION)["evidence"]))
        assert 1 <= counts[0] <= fs.config.max_sources
        assert counts[0] < counts[1] < counts[2] <= PASSAGES

    def test_the_prompt_fits_into_the_context(self, tmp_path):
        korean = "\ubcf4\uc77c\ub7ec\ub294 \uc9c0\ud558\uc2e4\uc5d0 \uc788\ub2e4. "
        fs = searcher(
            tmp_path, {"ko.txt": korean * 1500}, llm_provider="ollama", api_key=None
        )
        model = with_model(fs)
        fs.search("\ubcf4\uc77c\ub7ec\ub294 \uc5b4\ub514")
        assert estimated_tokens(model.prompts[0]) + 1024 <= fs.config.context_tokens()

    @pytest.mark.parametrize(
        "provider, tokens",
        [("ollama", 8192), ("vllm", 4096), ("openai", 128_000)],
    )
    def test_by_provider(self, provider, tokens, monkeypatch):
        assert Config(llm_provider=provider).context_tokens() == tokens
        monkeypatch.setenv("LLM_CONTEXT_TOKENS", "32000")
        assert Config.from_env().context_tokens() == 32000

    def test_ollama_is_asked_for_that_much(self, monkeypatch):
        httpx = pytest.importorskip("httpx")
        sent = []

        def post(url, json, timeout):
            sent.append(json)
            return SimpleNamespace(
                raise_for_status=lambda: None, json=lambda: {"response": "yes"}
            )

        monkeypatch.setattr(httpx, "post", post)
        config = Config(llm_provider="ollama", llm_context_tokens=12345)
        assert create_llm_provider(config).generate("why?", 10, 0.5) == "yes"
        assert sent[0]["options"]["num_ctx"] == 12345


class TestVectorsThatKnowMeaning:
    TEXTS = {
        "leave.txt": "Everybody has 28 days of annual leave, asked for in writing. "
        * 3,
        "trips.txt": "How many buses are there for the trip to the lake? " * 3,
        "rooms.txt": "How do I get a room? Ask at the desk. Many rooms are free. " * 3,
    }
    QUESTION = "How many vacation days do I get?"

    def test_hybrid_finds_it(self, tmp_path):
        meaning = Meaning()
        texts = {"leave.txt": self.TEXTS["leave.txt"].replace("days of ", "")}
        texts["trips.txt"] = self.TEXTS["trips.txt"].replace("How many", "Are there")
        # "there" is a word of the other document: one common word must not decide
        question = "Is there vacation?"
        found = searcher(tmp_path, texts).search(question, search_mode="hybrid")
        assert found["sources"][0]["title"].startswith("trips.txt")
        fs = searcher(tmp_path, texts, meaning)
        found = fs.search(question, search_mode="hybrid")
        assert found["sources"][0]["title"].startswith("leave.txt")
        assert "28" in found["answer"]

    def test_passages_find_it_too(self, tmp_path):
        text = {"leave.txt": "Everybody has 28 of annual leave. " * 4}
        fs = searcher(tmp_path, {**text, "trips.txt": self.TEXTS["trips.txt"]})
        assert fs.find_passages("vacation")["passages"] == []
        fs = searcher(
            tmp_path, {**text, "trips.txt": self.TEXTS["trips.txt"]}, Meaning()
        )
        first = fs.find_passages("vacation")["passages"][0]
        assert first["title"] == "leave.txt"

    def test_the_model_reads_the_question_as_it_was_asked(self, tmp_path):
        meaning = Meaning()
        fs = searcher(tmp_path, self.TEXTS, meaning)
        for ask in (fs.search, fs.find_passages):
            meaning.questions.clear()
            ask(
                self.QUESTION, **({"search_mode": "hybrid"} if ask == fs.search else {})
            )
            assert meaning.questions == [self.QUESTION]

    def test_differences_count_not_heights(self):
        ranked = [{"id": i, "score": s} for i, s in enumerate((0.6, 0.55, 0.5))]
        assert [round(h["score"], 2) for h in spread(ranked)] == [1.0, 0.5, 0.0]
        assert spread([]) == []


@pytest.fixture
def ollama(monkeypatch):
    requests = pytest.importorskip("requests")
    from tests.test_ollama_embedding_fallback import FakeServer

    fake = FakeServer()
    monkeypatch.setattr(requests, "get", fake.get)
    monkeypatch.setattr(requests, "post", fake.post)
    monkeypatch.setenv("EMBEDDING_PROVIDER", "ollama")
    return fake


class TestOllamaVectors:
    def test_documents_and_questions_begin_as_the_model_was_trained(self, ollama):
        provider = OllamaEmbeddingProvider("nomic-embed-text:latest")
        provider.generate("a text")
        provider.generate("a question", importance=lambda word: 1.0)
        assert ollama.prompts[-2:] == [
            "search_document: a text",
            "search_query: a question",
        ]
        assert OllamaEmbeddingProvider("other")._prompt("x", True) == "x"

    def test_a_document_needs_few_requests(self, ollama, tmp_path):
        fs = searcher(tmp_path, {"house.txt": HOUSE}, None, embedding_provider="ollama")
        passages = len(fs._atom_store_docs["default"])
        assert passages > 10
        # which length the vectors have, the document, and all its passages
        assert ollama.requests <= 3

    def test_a_restart_computes_nothing_again(self, ollama, tmp_path):
        saved = {
            "embedding_provider": "ollama",
            "persist_path": str(tmp_path / "index"),
        }
        first = searcher(tmp_path, {"house.txt": HOUSE}, None, **saved)
        before = len(first.chronos_grid._vector_essences)
        ollama.prompts.clear()
        again = searcher(tmp_path, {}, None, **saved)
        assert len(again.chronos_grid._vector_essences) == before
        assert ollama.prompts == ["test"]  # only which length they have

    def test_substitutes_are_not_kept(self, ollama, tmp_path):
        saved = {
            "embedding_provider": "ollama",
            "persist_path": str(tmp_path / "index"),
        }
        fs = searcher(tmp_path, {"one.txt": ANSWER * 2}, None, **saved)
        kept = len(fs._vector_file.read())
        ollama.down = True
        (tmp_path / "two.txt").write_text(DECOY, encoding="utf-8")
        assert fs.upload_file(str(tmp_path / "two.txt"))["status"] == "success"
        assert len(fs._vector_file.read()) == kept
        assert fs.search("boiler", search_mode="hybrid")["sources"]


@pytest.mark.parametrize(
    "model, korean",
    [
        ("embeddinggemma", True),
        ("nomic-embed-text:latest", False),
        ("nomic-embed-text-v2-moe", True),
    ],
)
def test_an_english_model_is_not_asked_about_korean(model, korean):
    provider = OllamaEmbeddingProvider(model)
    assert provider.understands("\uc5f0\ucc28 \ud734\uac00 policy") is korean
    assert provider.understands("caf\u00e9 opening hours")
