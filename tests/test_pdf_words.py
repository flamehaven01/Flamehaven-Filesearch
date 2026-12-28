"""Words of a PDF arrive whole: not glued together, not cut at the end of a line."""

import time

import pytest

from flamehaven_filesearch.engine.file_parser import extract_text
from flamehaven_filesearch.engine.format_backends import whole_words
from flamehaven_filesearch.guard import clean_text

ZWSP = chr(0x200B)


@pytest.mark.parametrize(
    "printed, meant",
    [
        # Google Docs ends and starts each word with a zero-width space
        (f"{ZWSP}the{ZWSP}{ZWSP}system{ZWSP} {ZWSP}works{ZWSP}", "the system works"),
        (f"pass{ZWSP}word", "password"),
        # typeset words cut at the end of a line
        ("Marcel Gross-\nmann in Zurich", "Marcel Grossmann in Zurich"),
        ("the train- \n ing set", "the training set"),
        # hyphens that belong to the word: it has one elsewhere too
        ("state-of-the-art, state-\nof-the-art", "state-of-the-art, state-of-the-art"),
        ("GPT-\n4 and pages 10-\n12", "GPT-\n4 and pages 10-\n12"),
        ("- one\n- two", "- one\n- two"),
        # letters printed as one sign
        (f"{chr(0xFB01)}rewall and e{chr(0xFB03)}cient", "firewall and efficient"),
    ],
)
def test_whole_words(printed, meant):
    assert clean_text(whole_words(printed)) == meant


def test_words_of_a_pdf_file(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    document = pymupdf.open()
    document.new_page().insert_text(
        (72, 72), ["He asked Marcel Gross-", "mann for help"]
    )
    path = tmp_path / "paper.pdf"
    document.save(str(path))
    assert "Marcel Grossmann for help" in extract_text(str(path))


@pytest.mark.parametrize(
    "text",
    ["a" * 200_000, "word-\nword " * 20_000],
    ids=["one word", "many cut words"],
)
def test_long_text_takes_no_time(text):
    start = time.process_time()
    whole_words(text)
    assert time.process_time() - start < 2
