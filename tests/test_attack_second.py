"""What the author's own review found after the seven reviewers' problems were fixed, and many
ordinary sentences that must not get a doubt because of those fixes."""

from __future__ import annotations

import pytest

from numbercheck.recipe import Recipe

from .golden import down, recipe, up
from .helpers import INR, check, find
from .test_attack_judging import BEFORE, NOW, PROFIT, PROFIT_BEFORE, quarters

ROSE, FELL = quarters(3000000, 3300000), quarters(3000000, 2700000)  # by 10%
SALES = recipe("n1", "value", NOW)
DEFICITS = "day,profit\n2026-04-05,-1000\n2026-07-05,-1500\n"


def change(direction: dict[str, str]) -> Recipe:
    return recipe("n1", "change", NOW, BEFORE, **direction)


def verdict(text: str, given: Recipe, data: str = ROSE) -> str:
    return check(text, data, [given], INR)["n1"].verdict


# A "not" before the figure ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Sales were not ₹33 lakh.",
        "Sales weren't ₹33 lakh.",
        "Sales never reached ₹33 lakh.",
        "Sales did not come to ₹33 lakh.",
        "Sales did not quite total ₹33 lakh.",
        "Sales failed to reach ₹33 lakh.",
        "Sales failed to cross ₹32.9 lakh.",
        "Sales were no longer ₹33 lakh.",
        "Instead of making ₹33 lakh, we lost customers.",
        "Sales were not ₹34 lakh.",  # true, so it must not be called Wrong either
    ],
)
def test_a_denied_amount_is_a_doubt(text: str) -> None:
    assert verdict(text, SALES) == "check"


@pytest.mark.parametrize(
    ("text", "direction"),
    [
        ("Sales didn't rise 10%.", up("rise")),
        ("Sales failed to rise 10%.", up("rise")),
        ("Sales have not risen by 10%.", up("risen")),
        ("Sales held up without rising 10%.", up("rising")),
        ("Sales did not fall 12%.", down("fall")),
    ],
)
def test_a_denied_change_is_a_doubt(text: str, direction: dict[str, str]) -> None:
    assert verdict(text, change(direction)) == "check"


@pytest.mark.parametrize(
    "text",
    [
        "Sales that were not cancelled were ₹33 lakh.",
        "Orders which were not returned came to ₹33 lakh.",
        "Not only did sales reach ₹33 lakh, they lasted.",
        "Costs did not rise, but sales reached ₹33 lakh.",
        "Sales, not costs, were ₹33 lakh.",
        "Customers who did not return spent ₹33 lakh.",
        "Not surprisingly, sales reached ₹33 lakh.",
        "Sales excluding orders not yet delivered were ₹33 lakh.",
        "Sales without cancelled orders reached ₹33 lakh.",
        "Sales rather than profit reached ₹33 lakh.",
    ],
)
def test_a_not_about_something_else_is_no_doubt(text: str) -> None:
    assert verdict(text, SALES) == "correct"


@pytest.mark.parametrize(
    "text",
    [
        "Sales did not fall; they rose 10%.",
        "Sales did not fall and rose 10%.",
        "Sales did not just rise 10%, they lasted.",
        "Sales without doubt rose 10%.",
        "Sales, which fell last year, rose 10%.",
    ],
)
def test_a_not_before_another_verb_is_no_doubt(text: str) -> None:
    word = "rise" if " rise " in text else "rose"
    assert verdict(text, change(up(word))) == "correct"
    assert verdict(text, change(up(word)), FELL) != "correct"


# Limits that were nearly reached --------------------------------------------------------------------


@pytest.mark.parametrize("word", ["reached", "crossed", "hit", "touched", "topped"])
def test_almost_crossed_is_not_crossed(word: str) -> None:
    text = f"Sales almost {word} ₹34 lakh."
    assert find(text).figures[0].hedge == "under"
    assert verdict(text, SALES) == "correct"
    assert verdict(text, SALES, quarters(3000000, 3410000)) != "correct"


# A second look at what the fixes cover ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "direction", "data"),
    [
        ("Sales fell 10%.", up("fell"), ROSE),
        ("Sales fell 10%.", up("up"), ROSE),
        ("Sales fell 10%.", {}, ROSE),
        ("The change was -10%.", {}, ROSE),
        ("The change was (10%).", {}, ROSE),
        ("Costs fell while sales rose 10%.", down("fell"), FELL),
        ("Sales grew 200%.", up("grew"), quarters(1000000, 2000000)),
    ],
)
def test_a_wrong_direction_is_never_correct(
    text: str, direction: dict[str, str], data: str
) -> None:
    assert verdict(text, change(direction), data) != "correct"


@pytest.mark.parametrize(
    ("text", "formula", "direction", "verdicts"),
    [
        ("The loss was ₹1,500.", "value", {}, {"correct", "check"}),
        ("The loss grew by ₹500.", "difference", up("grew"), {"correct", "check"}),
        ("The profit was ₹1,500.", "value", {}, {"wrong", "check"}),
        ("Profit rose ₹500.", "difference", up("rose"), {"wrong", "check"}),
        ("The loss fell by ₹500.", "difference", down("fell"), {"wrong", "check"}),
    ],
)
def test_losses(text: str, formula: str, direction: dict[str, str], verdicts: set[str]) -> None:
    parts = [PROFIT, PROFIT_BEFORE][: 1 if formula == "value" else 2]
    assert verdict(text, recipe("n1", formula, *parts, **direction), DEFICITS) in verdicts


# Numbers with an exponent ----------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["Sales were ₹3.3e6.", "Sales were 3.3E+06.", "It was 5e-3."])
def test_a_number_with_an_exponent_is_listed_and_hidden(text: str) -> None:
    (figure,) = find(text).figures
    assert figure.value is None and "exponent" in figure.problem


def test_a_code_is_not_an_exponent() -> None:
    assert not find("Model 3E5 was sold.").figures


# Totals under a second row of headers ------------------------------------------------------------------


def test_a_second_row_of_headers_does_not_switch_off_the_check_of_totals() -> None:
    table = "| Region | Sales | Sales |\n|---|---|---|\n| | Q1 | Q2 |\n| North | 10 | 20 |\n"
    table += "| South | 15 | 25 |\n| Total | 25 | 46 |\n"
    results = check(table, ROSE, [])
    assert any("45" in note for r in results.values() for note in [*r.notes, *r.reasons]), results
