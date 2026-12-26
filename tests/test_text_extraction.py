"""Text that real files contain reaches the index."""

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch.engine.file_parser import extract_text
from flamehaven_filesearch.engine.llm_providers import create_llm_provider
from flamehaven_filesearch.exceptions import FileSizeExceededError
from flamehaven_filesearch.multimodal import MultimodalProcessor, NoopVisionModal

KOREAN = "\ud658\ubd88 \uaddc\uc815"  # "refund rule"


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp949", "utf-16"])
@pytest.mark.parametrize("name", ["a.txt", "a.html", "a.csv", "a.tex", "a.vtt"])
def test_korean_text_in_any_common_encoding(tmp_path, encoding, name):
    text = f"{KOREAN},1\n{KOREAN},2\n"
    if name == "a.vtt":
        text = f"WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n{text}"
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    assert KOREAN in extract_text(str(path))


def test_damaged_utf8_keeps_the_rest(tmp_path):
    path = tmp_path / "a.txt"
    path.write_bytes(b"before \xff after " + KOREAN.encode())
    assert extract_text(str(path)) == f"before  after {KOREAN}"


def test_latex_percent_sign_is_not_a_comment(tmp_path):
    path = tmp_path / "a.tex"
    path.write_text("Growth was 5\\% this year. % a comment\nNext line.")
    text = extract_text(str(path))
    assert "this year" in text and "Next line" in text
    assert "a comment" not in text


def test_vtt_times_without_hours(tmp_path):
    path = tmp_path / "a.vtt"
    path.write_text("WEBVTT\n\n00:01.000 --> 00:02.500\nHello there\n")
    assert extract_text(str(path)) == "Hello there"


def test_too_large_image_is_reported():
    processor = MultimodalProcessor(NoopVisionModal(), max_size_mb=1)
    with pytest.raises(FileSizeExceededError, match="1MB"):
        processor.describe_image_bytes(b"x" * (1024 * 1024 + 1))


def test_parse_cache_does_not_grow_without_end(tmp_path):
    from flamehaven_filesearch.engine import parse_cache

    for i in range(parse_cache._MAX_FILES + 20):
        parse_cache.put(str(tmp_path / f"{i}.txt"), "text")
    assert parse_cache.stats()["cached_entries"] <= parse_cache._MAX_FILES


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_warns_about_a_gemini_model_at_another_provider(provider, monkeypatch, caplog):
    from flamehaven_filesearch.engine import llm_providers

    for name in ("OpenAIProvider", "AnthropicProvider"):
        monkeypatch.setattr(llm_providers, name, lambda **kwargs: None)
    create_llm_provider(Config(api_key="x", llm_provider=provider))
    assert "DEFAULT_MODEL" in caplog.text


def test_unreadable_office_file_is_not_indexed_as_noise(tmp_path, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "docx", None)
    monkeypatch.setitem(sys.modules, "openpyxl", None)
    fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)
    for name in ("a.docx", "a.xlsx"):
        path = tmp_path / name
        path.write_bytes(b"PK\x03\x04 word/document.xml")
        assert "No text" in fs.upload_file(str(path), "s")["message"]


@pytest.mark.parametrize(
    "name, newer", [("a.doc", ".docx"), ("a.xls", ".xlsx"), ("a.ppt", ".pptx")]
)
def test_old_office_file_is_told_what_to_do(tmp_path, name, newer):
    path = tmp_path / name
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 504)
    fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)
    message = fs.upload_file(str(path), "s")["message"]
    assert f"Save it as {newer}" in message and "pip install" not in message
