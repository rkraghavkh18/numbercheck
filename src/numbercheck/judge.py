"""Comparing a printed figure with the recalculated one. Rules only; nothing here knows about
files, SQL or Claude.

`p` is the printed value and `x` the recalculated one, both in the printed unit.
"""

from __future__ import annotations

import re
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Literal, NamedTuple

from .finder import Figure
from .recipe import Direction, Formula

Level = Literal["pass", "check", "fail"]
CLOSE = Decimal("0.05")


class Outcome(NamedTuple):
    level: Level
    reason: str = ""
    cause: str = ""  # a likely cause that the comparison itself shows


# Direction words -----------------------------------------------------------------------------

_UP = (
    r"rose|risen|rises?|rising|up|upward|grew|grown|grows?|growing|growth|increas(?:ed?|es|ing)|"
    r"improv(?:ed?|es|ing|ement)|gain(?:ed|s|ing)?|climb(?:ed|s|ing)?|jump(?:ed|s|ing)?|"
    r"surg(?:ed?|es|ing)|soar(?:ed|s|ing)?|expand(?:ed|s|ing)?|expansion|added|adding|higher|more|"
    r"above|ahead|advanc(?:ed?|es|ing)|strengthen(?:ed|s|ing)?|rall(?:ied|ies)|widen(?:ed|s|ing)?|"
    r"uptick|uplift|rebound(?:ed|s)?|recover(?:ed|s|y)|boost(?:ed|s)?|exceed(?:ed|s|ing)?|"
    r"accelerat(?:ed?|es|ing)|bigger|larger|greater"
)
_DOWN = (
    r"g(?:ave|ives?|iven|iving)\s+up|fell|fallen|falls?|falling|down|downward|dropp(?:ed|ing)|drops?|declin(?:ed?|es|ing)|"
    r"decreas(?:ed?|es|ing)|reduc(?:ed?|es|ing|tion)|shr(?:ank|unk|inks?|inking)|slip(?:ped|s|ping)?|"
    r"slid|slides?|sliding|lost|los(?:es?|ing)|contract(?:ed|s|ing|ion)|weaken(?:ed|s|ing)?|"
    r"worsen(?:ed|s|ing)?|worse|deteriorat(?:ed?|es|ing)|narrow(?:ed|s|ing)?|cut|cuts|eased|easing|"
    r"dipp?(?:ed|s|ing)?|tumbl(?:ed?|es|ing)|plung(?:ed?|es|ing)|sank|sunk|lower|lowered|less|fewer|"
    r"below|behind|smaller|softened|slump(?:ed|s)?|shed|erod(?:ed|es)"
)
_WORD = re.compile(rf"\b(?:(?P<up>{_UP})|(?P<down>{_DOWN}))\b", re.IGNORECASE)
_NOT_DIRECTION = re.compile(
    r"\b(?:more|less|fewer|lower|higher|greater|larger|smaller)\s+than\s*$|\bup\s+to\b|"
    r"\b(?:break|breaking|broken|breaks|set|end|ended|close|closed|over|follow|sign|signed|top|"
    r"mak(?:e|es|ing)|made|add|adds|added|sum|sums|summed|back|backed|start|write|written)"
    r"[\s-]*(?:up|down)\b",
    re.IGNORECASE,
)
_CLAUSE = re.compile(
    r"[,;:()]|\s[–—-]\s|—|\b(?:while|whilst|but|whereas|although|though|and|after|before|despite|"
    r"compared|versus|against|which|yet)\b",
    re.IGNORECASE,
)


class DirectionWord(NamedTuple):
    word: str
    direction: Direction
    start: int


def direction_words(text: str) -> list[DirectionWord]:
    out = []
    for m in _WORD.finditer(text):
        around = text[max(0, m.start() - 12) : m.end() + 6]
        if m.group().lower() in (
            "more",
            "less",
            "fewer",
            "lower",
            "higher",
            "greater",
            "larger",
            "smaller",
        ):
            if re.match(r"\s+than\b", text[m.end() :], re.IGNORECASE):
                following = text[m.end() :].split()
                if len(following) > 1 and re.match(r"[\W\d]*\[\[|\W*\d", following[1]):
                    continue  # "less than 5%" softens the number; it is not a direction
        elif m.group().lower() in ("up", "down") and _NOT_DIRECTION.search(around):
            continue
        out.append(DirectionWord(m.group(), "up" if m.group("up") else "down", m.start()))
    return out


def clause(sentence: str, start: int, end: int) -> tuple[int, int]:
    """The part of the sentence between the nearest commas and joining words."""
    low, high = 0, len(sentence)
    for m in _CLAUSE.finditer(sentence):
        if m.end() <= start:
            low = m.end()
        elif m.start() >= end:
            high = m.start()
            break
    return low, high


