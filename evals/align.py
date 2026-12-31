"""Which found number is which number of the made-up report.

Both lists are in reading order, so the longest run of equal digits in the same order decides. A
number that was not found, or found without being one of ours, stays without a partner.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

_DIGITS = re.compile(r"\d[\d,]*(?:\.\d+)?")


def digits(text: str) -> str:
    """The digits of a printed number, or its word: "₹4.57 crore" is 4.57, "Three" is three."""
    found = _DIGITS.search(text)
    return found.group().rstrip(",") if found else text.strip().casefold()


def pair(entries: list[dict[str, Any]], found: list[tuple[str, str]]) -> dict[int, str]:
    """From the place of a number in `entries` to the id of the number that was found."""
    ours = [digits(e["digits"]) for e in entries]
    theirs = [digits(text) for _, text in found]
    out = {}
    for block in SequenceMatcher(None, ours, theirs, autojunk=False).get_matching_blocks():
        for i in range(block.size):
            out[block.a + i] = found[block.b + i][0]
    return out
