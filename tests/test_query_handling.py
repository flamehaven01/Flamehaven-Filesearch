"""
What happens to a question before the search, and to names that do not exist.
"""

import pytest

from flamehaven_filesearch.config import Config
from flamehaven_filesearch.core import FlamehavenFileSearch
from flamehaven_filesearch.engine import IntentRefiner
from flamehaven_filesearch.engine.hybrid_search import BM25

# Korean text, written with chr() because the sources are ASCII only
RECEIPT = chr(0xC601) + chr(0xC218) + chr(0xC99D)
TOPIC = chr(0xC740)  # particle after a consonant
FROM = chr(0xC5D0) + chr(0xC11C)
SUBMIT = chr(0xC81C) + chr(0xCD9C)


@pytest.fixture
def fs(tmp_path):
    return FlamehavenFileSearch(
        config=Config(api_key=None, persist_path=str(tmp_path / "index")),
        allow_offline=True,
    )


def _add(fs, tmp_path, name, text, store="default"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    assert fs.upload_file(str(path), store_name=store)["status"] == "success"


class TestRefiner:
    @pytest.mark.parametrize(
        "query, kept",
        [
            ("changes in v2.5.7", "v2.5.7"),
            ("chapter 5 summary", "5"),
            ("open config.yaml please", "config.yaml"),
            ("error code E-1042?", "e-1042"),
            ("value of max_tokens", "max_tokens"),
        ],
    )
    def test_numbers_and_names_survive(self, query, kept):
        assert kept in IntentRefiner().refine_intent(query).refined_query.split()

    def test_correct_word_is_not_called_a_typo(self):
        intent = IntentRefiner().refine_intent("pdf config json")
        assert intent.is_corrected is False
        assert intent.correction_suggestions == []

    def test_filter_syntax_is_not_searched_as_text(self):
        intent = IntentRefiner().refine_intent(
            "budget type:pdf size:>10MB after:2024-01"
        )
        assert intent.refined_query == "budget"
        assert intent.metadata_filters["type"] == "pdf"
        assert intent.metadata_filters["size"] == {
            "operator": ">",
            "value": 10,
            "unit": "MB",
        }

    def test_file_type_adds_no_words(self):
        intent = IntentRefiner().refine_intent("budget .pdf")
        assert intent.refined_query == "budget pdf"
        assert intent.file_extensions == ["pdf"]

    def test_question_of_stopwords_only_is_kept(self):
        assert IntentRefiner().refine_intent("what is it").refined_query == "what is it"

    def test_statistics_work_after_a_reset(self):
        class Expander:
            def expand(self, keywords, full_query=""):
                return ["extra"]

        refiner = IntentRefiner(expander=Expander())
        refiner.reset_stats()
        refiner.refine_intent("budget")
        assert refiner.get_stats()["expanded_queries"] == 1


class TestKoreanWords:
    def test_particle_does_not_hide_a_word(self):
        assert BM25._tokenize(RECEIPT + TOPIC) == BM25._tokenize(RECEIPT)
        assert BM25._tokenize(RECEIPT + FROM) == [RECEIPT[:2], RECEIPT[1:]]

    def test_particle_after_a_latin_name(self):
        assert BM25._tokenize("API" + TOPIC) == ["api"]

    def test_short_word_is_left_alone(self):
        apple = chr(0xC0AC) + chr(0xACFC)  # ends like a particle
        assert BM25._tokenize(apple) == [apple]

    @pytest.mark.parametrize("mode", ["keyword", "hybrid"])
    @pytest.mark.parametrize(
        "question, text",
        [
            # refund period, written together and apart
            (
                "\ud658\ubd88\uae30\uac04",
                "\ud658\ubd88 \uae30\uac04\uc740 7\uc77c\uc785\ub2c8\ub2e4",
            ),
            (
                "\ud658\ubd88 \uae30\uac04\uc774 \uc5b8\uc81c\uae4c\uc9c0\uc778\uac00\uc694",
                "\ud658\ubd88\uae30\uac04: 7\uc77c",
            ),
            # part of a long name, which has a syllable that also makes verbs
            (
                "\ud574\uc591\ub300\ud559\uad50",
                "\ud55c\uad6d\ud574\uc591\ub300\ud559\uad50\uc5d0\uc11c \ubc30\uc6e0\ub2e4",
            ),
            (
                "\ud574\uc6b4\ub300 \ud638\ud154",
                "\ubd80\uc0b0\ud574\uc6b4\ub300\ud638\ud154 \uc548\ub0b4",
            ),
        ],
    )
    def test_words_written_together_or_apart(self, fs, tmp_path, mode, question, text):
        _add(fs, tmp_path, "a.txt", text)
        _add(
            fs,
            tmp_path,
            "b.txt",
            "\uc810\uc2ec \uba54\ub274\ub294 \ub9e4\uc8fc \uc6d4\uc694\uc77c\uc5d0 \ubc14\ub01d\ub2c8\ub2e4",
        )
        result = fs.search(question, search_mode=mode)
        assert result["sources"][0]["title"] == "a.txt"
        assert result["missing_words"] == []
        assert not result.get("low_confidence")

    def test_long_verb_counts_less_than_its_pairs(self):
        # "to send a parcel": the verb is three pairs of syllables, the noun one
        weights = BM25()._weights("\ud0dd\ubc30 \ubcf4\ub0b4\ub824\uba74")
        assert len(weights) == 4
        assert weights["\ud0dd\ubc30"] == 1
        assert sum(weights.values()) == pytest.approx(1 + 3**0.5)

    def test_search_finds_the_other_form(self, fs, tmp_path):
        _add(fs, tmp_path, "a.txt", f"{RECEIPT}{TOPIC} {SUBMIT}")
        _add(fs, tmp_path, "b.txt", "something else")
        result = fs.search(RECEIPT + FROM)
        assert [s["title"] for s in result["sources"]] == ["a.txt"]


class TestWordForms:
    @pytest.mark.parametrize(
        "question, text",
        [
            ("How do guests register?", "The guest registers at the desk"),
            ("change the batteries", "Changing a battery takes a minute"),
            ("which planned trips stopped", "We plan to stop the trip"),
            (
                "\ud658\ubd88\ud558\ub824\uba74",
                "\ud658\ubd88\uc740 7\uc77c \uc548\uc5d0",
            ),
            (
                "\uc810\uac80\ud558\ub294 \ub3d9\uc548",
                "\uc815\uae30 \uc810\uac80\uc785\ub2c8\ub2e4",
            ),
            (
                "\uc2e0\uccad\ud574\uc57c \ud558\ub098\uc694",
                "\uc2e0\uccad\ud569\ub2c8\ub2e4",
            ),
        ],
    )
    def test_forms_of_a_word_are_the_same_word(self, question, text):
        assert set(BM25._tokenize(question)) & set(BM25._tokenize(text))

    def test_different_words_stay_different(self):
        for one, other in [
            ("class", "clash"),
            ("status", "state"),
            ("k8s", "k8"),
            ("bus", "but"),
            ("sing", "sin"),
        ]:
            assert BM25._tokenize(one) != BM25._tokenize(other)


class TestQuestionForTheModel:
    @pytest.mark.parametrize("stream", [False, True])
    def test_model_gets_the_question_as_asked(self, tmp_path, stream):
        fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)
        prompts = []

        class Provider:
            provider_name = "fake"

            def generate(self, prompt, max_tokens, temperature):
                prompts.append(prompt)
                return "ok"

            def stream(self, prompt, max_tokens, temperature):
                prompts.append(prompt)
                yield "ok"

        fs._llm_provider = Provider()
        fs._use_provider_rag = True
        _add(fs, tmp_path, "a.txt", "Refunds are not possible after 30 days.")
        question = "Which refunds are NOT possible?"
        list(fs.search_stream(question)) if stream else fs.search(question)
        assert f"Question: {question}\n" in prompts[0]


