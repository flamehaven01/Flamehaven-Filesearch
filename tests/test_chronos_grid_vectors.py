"""
Vector search in ChronosGrid: same results with and without NumPy, and scores
that do not depend on which vector was stored first.

As in test_embedding_no_numpy.py, the module is loaded a second time with the
NumPy import blocked, so any use of "np" on that path raises NameError.
"""

import importlib.util
import sys

import pytest

from flamehaven_filesearch.engine import chronos_grid as default_module
from flamehaven_filesearch.engine.embedding_generator import EmbeddingGenerator

TEXTS = [
    "python asyncio event loop",
    "invoice for march rent",
    "kubernetes deployment guide",
    "chicken soup recipe",
    "the office rent is due on the first day of the month",
    "\ubb38\uc11c \uac80\uc0c9 \uc5d4\uc9c4",
]
SYMBOLS_ONLY = "!!! ???"  # vectorized to all zeros


def _load_without_numpy(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "flamehaven_filesearch.engine._chronos_grid_no_numpy",
        default_module.__file__,
    )
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "numpy", None)
        spec.loader.exec_module(module)
    assert module.NUMPY_AVAILABLE is False
    assert not hasattr(module, "np")
    return module


@pytest.fixture(params=["numpy", "no_numpy"])
def module(request, monkeypatch):
    if request.param == "no_numpy":
        return _load_without_numpy(monkeypatch)
    if not default_module.NUMPY_AVAILABLE:
        pytest.skip("NumPy not installed")
    return default_module


def _embed(text):
    return [float(x) for x in EmbeddingGenerator().generate(text)]


def _grid(module, texts, **config):
    grid = module.ChronosGrid(config=module.ChronosConfig(**config))
    for text in texts:
        grid.inject_essence(text, text, _embed(text))
    return grid


@pytest.mark.parametrize("quantized", [True, False])
def test_each_text_finds_itself(module, quantized):
    grid = _grid(module, TEXTS, enable_vector_quantization=quantized)
    for text in TEXTS:
        (best, score), (_, runner_up) = grid.seek_vector_resonance(
            _embed(text), top_k=2
        )
        assert best == text
        assert score == pytest.approx(1.0, abs=1e-3)
        assert runner_up < 0.9


@pytest.mark.parametrize("quantized", [True, False])
def test_same_scores_with_and_without_numpy(monkeypatch, quantized):
    if not default_module.NUMPY_AVAILABLE:
        pytest.skip("NumPy not installed")
    pure = _grid(
        _load_without_numpy(monkeypatch), TEXTS, enable_vector_quantization=quantized
    )
    numpy_grid = _grid(default_module, TEXTS, enable_vector_quantization=quantized)
    for query in TEXTS + ["rent payment", "event loop in python"]:
        actual = pure.seek_vector_resonance(_embed(query), top_k=len(TEXTS))
        expected = numpy_grid.seek_vector_resonance(_embed(query), top_k=len(TEXTS))
        assert len(actual) == len(TEXTS)
        assert dict(actual) == pytest.approx(dict(expected), abs=1e-3)
        assert actual[0][0] == expected[0][0]


@pytest.mark.parametrize("first", [SYMBOLS_ONLY] + TEXTS)
def test_scores_do_not_depend_on_the_first_vector(module, first):
    grid = _grid(module, [first] + [t for t in TEXTS if t != first])
    for text in TEXTS:
        best, score = grid.seek_vector_resonance(_embed(text), top_k=1)[0]
        assert best == text
        assert score == pytest.approx(1.0, abs=1e-3)


@pytest.mark.parametrize("first", [SYMBOLS_ONLY] + TEXTS)
def test_hnsw_input_keeps_direction(first):
    np = pytest.importorskip("numpy")
    grid = _grid(default_module, [first])
    for text in TEXTS:
        vector = np.array(_embed(text), dtype=np.float32)
        prepared = grid._prepare_vector_for_index(vector)
        cosine = np.dot(prepared, vector) / np.linalg.norm(prepared)
        assert cosine == pytest.approx(1.0, abs=1e-3)


def test_zero_vectors_score_zero(module):
    grid = _grid(module, [SYMBOLS_ONLY, TEXTS[0]])
    assert dict(grid.seek_vector_resonance(_embed(TEXTS[0])))[SYMBOLS_ONLY] == 0.0
    scores = [s for _, s in grid.seek_vector_resonance(_embed(SYMBOLS_ONLY))]
    assert scores == [0.0, 0.0]


def test_update_replaces_the_stored_vector(module):
    grid = _grid(module, TEXTS[:1])
    grid.inject_essence(TEXTS[0], "new", _embed(TEXTS[1]))
    assert len(grid._vector_essences) == 1
    essence, score = grid.seek_vector_resonance(_embed(TEXTS[1]))[0]
    assert essence == "new"
    assert score == pytest.approx(1.0, abs=1e-3)


def test_quantized_storage_is_one_byte_per_value(module):
    stored = _grid(module, TEXTS[:1])._vector_essences[0]
    assert len(stored) == len(_embed(TEXTS[0]))
    assert stored.itemsize == 1


def test_vectors_of_another_length_are_skipped(module):
    """Ollama vectors and the DSP fallback can share one grid."""
    grid = _grid(module, TEXTS[:1])
    grid.inject_essence("other model", "other model", [0.5] * 768)
    grid.inject_essence(TEXTS[1], TEXTS[1], _embed(TEXTS[1]))
    results = grid.seek_vector_resonance(_embed(TEXTS[1]), top_k=5)
    assert [essence for essence, _ in results] == [TEXTS[1], TEXTS[0]]
    assert [e for e, _ in grid.seek_vector_resonance([0.5] * 768)] == ["other model"]
    assert grid.seek_vector_resonance([0.5] * 100) == []


def test_changes_after_a_search_are_seen(module):
    grid = _grid(module, TEXTS)
    grid.seek_vector_resonance(_embed(TEXTS[1]))
    grid.remove_essence(TEXTS[1])
    grid.inject_essence(TEXTS[0], "new", _embed("Zebras and lions"))
    found = [e for e, _ in grid.seek_vector_resonance(_embed(TEXTS[1]), top_k=9)]
    assert TEXTS[1] not in found
    assert len(found) == len(TEXTS) - 1
    ((essence, score),) = grid.seek_vector_resonance(_embed("Zebras and lions"), 1)
    assert essence == "new" and score == pytest.approx(1.0, abs=0.01)


def test_hnsw_query_of_another_length_finds_nothing():
    pytest.importorskip("numpy")

    class Index:
        def knn_query(self, vector, k):
            raise RuntimeError("Wrong dimensionality of the vectors")

    grid = _grid(default_module, TEXTS[:1])
    grid._hnsw_index = Index()
    assert grid._hnsw_vector_resonance([0.5] * 768, 3) == []


def test_query_with_a_single_value(module):
    grid = module.ChronosGrid(config=module.ChronosConfig())
    grid.inject_essence("a", "a", [3.0, 4.0, 0.0])
    grid.inject_essence("b", "b", [0.0, 0.0, 1.0])
    found = grid.seek_vector_resonance([1.0, 0.0, 0.0], top_k=2)
    assert [essence for essence, _ in found] == ["a", "b"]
    assert found[0][1] == pytest.approx(0.6, abs=0.01)
    others = grid.seek_vector_resonance([1.0, 0.0, 0.0], accept=lambda g: g != "a")
    assert [essence for essence, _ in others] == ["b"]
