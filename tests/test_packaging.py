"""What the optional extras of pyproject.toml install."""

import re
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _extra(name):
    text = PYPROJECT.read_text(encoding="utf-8")
    return re.search(rf"^{name} = \[(.*?)^\]", text, re.M | re.S).group(1)


def test_server_install_brings_numpy():
    """Without it a large store is searched many times more slowly."""
    assert '"numpy>=' in _extra("api")


def test_parsers_stay_on_pymupdf_1():
    """2.x also installs onnxruntime and numpy, for features not used here."""
    assert re.search(r'"pymupdf>=[\d.]+,<2"', _extra("parsers"))