class TestStores:
    def test_searching_a_missing_store_does_not_create_it(self, fs):
        result = fs.search("anything", store_name="typo")
        assert result["status"] == "error"
        assert "typo" in result["message"]
        assert "typo" not in fs.list_stores()
        with pytest.raises(ValueError, match="typo"):
            list(fs.search_stream("anything", store_name="typo"))

    def test_empty_store_is_still_there_after_a_restart(self, fs):
        fs.create_store("new")
        again = FlamehavenFileSearch(config=fs.config, allow_offline=True)
        assert "new" in again.list_stores()

    def test_creating_a_store_does_not_empty_its_snapshot(self, fs, tmp_path):
        _add(fs, tmp_path, "a.txt", "alpha", store="s")
        fs.create_store("s")
        again = FlamehavenFileSearch(config=fs.config, allow_offline=True)
        assert again.search("alpha", store_name="s")["sources"]


class TestRoutes:
    def test_unknown_mode_is_refused(self, client):
        resp = client.post("/api/search", json={"query": "x", "search_mode": "banana"})
        assert resp.status_code == 422

    def test_missing_store_is_404(self, client):
        from flamehaven_filesearch import api

        api.initialize_services(force=True)
        resp = client.post("/api/search", json={"query": "x", "store_name": "typo"})
        assert resp.status_code == 404
        assert "typo" not in str(client.get("/api/stores").json())

    def test_missing_store_is_404_for_an_image_too(self, client, monkeypatch):
        import io

        Image = pytest.importorskip("PIL.Image")

        from flamehaven_filesearch import api

        monkeypatch.setenv("MULTIMODAL_ENABLED", "1")
        api.initialize_services(force=True)
        png = io.BytesIO()
        Image.new("RGB", (8, 8)).save(png, "PNG")
        resp = client.post(
            "/api/search/multimodal",
            data={"query": "x", "store_name": "typo"},
            files={"image": ("a.png", png.getvalue(), "image/png")},
        )
        assert resp.status_code == 404, resp.text

    def test_new_server_has_no_document_of_its_own(self, client):
        from flamehaven_filesearch import api

        api.initialize_services(force=True)
        resp = client.post("/api/search", json={"query": "bootstrap document"})
        assert resp.status_code == 200
        assert resp.json()["sources"] == []


