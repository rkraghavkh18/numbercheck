"""Phase 2: the rules for comparing a printed figure with the recalculated one."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from numbercheck.finder import Figure
from numbercheck.judge import (
    compare,
    compare_range,
    digits_swapped,
    direction_doubt,
    direction_words,
)
from numbercheck.recipe import Direction

from .helpers import find, only

D = Decimal
LEVEL = {"Correct": "pass", "Check": "check", "Wrong": "fail"}


def judged(printed: str, x: str) -> str:
    f = only(printed)
    return compare(f, f.value or D(0), D(x)).level


# The table from the brief, row by row
@pytest.mark.parametrize(
    ("printed", "recalculated", "expected"),
    [
        ("₹4.57 crore", "4.56525", "Correct"),
        ("₹4.5 crore", "4.45", "Correct"),
        ("₹4.5 crore", "4.55", "Correct"),
        ("₹4.5 crore", "4.5501", "Wrong"),
        ("₹4.79 crore", "4.796", "Wrong"),
        ("₹5 crore", "4.56525", "Check"),
        ("17.7%", "17.6914", "Correct"),
        ("17.7%", "17.64", "Wrong"),
        ("about ₹42 lakh", "41.50227", "Correct"),
        ("about ₹5 crore", "4.56525", "Check"),
        ("about ₹5 crore", "4.4", "Wrong"),
        ("nearly ₹5 crore", "4.8", "Correct"),
        ("nearly ₹5 crore", "5.1", "Wrong"),
        ("over ₹5 crore", "5.2", "Correct"),
        ("over ₹5 crore", "4.9", "Wrong"),
        ("over ₹5 crore", "7", "Check"),
        ("₹4,56,52,500", "45652500", "Correct"),
        ("₹4,57,00,000", "45652500", "Check"),
        ("₹4,56,00,000", "45652500", "Wrong"),
        ("984", "985", "Wrong"),
    ],
)
def test_the_table_in_the_brief(printed: str, recalculated: str, expected: str) -> None:
    assert judged(printed, recalculated) == LEVEL[expected]


@pytest.mark.parametrize(
    ("printed", "recalculated", "expected"),
    [
        ("less than ₹5 crore", "5", "Wrong"),
        ("up to ₹5 crore", "5", "Correct"),
        ("at least ₹5 crore", "5", "Correct"),
        ("at least ₹5 crore", "4.99", "Wrong"),
        ("more than ₹5 crore", "5", "Wrong"),
        ("less than ₹5 crore", "3", "Check"),
        ("doubled", "2.04", "Correct"),
        ("doubled", "1.8", "Wrong"),
        ("a third", "0.34", "Correct"),
        ("2x", "2.08", "Correct"),
        ("2x", "2.3", "Wrong"),
        ("2.5x", "2.54", "Correct"),
        ("2.5x", "2.56", "Wrong"),
        ("0", "0", "Correct"),
        ("0", "3", "Wrong"),
    ],
)
def test_the_other_rules(printed: str, recalculated: str, expected: str) -> None:
    assert judged(printed, recalculated) == LEVEL[expected]


def test_cut_off_instead_of_rounded_is_named() -> None:
    f = only("₹4.79 crore")
    assert compare(f, D("4.79"), D("4.796")).cause == "cut off instead of rounded"


def test_the_direction_beats_the_size() -> None:
    f = only("5.8%")
    out = compare(f, D("-5.8"), D("5.8"))
    assert (out.level, out.cause) == ("fail", "wrong direction")


@pytest.mark.parametrize(
    ("x", "expected"), [("4.2", "Correct"), ("4", "Correct"), ("5", "Correct"), ("5.1", "Wrong"), ("3.9", "Wrong")]
)  # fmt: skip
def test_a_range_gets_one_verdict(x: str, expected: str) -> None:
    low, high = find("between ₹4 and ₹5 crore").figures
    assert compare_range(low, high, D(x)).level == LEVEL[expected]


@pytest.mark.parametrize(
    ("printed", "right", "expected"),
    [
        ("39.5%", "35.929", True),
        ("465.53", "456.525", True),
        ("39.5%", "39.5", False),
        ("12", "21", True),
        ("123", "321", False),  # not neighbours
        ("123", "1230", False),
    ],
)
def test_swapped_digits(printed: str, right: str, expected: bool) -> None:
    f = only(printed)
    assert digits_swapped(f, f.value or D(0), D(right)) is expected


# Direction words


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("sales rose 5%", ["up"]),
        ("sales fell 5% and costs grew", ["down", "up"]),
        ("invoices made up 52% of sales", []),
        ("breakdown of up to 5%", []),
        ("less than 5% of sales", []),
        ("follow up on the 5%", []),
        ("margin improved, returns declined", ["up", "down"]),
        ("group sales", []),
        ("an uplift of 5%", ["up"]),
        ("the North gave up 5%", ["down"]),
        ("shops are giving up ground", ["down"]),
    ],
)
def test_direction_words(text: str, expected: list[str]) -> None:
    assert [w.direction for w in direction_words(text)] == expected


@pytest.mark.parametrize(
    ("sentence", "number", "claimed", "doubtful"),
    [
        ("Sales fell 5.8% to ₹1.40 crore.", "5.8%", "down", False),
        ("Sales fell 5.8% to ₹1.40 crore.", "5.8%", "none", True),
        ("Sales fell 5.8% to ₹1.40 crore.", "5.8%", "up", True),
        ("North rose 3%, while South fell 4%.", "4%", "down", False),
        ("North rose 3%, while South fell 4%.", "4%", "up", True),
        ("Sales fell in the south, a change of 4%.", "4%", "none", True),
        ("The change was 4%.", "4%", "none", False),
        ("North gave up 4% against May.", "4%", "down", False),
        ("North gave up 4% against May.", "4%", "up", True),
    ],
)
def test_the_sentence_checks_claudes_direction(
    sentence: str, number: str, claimed: Direction, doubtful: bool
) -> None:
    start = sentence.index(number)
    assert bool(direction_doubt(sentence, start, start + len(number), claimed)) is doubtful


# For any value: rounding it correctly passes, and changing the last digit never does


@given(
    st.decimals(min_value="0.01", max_value="99999", places=6),
    st.integers(min_value=0, max_value=3),
)
def test_a_correctly_rounded_figure_is_never_wrong(x: Decimal, decimals: int) -> None:
    f = Figure(start=0, end=1, text="", hide=[], value=None, decimals=decimals)
    p = x.quantize(D(1).scaleb(-decimals), rounding=ROUND_HALF_UP)
    assert compare(f, p, x).level == "pass"


@given(
    st.decimals(min_value="0.01", max_value="99999", places=6),
    st.integers(min_value=0, max_value=3),
    st.integers(min_value=1, max_value=50),
    st.booleans(),
)
def test_a_figure_off_by_a_last_digit_is_never_correct(
    x: Decimal, decimals: int, off: int, up: bool
) -> None:
    f = Figure(start=0, end=1, text="", hide=[], value=None, decimals=decimals)
    unit = D(1).scaleb(-decimals)
    p = x.quantize(unit, rounding=ROUND_HALF_UP) + (unit if up else -unit) * (off + 1)
    assert compare(f, p, x).level != "pass"
