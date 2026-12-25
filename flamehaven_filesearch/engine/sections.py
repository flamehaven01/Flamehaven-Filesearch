"""
Sections of a paper or report: the one a question asks for, and its text.

"What is the conclusion of the paper on X?" shares no word with the conclusion
itself, so a search for words cannot show it. The heading can.
"""

import re
from typing import Iterator, Optional, Tuple

# section: (the word in a question, the word in a heading)
_SECTIONS = {
    "conclusion": (
        r"conclusions?\b|conclud|takeaway|\uacb0\ub860",
        r"conclusions?\b|concluding remarks\b|\uacb0\ub860|\ub9fa\uc74c\ub9d0",
    ),
    "limitations": (
        r"limitations?\b|\ud55c\uacc4|\uc81c\ud55c\uc810",
        r"limitations?\b|\ud55c\uacc4|\uc81c\ud55c\uc810",
    ),
    "future": (
        r"future (?:work|research|directions?)\b|\ud5a5\ud6c4",
        r"future (?:work|research|directions?)\b|next steps\b|\ud5a5\ud6c4",
    ),
    "results": (
        r"results?\b|findings\b|\uacb0\uacfc",
        r"(?:main |key )?(?:results?|findings)\b|(?:\uc5f0\uad6c |\uc2e4\ud5d8 )?\uacb0\uacfc",
    ),
    "method": (
        r"methods?\b|methodology\b|\ubc29\ubc95",
        r"(?:materials and )?methods?\b|methodology\b"
        r"|(?:\uc5f0\uad6c |\uc2e4\ud5d8 )?\ubc29\ubc95",
    ),
    "abstract": (
        r"abstract\b|summar(?:y|i[sz]e)\b|\ucd08\ub85d|\uc694\uc57d",
        r"abstract\b|(?:executive )?summary\b|\ucd08\ub85d|\uc694\uc57d",
    ),
}
_ASKED = {name: re.compile(asked, re.I) for name, (asked, _) in _SECTIONS.items()}
_HEADED = {name: re.compile(headed, re.I) for name, (_, headed) in _SECTIONS.items()}
_PAPER = re.compile(
    r"\b(?:papers?|stud(?:y|ies)|articles?|reports?|thesis|preprints?|manuscripts?)\b"
    r"|\.pdf\b|\ub17c\ubb38|\uc5f0\uad6c|\ubcf4\uace0\uc11c",
    re.I,
)
_OTHERS = (
    r"introduction\b|background\b|related works?\b|discussions?\b|experiments?\b"
    r"|evaluation\b|references\b|bibliography\b|acknowledge?ments?\b|appendix\b"
    r"|keywords\b|supplementary\b|\uc11c\ub860|\ub17c\uc758|\uace0\ucc30"
    r"|\ucc38\uace0\ubb38\ud5cc|\ubd80\ub85d|\uac10\uc0ac\uc758 \uae00"
)
_KNOWN = "|".join([headed for _, headed in _SECTIONS.values()] + [_OTHERS])
# A line of its own. After the known word only words written as in a title may
# follow, or a line of a paragraph that starts with "Results" would be a heading;
# after '#' anything may. A sign may stand in front, but not the lines of a tree
_HEADING = re.compile(
    r"(?P<level>#{1,6}[ \t]+)?(?:[^\w\s#*\u2500-\u257f-]{1,3}[ \t]+)?\**"
    r"(?:(?:\d+(?:\.\d+)*[.)]?|[IVX]+[.)]?(?=[ \t]))[ \t]*)?"
    rf"(?P<name>(?=[A-Z\uac00-\ud7a3])(?i:{_KNOWN})"
    r"(?:(?(level)[^\n]{0,80}?|(?!))"
    r"|(?:[ \t,:&/-]+(?:and|of|for|the|in|to|[A-Z][\w-]*|[\uac00-\ud7a3]+)){0,6}"
    r"|[ \t]+and(?:[ \t]+[a-z]+){1,2}))"
    r"[ \t]*[:.]?\**[ \t:.]*"
)
# Only short lines are looked at, so that no text can keep the search busy
_LINE = re.compile(r"^[^\n]{4,120}$", re.M)
_MARKDOWN = re.compile(r"^(#{1,6})[ \t]+\S", re.M)
_SHORTEST = 60  # with less below it a heading is only a line of a list


def asked_section(question: str) -> Optional[str]:
    """The section of a paper the question asks for, or None."""
    if not _PAPER.search(question):
        return None
    return next((name for name, p in _ASKED.items() if p.search(question)), None)


def without_section_words(question: str) -> str:
    """The question without its words for the section and the paper."""
    for pattern in (*_ASKED.values(), _PAPER):
        question = pattern.sub(" ", question)
    return question


def _headings(text: str) -> Iterator[Tuple[str, int, int, int]]:
    """(name, level, start, end) of each heading; level 0 without '#'."""
    for line in _LINE.finditer(text):
        match = _HEADING.fullmatch(line.group().strip())
        if match:
            level = len((match.group("level") or "").strip())
            yield match.group("name"), level, line.start(), line.end()


def section_text(text: str, section: str) -> str:
    """
    The section of a paper without its heading, or "" if it has none.

    The longest one, as a table of contents has the same headings; of abstracts
    the first, as the parts of a paper may have summaries of their own.
    """
    headings = list(_headings(text))
    longest = ""
    for i, (name, level, _, end) in enumerate(headings):
        if not _HEADED[section].search(name):
            continue
        stop = headings[i + 1][2] if i + 1 < len(headings) else len(text)
        if level:  # any other heading of the same rank ends it as well
            for match in _MARKDOWN.finditer(text, end, stop):
                if len(match.group(1)) <= level:
                    stop = match.start()
                    break
        body = text[end:stop].strip()
        if len(body) > max(len(longest), _SHORTEST - 1):
            longest = body
            if section == "abstract":
                break
    return longest
