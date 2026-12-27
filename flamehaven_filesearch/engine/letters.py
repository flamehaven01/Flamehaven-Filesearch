"""
The letters by which words are compared: "cafe" for "cafe" with an accent, and the
Korean reading for a Chinese character. Korean texts write the same word both ways.
"""

import re
import unicodedata
from pathlib import Path
from typing import Dict

# Chinese characters and their repetition mark
HAN = "\u3005\u3400-\u9fff\uf900-\ufaff"
SIGNS = re.compile(f"[\u3041-\u30ff{HAN}]+")  # with the Japanese ones


def _table() -> Dict[int, str]:
    """One letter for each letter that is compared as another one."""
    table = {}
    lines = Path(__file__).with_name("hanja.txt").read_text(encoding="utf-8")
    for line in lines.splitlines():
        if line[0] != "#":
            table.update(dict.fromkeys(map(ord, line[1:]), line[0]))
    # Latin and Greek letters without their accents. The accents of Cyrillic ones
    # make other letters, but for the one of io, which is mostly left out
    for code in (*range(0xC0, 0x250), *range(0x370, 0x400), *range(0x1E00, 0x2000)):
        base, *marks = unicodedata.normalize("NFD", chr(code))
        if marks and base.isalpha():
            table[code] = base.lower()
    others = "\u0451\u0435 \u0131i \u0142l \u00f8o \u0111d \u03c2\u03c3"
    table.update({ord(pair[0]): pair[1] for pair in others.split()})
    # Forms for wide, bold or slanted print, and older codes of Chinese characters
    for code in (
        *range(0xF900, 0xFB00),
        *range(0xFF00, 0xFFF0),
        *range(0x1D400, 0x1D800),
    ):
        usual = unicodedata.normalize("NFKC", chr(code)).lower()
        if len(usual) == 1:
            table[code] = table.get(ord(usual), usual)
    # Raised digits are mostly footnotes, not part of the word before them
    table.update(
        {c: " " for c in range(0xB2, 0x2500) if unicodedata.category(chr(c)) == "No"}
    )
    return table


_TABLE = _table()
_OTHER = re.compile("[^\x00-\xb1\uac00-\ud7a3\u2000-\u206f\u3000-\u3004\u3008-\u3020]+")
_HAN_WORD = re.compile(f"[{HAN}]+")


def _reading(signs: str) -> str:
    """A word of Chinese characters in Hangul, by the rules for its first letters."""
    out = signs.translate(_TABLE)
    for i, sign in enumerate(out):
        if not "\uac00" <= sign <= "\ud7a3":
            continue
        code = ord(sign) - 0xAC00
        first, vowel, last = code // 588, code // 28 % 21, code % 28
        before = out[i - 1] if i else ""
        if sign == "\ubd88" and "\ub2e4" <= out[i + 1 : i + 2] < "\ub530":
            new = "\ubd80"  # "not" before d
        elif sign == "\ubd88" and "\uc790" <= out[i + 1 : i + 2] < "\uc9dc":
            new = "\ubd80"  # "not" before j
        elif not before and first in (2, 5):
            # n and l are not spoken before i and y at the start; other l are n
            soft = vowel in (2, 6, 7, 12, 17, 20)
            new = chr(0xAC00 + (11 if soft else 2) * 588 + code % 588)
        elif sign in "\ub960\ub82c" and "\uac00" <= before <= "\ud7a3":
            open_or_n = (ord(before) - 0xAC00) % 28 in (0, 4)
            new = chr(0xAC00 + 11 * 588 + vowel * 28 + last) if open_or_n else sign
        else:
            continue
        out = out[:i] + new + out[i + 1 :]
    return out


def plain(text: str) -> str:
    """
    A text as it is compared: small letters, no accents, Chinese characters read.

    Every letter keeps its place, so that a word found here is found in the text.
    """
    text = text.lower()
    if text.isascii():
        return text
    return _OTHER.sub(
        lambda found: _HAN_WORD.sub(
            lambda word: _reading(word.group()), found.group()
        ).translate(_TABLE),
        text,
    )