@pytest.mark.parametrize("mode", ["semantic", "hybrid", "keyword"])
def test_a_short_document_is_not_found_twice(fs, tmp_path, mode):
    """Its only passage is the whole text: one source and one quote."""
    texts = {
        "bridge": "The Lindholm bridge was opened in 1907. It has two towers and "
        "is 412 metres long.",
        "ferry": "The Lindholm ferry stopped in 1908, a year after the bridge was "
        "opened.",
    }
    for name, text in texts.items():
        (tmp_path / f"{name}.txt").write_text(text, encoding="utf-8")
        fs.upload_file(str(tmp_path / f"{name}.txt"), "s1")
    got = fs.search("When was the Lindholm bridge opened?", "s1", search_mode=mode)
    assert len(got["sources"]) == 2
    assert got["answer"].count("two towers") == 1


class TestMissingWords:
    """`missing_words`: words of the question that the first document lacks."""

    TEXT = (
        "The Lindholm bridge was opened in 1907. It has two towers, is 412 metres "
        "long, and was designed by Ada Berg."
    )

    @pytest.fixture
    def bridge(self, fs, tmp_path):
        _add(fs, tmp_path, "bridge.txt", self.TEXT)
        return fs

    @pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
    def test_names_what_the_document_does_not_say(self, bridge, mode):
        got = bridge.search("What did the Lindholm bridge cost?", search_mode=mode)
        assert got["missing_words"] == ["cost"]

    @pytest.mark.parametrize(
        "question, missing",
        [
            ("When was the Lindholm bridge opened?", []),
            ("Who designs bridges?", []),  # other forms of the same words
            (
                "Which Architect won a PRIZE for the bridge?",
                ["Architect", "won", "PRIZE"],
            ),
            ("bridge cost, cost of the bridge", ["cost"]),
            ("bridge type:pdf", []),  # a filter, not a word
            ("serach bridge", []),  # corrected, see `corrections`
        ],
    )
    def test_words(self, bridge, question, missing):
        got = bridge.search(question)
        assert got["missing_words"] == missing

    def test_looks_at_the_whole_document(self, fs, tmp_path):
        filler = "Nothing of interest happens in this part of the report. " * 60
        text = f"{self.TEXT}\n\n{filler}\n\nThe toll is nine crowns."
        _add(fs, tmp_path, "bridge.txt", text)
        got = fs.search("Lindholm bridge opened 1907 toll")
        assert got["missing_words"] == []

    def test_korean_spacing_and_particles(self, fs, tmp_path):
        _add(
            fs,
            tmp_path,
            "refund.txt",
            "\ud658\ubd88 \uae30\uac04\uc740 \uad6c\ub9e4 \ud6c4 7\uc77c\uc785\ub2c8\ub2e4.",
        )
        assert (
            fs.search(
                "\uad6c\ub9e4 \ud6c4 \ud658\ubd88\uae30\uac04\uc744 \uc54c\ub824\uc918"
            )["missing_words"]
            == []
        )
        assert fs.search(
            "\ud658\ubd88 \uc218\uc218\ub8cc\ub294 \uc5bc\ub9c8\uc778\uac00\uc694"
        )["missing_words"] == ["\uc218\uc218\ub8cc\ub294"]

    def test_with_a_language_model(self, bridge, monkeypatch):
        class Provider:
            provider_name = "fake"

            def generate(self, *args):
                return "It cost nine crowns."

        monkeypatch.setattr(bridge, "_llm_provider", Provider())
        monkeypatch.setattr(bridge, "_use_provider_rag", True)
        got = bridge.search("What did the bridge cost?")
        assert (got["answer"], got["missing_words"]) == (
            "It cost nine crowns.",
            ["cost"],
        )

    def test_nothing_found(self, fs, tmp_path):
        assert "missing_words" not in fs.search("bridge")