def direction_doubt(sentence: str, start: int, end: int, claimed: Direction) -> str:
    """Why the direction Claude gave can't be trusted for this number, or an empty string."""
    low, high = clause(sentence, start, end)
    near = direction_words(sentence[low:high])
    if near:
        middle = (start + end) // 2 - low
        agreeing = [w for w in near if w.direction == claimed]
        others = [w for w in near if w.direction != claimed]
        if not others:
            return ""
        closest = min(others, key=lambda w: abs(w.start - middle))
        if agreeing and min(abs(w.start - middle) for w in agreeing) <= abs(closest.start - middle):
            return ""
        return f"The sentence says “{closest.word}”, and the calculation does not follow that."
    if claimed == "none" and (words := direction_words(sentence)):
        return f"The sentence says “{words[0].word}”, but it is not clear about which number."
    return ""


# Comparing -----------------------------------------------------------------------------------


def in_printed_unit(f: Figure, value: Decimal, formula: Formula, dimension: str) -> Decimal:
    """A result (money in single units, shares as fractions) in the unit the report uses."""
    if f.claim in ("change", "times") and formula == "change":
        return value + 1  # "doubled" is a/b = 2, which is a change of 100%
    if f.unit == "multiple" and formula == "change":
        return value + 1
    fraction = dimension in ("ratio", "percent")
    if f.unit in ("percent", "points"):
        return value * 100 if fraction else value
    if f.unit == "bps":
        return value * 10_000 if fraction else value * 100
    return value / f.scale


def half_digit(f: Figure) -> Decimal:
    """Half of the last printed digit."""
    if f.kind == "fraction":
        return Decimal("0.5") / f.denominator
    return Decimal("0.5").scaleb(-f.decimals)


def round_to(x: Decimal, decimals: int) -> Decimal:
    return x.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_UP)


def rounds_to(f: Figure, p: Decimal, x: Decimal) -> bool:
    return abs(x - p) <= half_digit(f)


def _trailing_zeros(p: Decimal) -> int:
    text = f"{abs(p):f}"
    return len(text) - len(text.rstrip("0")) if p else 0


def compare(f: Figure, p: Decimal, x: Decimal, about: Decimal = CLOSE) -> Outcome:
    """The table of rules. Both values carry their sign."""
    if p and x and (p < 0) != (x < 0):
        cause = "wrong direction" if rounds_to(f, abs(p), abs(x)) else ""
        return Outcome("fail", "The direction is the other way round.", cause)
    # with equal signs the rules speak about size: "fell nearly 6%" is about the 6
    p, x = abs(p), abs(x)
    close = abs(x - p) <= CLOSE * x
    near = abs(x - p) <= about * x  # what "about" means can be agreed in setup.yaml

    if f.hedge == "about":
        if near:
            return Outcome("pass")
        if rounds_to(f, p, x):
            return Outcome(
                "check",
                f"It rounds to the printed figure but is not close to it, although the report says “{f.hedge_word}”.",
            )
        return Outcome(
            "fail",
            f"It is not within {(about * 100).normalize():f}%, although the report says “{f.hedge_word}”.",
        )
    if f.hedge:
        below = f.hedge in ("under", "at_most")
        allowed = {"under": x < p, "at_most": x <= p, "over": x > p, "at_least": x >= p}[f.hedge]
        if not allowed:
            side = "below" if below else "above"
            return Outcome(
                "fail", f"The report says “{f.hedge_word}”, but the figure is not {side} it."
            )
        if near:
            return Outcome("pass")
        return Outcome(
            "check", f"The report says “{f.hedge_word}”, which is true but far from the figure."
        )

    whole_multiple = f.unit == "multiple" and f.decimals == 0
    if f.kind == "claim" or whole_multiple:
        if close:
            return Outcome("pass")
        return Outcome("fail", "It is not within 5% of what the word says.")

    if rounds_to(f, p, x):
        if f.scale != 1 and not close:
            return Outcome("check", "The printed figure is rounded a lot.")
        return Outcome("pass")
    zeros = _trailing_zeros(p)
    if (
        f.scale == 1
        and f.decimals == 0
        and zeros >= 3
        and abs(x - p) <= Decimal(5).scaleb(zeros - 1)
    ):
        return Outcome("check", "It matches only when rounded to the zeros in the printed figure.")
    cause = ""
    if x.quantize(Decimal(1).scaleb(-f.decimals), rounding=ROUND_DOWN) == p and f.kind == "number":
        cause = "cut off instead of rounded"
    return Outcome("fail", "", cause)


def compare_range(low: Figure, high: Figure, x: Decimal) -> Outcome:
    if low.value is None or high.value is None:
        return Outcome("fail")
    a, b = sorted((low.value * low.scale, high.value * high.scale))
    if a <= x * high.scale <= b:
        return Outcome("pass")
    return Outcome("fail", "It is outside the printed range.")


def digits_swapped(f: Figure, p: Decimal, x: Decimal) -> bool:
    """Whether the printed digits are the right ones with two neighbours swapped."""
    printed = f"{abs(p):.{f.decimals}f}"
    right = f"{abs(round_to(x, f.decimals)):f}"
    if len(printed) != len(right) or len(printed.replace(".", "")) < 2:
        return False
    a, b = printed.replace(".", ""), right.replace(".", "")
    wrong = [i for i in range(len(a)) if a[i] != b[i]]
    return (
        len(wrong) == 2
        and wrong[1] == wrong[0] + 1
        and a[wrong[0]] == b[wrong[1]]
        and a[wrong[1]] == b[wrong[0]]
    )
