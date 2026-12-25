"""
The DSP vectorizer must produce the same vectors with and without NumPy.

A plain "pip install flamehaven-filesearch" does not install NumPy, so the
module is loaded here a second time with the NumPy import blocked. Any use of
"np" on that path raises NameError instead of silently passing.
"""

import importlib.util
import math
import sys

import pytest

from flamehaven_filesearch.engine import embedding_generator as default_module

# Escapes keep this file ASCII: Korean and Chinese samples, then a symbol.
TEXTS = [
    "invoice for march rent",
    "python asyncio event loop",
    "SR9 resonance and DI2 capsule integrity check",
    "path/to/some_file-v1.2.txt",
    "a",
    "word " * 300,
    "\ubb38\uc11c \uac80\uc0c9 \uc5d4\uc9c4 \ud14c\uc2a4\ud2b8 \ubb38\uc7a5",
    "\u641c\u7d22\u5f15\u64ce\u548c\u6587\u6863\u68c0\u7d22\u7cfb\u7edf",
    "p \u2264 0.05",
]
EMPTY_TEXTS = ["", "   ", "!?"]
IMAGES = [b"\x89PNG\r\n" + b"\x00" * 100, b"\xff\xd8\xff other image", b"x"]


@pytest.fixture
def no_numpy(monkeypatch):
    """embedding_generator loaded from source with "import numpy" failing."""
    spec = importlib.util.spec_from_file_location(
        "flamehaven_filesearch.engine._embedding_generator_no_numpy",
        default_module.__file__,
    )
    module = importlib.util.module_from_spec(spec)
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, "numpy", None)
        spec.loader.exec_module(module)
    assert module.NUMPY_AVAILABLE is False
    assert not hasattr(module, "np")
    return module.EmbeddingGenerator()


@pytest.fixture
def with_numpy():
    if not default_module.NUMPY_AVAILABLE:
        pytest.skip("NumPy not installed")
    return default_module.EmbeddingGenerator()


def _dot(a, b):
    return sum(float(x) * float(y) for x, y in zip(a, b))


def _assert_same(actual, expected):
    assert isinstance(actual, list)
    assert len(actual) == len(expected) == default_module.EmbeddingGenerator.VECTOR_DIM
    assert actual == pytest.approx([float(v) for v in expected], abs=1e-6)


def test_different_texts_get_different_vectors(no_numpy):
    vectors = [no_numpy.generate(text) for text in TEXTS]
    for i, first in enumerate(vectors):
        assert math.sqrt(_dot(first, first)) == pytest.approx(1.0)
        for second in vectors[i + 1 :]:
            assert _dot(first, second) < 0.9


def test_similar_text_ranks_above_unrelated_text(no_numpy):
    query = no_numpy.generate("python event loop")
    related = no_numpy.generate("python asyncio event loop")
    unrelated = no_numpy.generate("invoice for march rent")
    assert _dot(query, related) > _dot(query, unrelated)


@pytest.mark.parametrize("text", TEXTS + EMPTY_TEXTS)
def test_text_vector_matches_numpy(no_numpy, with_numpy, text):
    _assert_same(no_numpy.generate(text), with_numpy.generate(text))


@pytest.mark.parametrize("image", IMAGES + [b""])
def test_image_vector_matches_numpy(no_numpy, with_numpy, image):
    _assert_same(
        no_numpy.generate_image_bytes(image), with_numpy.generate_image_bytes(image)
    )


def test_different_images_get_different_vectors(no_numpy):
    first, second = (no_numpy.generate_image_bytes(image) for image in IMAGES[:2])
    assert math.sqrt(_dot(first, first)) == pytest.approx(1.0)
    assert _dot(first, second) < 0.9


@pytest.mark.parametrize("text", ["a cat on a mat", ""])
@pytest.mark.parametrize("image", [IMAGES[0], b"", None])
@pytest.mark.parametrize("weights", [(0.7, 0.3), (0.0, 1.0), (0.0, 0.0)])
def test_multimodal_vector_matches_numpy(no_numpy, with_numpy, text, image, weights):
    _assert_same(
        no_numpy.generate_multimodal(text, image, *weights),
        with_numpy.generate_multimodal(text, image, *weights),
    )
