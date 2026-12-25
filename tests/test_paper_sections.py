"""A question about a part of a paper is answered with that part."""

import time

import pytest

from flamehaven_filesearch import Config, FlamehavenFileSearch
from flamehaven_filesearch.engine.sections import asked_section, section_text

FILLER = "Whales were counted from boats and from the shore every morning. " * 30
PAPER = f"""Counting Whales in Cold Water
Jane Roe, John Doe

Abstract
We count whales in cold water and compare two ways to do it, by boat and by drone.

1. Introduction
{FILLER}

## 2. Methods
A drone flew over the bay twice a day and its pictures were read by three people.

3 Results
Results of the counts are in Table 1, and whales in cold water were rarely missed
Results show that the drone found forty more whales than the boats in cold water.

**4. Limitations and Future Work**
Fog kept the drone on the ground for nine days, so the counts of May are low.

5. Conclusion
Drones see more than boats do, and they should replace them where the wind allows.

References
[1] A. Writer. In conclusion, the paper on whales in cold water. 1999.
"""
KOREAN = (
    "\ucc28\uac00\uc6b4 \ubc14\ub2e4\uc758 \uace0\ub798 \uc138\uae30\n\n"
    "\ucd08\ub85d\n"
    + "\uace0\ub798\ub97c \uc138\ub294 \ub450 \ubc29\ubc95\uc744 \uacac\uc8fc\uc5c8\ub2e4. "
    * 8
    + "\n\n1. \uc11c\ub860\n"
    + "\uace0\ub798\ub294 \ubc14\ub2e4\uc5d0 \uc0b0\ub2e4. " * 60
    + "\n\n4. \uacb0\ub860 \ubc0f \uc81c\uc5b8\n"
    + "\ub4dc\ub860\uc774 \ubc30\ubcf4\ub2e4 \ub354 \ub9ce\uc774 \ucc3e\uc558\ub2e4. "
    * 8
    + "\n\n\ucc38\uace0\ubb38\ud5cc\n[1] \uacb0\ub860\n"
)


@pytest.mark.parametrize(
    "question, section",
    [
        ("What is the conclusion of the paper on whales?", "conclusion"),
        ("What does the study conclude?", "conclusion"),
        ("Summarize the article about whales", "abstract"),
        ("What are the limitations of this study?", "limitations"),
        ("What future work does the paper name?", "future"),
        ("\uace0\ub798 \ub17c\ubb38\uc758 \uacb0\ub860\uc740?", "conclusion"),
        ("\uc774 \ub17c\ubb38 \uc694\uc57d\ud574\uc918", "abstract"),
        ("What was the result of the battle?", None),
        ("Which method finds more whales?", None),
        ("\uc804\ud22c\uc758 \uacb0\uacfc\ub294?", None),
    ],
)
def test_the_section_a_question_asks_for(question, section):
    assert asked_section(question) == section


@pytest.mark.parametrize(
    "section, start, end",
    [
        ("abstract", "We count whales", "by drone."),
        ("method", "A drone flew", "three people."),
        ("results", "Results of the counts", "in cold water."),
        ("limitations", "Fog kept", "are low."),
        ("future", "Fog kept", "are low."),
        ("conclusion", "Drones see more", "wind allows."),
    ],
)
def test_a_section_runs_to_the_next_heading(section, start, end):
    text = section_text(PAPER, section)
    assert text.startswith(start) and text.endswith(end)


def test_no_section_where_there_is_no_heading():
    assert section_text("In conclusion, whales are large. " * 20, "conclusion") == ""
    contents = "Contents\nAbstract\nMethods\nConclusion\nReferences\n"
    assert section_text(contents, "conclusion") == ""
    assert section_text(contents + PAPER, "conclusion").startswith("Drones see")


BODY = "Drones see more than boats do, and they should replace them soon."


def test_the_abstract_is_the_first_one_and_other_sections_the_longest():
    text = f"Abstract\n{BODY}\nSummary\n{BODY} {BODY}\nMethods\n{BODY}\nMethods\n"
    text += f"{BODY} {BODY}"
    assert section_text(text, "abstract") == BODY
    assert section_text(text, "method") == f"{BODY} {BODY}"


@pytest.mark.parametrize(
    "heading",
    [
        "## \U0001f4cc Conclusion",
        "7Conclusion",
        "IV. CONCLUSION",
        "## Conclusion: what the drones have shown",
        "6 Conclusions and open questions",
        "**Conclusion.**",
        "### \U0001f9ed \uacb0\ub860",
    ],
)
def test_headings_are_written_in_many_ways(heading):
    assert section_text(f"Whales.\n{heading}\n{BODY}", "conclusion") == BODY


@pytest.mark.parametrize(
    "line",
    [
        "Conclusion after conclusion was drawn from it",
        "conclusion",
        "\u2514\u2500\u2500 7. Conclusion",
        "Conclusion = finish(whales)",
    ],
)
def test_lines_that_are_no_headings(line):
    assert section_text(f"Whales.\n{line}\n{BODY}", "conclusion") == ""


@pytest.mark.parametrize(
    "text",
    [
        "Results " + "A " * 60000,
        "#" * 90000,
        "Conclusion" + " Aa" * 50000,
        "\n" * 50000 + " \t" * 50000,
        "# Conclusion" + " " * 90000 + "x",
        "Conclusion" + ". " * 60000 + "x",
        ("# Conclusion" + ". " * 50 + "x\n") * 1000,
        ("Results" + " Aa" * 36 + " b\n") * 1000,
    ],
    ids=range(8),  # the name of a test must not be long on Windows
)
def test_no_text_keeps_the_search_busy(text):
    began = time.perf_counter()
    section_text(text, "conclusion")
    assert time.perf_counter() - began < 2


@pytest.fixture
def ask(tmp_path):
    fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)
    for name, text in {
        "whales.txt": PAPER,
        "\uace0\ub798.txt": KOREAN,
        "trains.txt": "Trains in the cold. " * 90,
    }.items():
        path = tmp_path / name
        path.write_text(text, encoding="utf-8")
        assert fs.upload_file(str(path), store_name="s")["status"] == "success"

    def answer(question, mode="hybrid"):
        return fs.search(question, store_name="s", search_mode=mode)["answer"]

    answer.fs = fs
    return answer


@pytest.mark.parametrize("mode", ["keyword", "hybrid", "semantic"])
def test_the_answer_is_the_section_asked_for(ask, mode):
    title = "Counting Whales in Cold Water"
    answer = ask(f"What is the conclusion of the paper {title}?", mode)
    assert "Drones see more than boats do" in answer.split("\n\n")[0]
    answer = ask(f"Summarize the paper {title}", mode)
    assert "compare two ways to do it" in answer.split("\n\n")[0]


def test_korean_section(ask):
    question = "\ucc28\uac00\uc6b4 \ubc14\ub2e4\uc758 \uace0\ub798 \uc138\uae30 \ub17c\ubb38\uc758 \uacb0\ub860\uc740?"
    assert "\ub4dc\ub860\uc774 \ubc30\ubcf4\ub2e4" in ask(question).split("\n\n")[0]


def test_a_question_with_more_to_it_keeps_its_own_passage(ask):
    answer = ask("What did the paper on whales say on fog, as a result?")
    assert "Fog kept the drone on the ground" in answer


def test_a_language_model_gets_the_section(ask):
    question = "What is the conclusion of the paper Counting Whales in Cold Water?"
    docs, _, _ = ask.fs._retrieve_for_prompt("s", question, None, "keyword", [])
    assert docs[0]["content"].startswith("Drones see more than boats do")
