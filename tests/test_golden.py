"""Phase 2: the golden example, with recipes written by hand. All 33 results must match."""

from __future__ import annotations

from decimal import Decimal

import pytest

from numbercheck.engine import FigureResult, evaluate, open_check, summarise
from numbercheck.setup_file import read_setup

from .golden import FOLDER, recipes

WRONG = {
    "n5": ("35.9290%", "digits swapped"),
    "n8": ("₹63,00,000", "it matches if rows where status is Cancelled are included"),
    "n10": ("₹1,70,10,000", "lakh written for crore"),
    "n11": ("1.4977 percentage points", "percent written for percentage points"),
    "n14": ("18.1055%", "wrong direction"),
    "n21": ("₹19,80,000", "the figure for Q1 FY27"),
    "n33": ("₹4,56,52,500", "digits swapped"),
}
UNROUNDED = {
    "n1": "45652500", "n2": "0.176914", "n3": "38790000", "n6": "-0.057576", "n9": "0.405204",
    "n12": "0.283701", "n17": "0.528339", "n18": "4150227.27", "n22": "15165000",
    "n33": "45652500",
}  # fmt: skip


@pytest.fixture(scope="module")
def results() -> dict[str, FigureResult]:
    check = open_check(
        ("report.md", (FOLDER / "report.md").read_bytes()),
        [("sales.csv", (FOLDER / "sales.csv").read_bytes())],
        read_setup((FOLDER / "setup.yaml").read_bytes()),
    )
    try:
        assert not check.questions()
        assert not check.notices
        assert not check.not_read
        return {r.id: r for r in evaluate(check, recipes())}
    finally:
        check.close()


def test_the_summary(results: dict[str, FigureResult]) -> None:
    assert summarise(list(results.values())).sentence() == (
        "33 numbers: 24 correct, 7 wrong, 1 can't be checked, 1 used as a limit"
    )


@pytest.mark.parametrize("number", range(1, 34))
def test_every_verdict(results: dict[str, FigureResult], number: int) -> None:
    result = results[f"n{number}"]
    expected = (
        "wrong" if result.id in WRONG
        else {"n16": "limit", "n23": "unchecked"}.get(result.id, "correct")
    )  # fmt: skip
    assert result.verdict == expected, result
    if result.id in WRONG:
        assert (result.recalculated, result.cause) == WRONG[result.id]
    else:
        assert not result.cause


@pytest.mark.parametrize(("id", "expected"), UNROUNDED.items())
def test_the_unrounded_values(results: dict[str, FigureResult], id: str, expected: str) -> None:
    value = results[id].value
    assert value is not None
    assert value.quantize(Decimal(expected)) == Decimal(expected)


def test_the_corrected_figures_are_in_the_reports_own_style(
    results: dict[str, FigureResult],
) -> None:
    assert {i: results[i].corrected for i in WRONG} == {
        "n5": "35.9%", "n8": "₹63.0 lakh", "n10": "₹170.10 lakh", "n11": "1.5%",
        "n14": "18.1%", "n21": "₹19.80 lakh", "n33": "456.53",
    }  # fmt: skip
    assert results["n11"].headline == "Wrong: the data gives 1.5 percentage points."
    assert results["n14"].headline == "Wrong: the data gives up 18.1%."


def test_the_explanation_is_the_one_in_the_brief(results: dict[str, FigureResult]) -> None:
    assert results["n4"].explanation == (
        "Sum of net_amount where status is not Cancelled, region is South, 1 Jul to 30 Sep 2026: "
        "₹1,64,02,500 = ₹1.64 crore. 3 rows."
    )


def test_the_wrong_total_also_disagrees_with_its_own_rows(
    results: dict[str, FigureResult],
) -> None:
    assert "The printed rows add up to ₹456.53 lakh." in results["n33"].notes
    assert not any("add up" in note for note in results["n32"].notes)
