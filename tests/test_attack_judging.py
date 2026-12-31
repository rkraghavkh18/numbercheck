"""Attacks on comparing and judging. Every recipe here is the honest one for its sentence, and
every test fails on the code it was written against."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from numbercheck.calc import Calculator, Result
from numbercheck.engine import FigureResult, evaluate
from numbercheck.finder import Figure
from numbercheck.judge import Place, which_way
from numbercheck.recipe import Recipe

from .golden import down, part, recipe, up
from .helpers import INR, check, find, opened


def on(column: str, op: str, *values: str) -> dict[str, Any]:
    return {"column": column, "op": op, "values": list(values), "role": "slice"}


Q1, Q2 = on("day", "=", "FY2027-Q1"), on("day", "=", "FY2027-Q2")
NOW, BEFORE = part("sum", "net_amount", Q2), part("sum", "net_amount", Q1)
PROFIT, PROFIT_BEFORE = part("sum", "profit", Q2), part("sum", "profit", Q1)


def quarters(before: int, now: int, column: str = "net_amount") -> str:
    return f"day,{column}\n2026-04-05,{before}\n2026-07-05,{now}\n"


FELL, ROSE = quarters(3000000, 2700000), quarters(3000000, 3300000)  # by 10%


def one(text: str, given: Recipe, data: str, setup: str = INR) -> FigureResult:
    return check(text, data, [given], setup)["n1"]


def listed(kind: str, n: int) -> str:
    return f"id,{kind}\n" + "".join(f"{i},{kind}{i}\n" for i in range(n))


# 1. Ranges -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["Sales fell 9-11%.", "Sales fell by between 9% and 11%."])
def test_a_range_follows_the_direction_of_its_sentence(text: str) -> None:
    given = [recipe(i, "change", NOW, BEFORE, **down("fell")) for i in ("n1", "n2")]
    assert {r.verdict for r in check(text, ROSE, given).values()} == {"wrong"}
    assert "wrong" not in {r.verdict for r in check(text, FELL, given).values()}


# 2. Shares in words ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "word", "now"),
    [
        ("Sales fell by a third.", "fell", 4000000),
        ("Sales fell by half.", "fell", 4500000),
        ("Sales fell by ½.", "fell", 4500000),
        ("Sales were a third lower than in Q1.", "lower", 4000000),
    ],
)
def test_a_fall_by_a_third_is_not_correct_when_it_was_a_rise(
    text: str, word: str, now: int
) -> None:
    given = recipe("n1", "change", NOW, BEFORE, **down(word))
    assert one(text, given, quarters(3000000, now)).verdict != "correct"


# 3. Directions in table cells ------------------------------------------------------------------------


CELLS = [
    ("Change", "down 10.0%"),
    ("Change", "10.0% lower"),
    ("Change", "▼ 10.0%"),
    ("Decline", "10.0%"),
]


@pytest.mark.parametrize(("header", "cell"), CELLS)
def test_down_in_a_table_cell_is_not_correct_for_a_rise(header: str, cell: str) -> None:
    table = f"| Region | {header} |\n|---|---|\n| All | {cell} |\n"
    assert one(table, recipe("n1", "change", NOW, BEFORE), ROSE).verdict != "correct"


@pytest.mark.parametrize(("header", "cell"), CELLS)
def test_down_in_a_table_cell_is_not_wrong_for_a_fall(header: str, cell: str) -> None:
    table = f"| Region | {header} |\n|---|---|\n| All | {cell} |\n"
    assert one(table, recipe("n1", "change", NOW, BEFORE), FELL).verdict != "wrong"


# 4. Halved -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "now", "true"),
    [
        ("Sales more than halved.", 1440000, True),  # 0.48 of Q1
        ("Sales more than halved.", 1560000, False),  # 0.52 of Q1
        ("Sales almost halved.", 1560000, True),
        ("Sales almost halved.", 1440000, False),
    ],
)
def test_more_than_halved_means_less_than_half(text: str, now: int, true: bool) -> None:
    out = one(text, recipe("n1", "change", NOW, BEFORE), quarters(3000000, now))
    assert out.verdict != ("wrong" if true else "correct")


# 5. Limits with a "no" or "not" ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "n", "true"),
    [
        ("no fewer than", 510, True),
        ("no fewer than", 490, False),
        ("not exceeding", 490, True),
        ("not exceeding", 510, False),
        ("never below", 510, True),
        ("never below", 490, False),
        ("not over", 490, True),
        ("not over", 510, False),
    ],
)
def test_a_limit_with_a_no_is_not_turned_round(words: str, n: int, true: bool) -> None:
    text = f"We shipped {words} 500 orders."
    out = one(text, recipe("n1", "value", part("count_rows", None)), listed("order", n))
    assert out.verdict != ("wrong" if true else "correct")


# 6. Words for good and bad ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "The branch made a loss of ₹5.0 lakh in Q2.",
        "Q2 ended with a deficit of ₹5.0 lakh.",
        "| Item | Q2 (₹ lakh) |\n|---|---|\n| Net loss | 5.0 |\n",
    ],
)
def test_a_loss_is_not_correct_when_the_data_shows_a_profit(text: str) -> None:
    given = recipe("n1", "value", PROFIT)
    assert one(text, given, quarters(0, 500000, "profit")).verdict != "correct"


@pytest.mark.parametrize(("now", "wrong_verdict"), [(75, "correct"), (45, "wrong")])
def test_a_return_rate_improves_by_falling(now: int, wrong_verdict: str) -> None:
    data = "day,status\n" + "".join(
        f"{day},{'Returned' if i < n else 'Kept'}\n"
        for day, n in (("2026-04-05", 60), ("2026-07-05", now))
        for i in range(1000)
    )
    returned = on("status", "=", "Returned")
    parts = [part("count_rows", None, *f) for f in ((returned, Q2), (Q2,), (returned, Q1), (Q1,))]
    given = recipe("n1", "ratio_change", *parts, **up("improved"))
    text = "The return rate improved by 1.5 percentage points."
    assert one(text, given, data).verdict != wrong_verdict


@pytest.mark.parametrize(
    ("before", "now", "wrong_verdict"),
    [(-500000, -1000000, "correct"), (-1000000, -500000, "wrong")],
)
def test_a_loss_narrows_by_rising(before: int, now: int, wrong_verdict: str) -> None:
    given = recipe("n1", "difference", PROFIT, PROFIT_BEFORE, **down("narrowed"))
    out = one("The net loss narrowed by ₹5.0 lakh.", given, quarters(before, now, "profit"))
    assert out.verdict != wrong_verdict


# 7. Words that only look like limits -------------------------------------------------------------------


TARGET = recipe("n1", "value", part("sum", "target_amount", Q2))


def test_short_of_the_target_does_not_soften_the_target() -> None:
    text = "Net sales fell short of the ₹35.0 lakh target."
    assert one(text, TARGET, quarters(0, 3500000, "target_amount")).verdict != "wrong"
    assert one(text, TARGET, quarters(0, 3400000, "target_amount")).verdict != "correct"


def test_higher_than_last_quarters_amount_does_not_soften_it() -> None:
    text = "Net sales were ₹33.0 lakh, higher than ₹30.0 lakh in Q1."
    given = [recipe("n1", "value", NOW), recipe("n2", "value", BEFORE)]
    assert check(text, quarters(3000000, 3300000), given)["n2"].verdict != "wrong"
    assert check(text, quarters(3100000, 3300000), given)["n2"].verdict != "correct"


def test_spread_over_twelve_branches_is_not_more_than_twelve() -> None:
    given = recipe("n1", "value", part("count_distinct", "branch"))
    out = one("The orders were spread over 12 branches.", given, listed("branch", 12))
    assert out.verdict != "wrong"


def test_now_up_to_an_amount_is_not_a_limit() -> None:
    out = one(
        "Net sales are now up to ₹33.0 lakh.", recipe("n1", "value", NOW), quarters(1, 3200000)
    )
    assert out.verdict != "correct"


# 8. Rates kept as fractions ----------------------------------------------------------------------------


@pytest.mark.parametrize("column", ["discount", "discount_rate", "margin"])
def test_a_rate_kept_as_a_fraction_is_not_wrong(column: str) -> None:
    data = f"day,{column}\n2026-07-05,0.14\n2026-07-06,0.12\n"
    out = one("The average was 13.0%.", recipe("n1", "value", part("avg", column, Q2)), data)
    assert out.verdict != "wrong", out.headline


# 9. Printed totals -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rows", "figure"),
    [
        (["Orders | 120", "New customers | 80", "Total visitors | 5,300"], "n3"),
        (["North | 10", "South | 20", "Total India | 30", "Dubai | 5", "Oman | 7", "Total Gulf | 12"], "n6"),
        (["Received | 500", "Less: cancelled | 50", "Net total | 450"], "n3"),
        (["Office | 40", "of which part-time | 10", "Shops | 60", "Total | 100"], "n4"),
    ],
)  # fmt: skip
def test_a_right_total_is_not_wrong_because_of_other_rows(rows: list[str], figure: str) -> None:
    text = "| Measure | Q2 |\n|---|---|\n" + "".join(f"| {row} |\n" for row in rows)
    given = [
        recipe(f"n{i}", None, status="not_in_data", reason="No.") for i in range(1, len(rows) + 1)
    ]
    assert check(text, FELL, given)[figure].verdict != "wrong"


# 10. A minus sign after "growth" --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("Net sales growth was -10.0% in Q2.", "growth"),
        ("That is an increase of -10.0% on Q1.", "increase"),
    ],
)
def test_growth_of_minus_ten_percent_is_not_wrong_for_a_fall(text: str, word: str) -> None:
    out = one(text, recipe("n1", "change", NOW, BEFORE, **up(word)), FELL)
    assert (out.verdict, out.cause) != ("wrong", "wrong direction")


# 11. Crash ---------------------------------------------------------------------------------------------


def test_a_number_with_many_decimals_does_not_end_the_check() -> None:
    text = f"The factor was 1.{'3' * 60}. Sales were ₹33.0 lakh."
    given = [recipe("n1", "ratio", NOW, BEFORE), recipe("n2", "value", NOW)]
    out = check(text, ROSE, given)
    assert out["n1"].verdict != "correct"
    assert out["n2"].verdict == "correct"


# 12. Untrue explanations ---------------------------------------------------------------------------------


def test_nothing_is_not_said_to_be_in_thousands() -> None:
    out = one(
        "There were 0 cancelled orders.",
        recipe("n1", "value", part("count_rows", None)),
        listed("order", 3),
    )
    assert (out.verdict, out.cause) == ("wrong", "")


@pytest.mark.parametrize(
    ("text", "given"),
    [
        ("Sales were $3.3 million.", recipe("n1", "value", NOW)),  # the data holds rupees
        ("Sales rose 10 percentage points.", recipe("n1", "change", NOW, BEFORE, **up("rose"))),
    ],
)
def test_the_right_figure_is_not_the_one_just_called_wrong(text: str, given: Recipe) -> None:
    out = one(text, given, ROSE)
    assert out.verdict == "wrong"
    assert out.fix != out.text, out.headline


# Not in the list of findings: seen on the way -------------------------------------------------------------


def test_a_fall_by_a_quarter_is_listed_somewhere() -> None:
    found = find("Sales fell by a quarter.")
    assert found.figures or found.not_figures or found.unread


def test_looking_for_a_cause_does_not_read_the_table_hundreds_of_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = "region,product,qty\n" + "".join(f"R{i % 30},P{i % 29},{i}\n" for i in range(900))
    opened_check = opened("They sold 12,345 units.", data)
    calls = 0
    real = opened_check.store.rows

    def counted(*args: Any, **more: Any) -> Any:
        nonlocal calls
        calls += 1
        return real(*args, **more)

    monkeypatch.setattr(opened_check.store, "rows", counted)
    picked = part("sum", "qty", on("region", "=", "R1"), on("product", "=", "P1"))
    assert evaluate(opened_check, [recipe("n1", "value", picked)])[0].verdict == "wrong"
    assert calls < 100, calls


# Found while fixing the problems above --------------------------------------------------------------------


def cell(header: str, printed: str, label: str = "All") -> str:
    return f"| Region | {header} |\n|---|---|\n| {label} | {printed} |\n"


CHANGE, GAP = ("change", NOW, BEFORE), ("difference", NOW, BEFORE)
LOST, LOST_MORE = ("value", PROFIT), ("difference", PROFIT, PROFIT_BEFORE)
NO_WORD: dict[str, str] = {}


@pytest.mark.parametrize(
    ("text", "way", "data"),
    [
        ("Net sales growth was 10.0% in Q2.", NO_WORD, ROSE),
        ("Net sales growth was -10.0% in Q2.", NO_WORD, FELL),
        ("Negative growth of 10.0% was reported.", down("Negative growth"), FELL),
        ("Net sales growth fell to 10.0%.", up("growth"), ROSE),
        ("Sales changed by -10.0%.", NO_WORD, FELL),
        ("Sales rose +10.0%.", up("rose"), ROSE),
        ("Sales ▼ 10.0% on Q1.", NO_WORD, FELL),
        ("Sales fell in Q2: all regions together -10.0%.", down("fell"), FELL),
        ("Sales were 10.0% over budget.", up("over"), ROSE),
        ("Sales were 10.0% short of plan.", down("short"), FELL),
        ("Sales missed the plan by 10.0%.", down("missed"), FELL),
        ("Net sales improved by 10.0% as costs fell.", up("improved"), ROSE),
        ("Costs improved by 10.0%.", down("improved"), FELL),
        ("Customer complaints improved by 10.0%.", down("improved"), FELL),
        ("Costs rose by just below 10.5%.", up("rose"), ROSE),
        ("Sales fell by more than half.", down("fell"), quarters(3000000, 1440000)),
        (cell("Change", "10.0% (down)"), NO_WORD, FELL),
        (cell("Change", "▼ (10.0%)"), NO_WORD, FELL),
        (cell("Change", "10.0% ▲"), NO_WORD, ROSE),
        (cell("Change", "+10.0%"), NO_WORD, ROSE),
        (cell("Decrease vs Q1 (%)", "10.0"), NO_WORD, FELL),
        (cell("Q2", "10.0%", "Decline in sales"), NO_WORD, FELL),
        (cell("Q2", "10.0%", "Below plan by"), NO_WORD, FELL),
        (cell("% lower than Q1", "10.0"), NO_WORD, FELL),
        (cell("Increase/(decrease)", "(10.0%)"), NO_WORD, FELL),
        (cell("Increase/(decrease)", "10.0%"), NO_WORD, ROSE),
        (cell("Change (decrease in brackets)", "10.0%"), NO_WORD, ROSE),
        (cell("Growth (%)", "-10.0"), NO_WORD, FELL),
        (cell("Improvement", "10.0%", "Return rate"), NO_WORD, FELL),
        # names that only look like a direction
        (cell("Change vs Q1", "10.0%", "Lower Parel"), NO_WORD, ROSE),
        (cell("Change vs Q1", "10.0%", "Fall collection"), NO_WORD, ROSE),
        (cell("Change vs Q1", "10.0%", "Stores below target"), NO_WORD, ROSE),
        (cell("Change vs Q1", "10.0%", "Below plan"), NO_WORD, ROSE),
    ],
)  # fmt: skip
def test_ordinary_ways_to_write_a_change_are_correct(
    text: str, way: dict[str, str], data: str
) -> None:
    out = one(text, recipe("n1", *CHANGE, **way), data)
    assert out.verdict == "correct", out.reasons


@pytest.mark.parametrize(
    ("text", "way", "data", "verdict"),
    [
        ("Net sales growth was 10.0%.", NO_WORD, FELL, "wrong"),
        ("Net sales growth was -10.0%.", up("growth"), ROSE, "wrong"),
        ("Sales changed by -10.0%.", NO_WORD, ROSE, "wrong"),
        ("Sales ▼ 10.0% on Q1.", NO_WORD, ROSE, "wrong"),
        ("Sales rose by a third.", up("rose"), quarters(3000000, 2000000), "wrong"),
        (cell("Change", "▼ -10.0%"), NO_WORD, ROSE, "wrong"),
        (cell("Decline", "10.0%"), NO_WORD, ROSE, "wrong"),
        # not clear which way
        ("Sales fell -10.0%.", down("fell"), FELL, "check"),
        ("Sales fell +10.0%.", down("fell"), ROSE, "check"),
        (cell("Change", "▲ -10.0%"), NO_WORD, FELL, "check"),
        (cell("Decline", "-10.0%"), NO_WORD, FELL, "check"),
        ("The index improved by 10.0%.", up("improved"), ROSE, "check"),
        ("Costs improved by 10.0%.", up("improved"), ROSE, "check"),
        (cell("Change vs Q1", "10.0%", "Lower Parel"), down("Lower"), FELL, "check"),
        (cell("Change vs Q1", "10.0%", "Price reductions"), NO_WORD, ROSE, "check"),
        (cell("Change vs Q1", "10.0%", "Decline in sales"), NO_WORD, FELL, "check"),
        ("Sales fell threefold.", down("fell"), quarters(1000000, 3000000), "check"),
        ("Sales fell threefold.", down("fell"), quarters(3000000, 1000000), "check"),
    ],
)
def test_the_other_way_round_is_never_correct(
    text: str, way: dict[str, str], data: str, verdict: str
) -> None:
    out = one(text, recipe("n1", *CHANGE, **way), data)
    assert out.verdict == verdict, out.headline


def test_a_decline_in_a_table_can_be_worked_out_either_way_round() -> None:
    """What is taken from what is Claude's choice, so the sign of a difference proves little."""
    table = cell("Decline", "₹3.0 lakh")
    assert one(table, recipe("n1", *GAP), FELL).verdict == "correct"
    assert one(table, recipe("n1", *GAP), ROSE).verdict == "check"
    assert one(table, recipe("n1", "difference", BEFORE, NOW), FELL).verdict == "check"


@pytest.mark.parametrize(
    ("text", "given", "data", "verdict"),
    [
        ("The branch made a loss of ₹5.0 lakh in Q2.", recipe("n1", *LOST), (0, -500000), "correct"),
        ("The branch made a ₹5.0 lakh loss.", recipe("n1", *LOST), (0, -500000), "correct"),
        ("The branch made a loss of ₹5.0 lakh.", recipe("n1", *LOST), (0, -600000), "wrong"),
        ("Profit after losses in the south was ₹5.0 lakh.", recipe("n1", *LOST), (0, 500000), "correct"),
        ("Profit after losses in the south was ₹5.0 lakh.", recipe("n1", *LOST), (0, -500000), "check"),
        (cell("Q2 (₹ lakh)", "(5.0)", "Net profit/(loss)"), recipe("n1", *LOST), (0, -500000), "correct"),
        (cell("Q2 (₹ lakh)", "5.0", "Net profit/(loss)"), recipe("n1", *LOST), (0, 500000), "correct"),
        ("The net loss narrowed by ₹5.0 lakh.", recipe("n1", *LOST_MORE, **down("narrowed")), (-1000000, -500000), "correct"),
        ("The net loss narrowed by ₹5.0 lakh.", recipe("n1", *LOST_MORE, **down("narrowed")), (-500000, -1000000), "wrong"),
        ("The net loss narrowed by ₹5.0 lakh.", recipe("n1", *LOST_MORE, **down("narrowed")), (1000000, 500000), "check"),
        ("The net loss rose by ₹5.0 lakh.", recipe("n1", *LOST_MORE, **up("rose")), (-500000, -1000000), "correct"),
        ("Profit rose by ₹5.0 lakh.", recipe("n1", *LOST_MORE, **up("rose")), (-1000000, -500000), "correct"),
        ("That is a loss of ₹5.0 lakh on Q1.", recipe("n1", *LOST_MORE, **down("loss")), (1000000, 500000), "correct"),
        ("That is a loss of ₹5.0 lakh on Q1.", recipe("n1", *LOST_MORE), (500000, 1000000), "check"),
    ],
)  # fmt: skip
def test_a_loss_is_negative_in_the_data(
    text: str, given: Recipe, data: tuple[int, int], verdict: str
) -> None:
    out = one(text, given, quarters(*data, "profit"))
    assert out.verdict == verdict, (out.headline, out.reasons)


def test_a_count_of_losses_is_positive() -> None:
    data = "id,reason\n" + "".join(f"{i},{'Loss' if i < 12 else 'Sale'}\n" for i in range(40))
    given = recipe("n1", "value", part("count_rows", None, on("reason", "=", "Loss")))
    assert one("There were losses of 12 parcels.", given, data).verdict == "correct"


@pytest.mark.parametrize(
    ("text", "verdict"),
    [
        ("Sales were ₹33.0 lakh higher.", "check"),  # reads like a change
        ("Sales were ₹33.0 lakh, higher than expected.", "correct"),
        ("Sales rose to about ₹33 lakh.", "correct"),
        ("Sales were ₹33.0 lakh up from ₹30.0 lakh.", "correct"),
    ],
)
def test_a_total_that_is_written_as_a_change_is_a_doubt(text: str, verdict: str) -> None:
    given = [recipe("n1", "value", NOW), recipe("n2", "value", BEFORE)]
    assert check(text, ROSE, given)["n1"].verdict == verdict


def test_an_arrow_that_was_read_as_a_sign_is_not_turned_round_again() -> None:
    """The number finder may give "▼ 10.0%" the value -10. The arrow says the same, only once."""
    for text, value in (("▼ 10.0%", "-10.0"), ("▼ 10.0%", "10.0"), ("minus 10.0%", "-10.0")):
        figure = Figure(start=0, end=len(text), text=text, hide=[], value=Decimal(value))
        for labels in ((), ("All", "Change"), ("All", "Growth")):
            way = which_way(figure, Place(text, 0, len(text), labels), "none", "")
            assert (way.direction, way.clear) == ("down", True)


def test_a_fraction_needs_to_be_close() -> None:
    share = recipe("n1", "ratio", NOW, BEFORE)
    assert one("1/2 of sales came from there.", share, quarters(1000, 300)).verdict != "correct"
    assert one("9/10 of sales came from there.", share, quarters(1000, 890)).verdict == "correct"


def test_a_range_that_is_missed_by_little_shows_by_how_much() -> None:
    given = [recipe(i, "change", NOW, BEFORE, **up("rose")) for i in ("n1", "n2")]
    out = check("Sales rose 9-10%.", quarters(3000000, 3301200), given)
    assert out["n2"].headline == "Wrong: the data gives 10.0400%."


def test_a_right_figure_is_not_wrong_when_a_doubtful_row_explains_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The calculator says what comes out without the row that looks like a total."""
    given = recipe("n1", "value", NOW)
    text = "Sales were ₹30.0 lakh."
    assert one(text, given, ROSE).verdict == "wrong"

    def without_a_row(self: Calculator, reading: Any) -> list[tuple[Result, str]]:
        other = self.compute(reading).model_copy(update={"value": Decimal(3000000)})
        return [(other, "without the 1 row that looks like a total")]

    monkeypatch.setattr(Calculator, "alternatives", without_a_row)
    out = one(text, given, ROSE)
    assert (out.verdict, out.reasons) == (
        "check", ["It matches without the 1 row that looks like a total."],
    )  # fmt: skip
    assert one("Sales were ₹31.0 lakh.", given, ROSE).verdict == "wrong"
    assert one("Sales were $30.0 lakh.", given, ROSE).verdict == "wrong"  # still another currency


def test_a_change_between_two_rates_kept_as_fractions_is_not_wrong() -> None:
    given = recipe(
        "n1", "difference", part("avg", "rate", Q2), part("avg", "rate", Q1), **up("rose")
    )
    data = "day,rate\n2026-04-05,0.10\n2026-07-05,0.14\n"
    assert one("The rate rose 4.0 percentage points.", given, data).verdict == "check"
    assert one("The rate rose 5.0 percentage points.", given, data).verdict == "wrong"


def test_a_small_percentage_can_be_a_percentage_already() -> None:
    data = "day,Defect rate (%)\n2026-07-05,0.4\n2026-07-06,0.4\n"
    given = recipe("n1", "value", part("avg", "Defect rate (%)", Q2))
    assert one("The defect rate was 0.4%.", given, data).verdict == "check"
    assert one("The defect rate was 40%.", given, data).verdict == "check"
    assert one("The defect rate was 4%.", given, data).verdict == "wrong"


@pytest.mark.parametrize(
    ("rows", "figure", "verdict"),
    [
        (["North | 10", "South | 20", "Total | 31"], "n3", "wrong"),
        (["North | 10", "South | 20", "Grand total (all) | 31"], "n3", "wrong"),
        (["North | 10", "South | 20", "Total | 30", "Dubai | 5", "Oman | 7", "Total | 12"], "n6", "unchecked"),
        (["North | 10", "South | 20", "Total | 30", "Dubai | 5", "Oman | 7", "Total | 13"], "n6", "wrong"),
        (["A | 10", "B | 20", "Subtotal | 30", "C | 5", "Subtotal | 5", "Total | 35"], "n6", "unchecked"),
        (["A | 10", "B | 20", "Subtotal | 30", "C | 5", "Subtotal | 5", "Total | 36"], "n6", "wrong"),
        (["North | 10", "South | 20", "Total India | 30", "Dubai | 5", "Total | 36"], "n5", "wrong"),
        (["North | 10", "South | 20", "Total India | 30", "Dubai | 5", "Total | 35"], "n5", "unchecked"),
        (["Sent | 500", "Returned | 50", "Total | 450"], "n3", "unchecked"),
    ],
)  # fmt: skip
def test_only_a_total_of_its_own_rows_is_checked(
    rows: list[str], figure: str, verdict: str
) -> None:
    text = "| Measure | Q2 |\n|---|---|\n" + "".join(f"| {row} |\n" for row in rows)
    given = [
        recipe(f"n{i}", None, status="not_in_data", reason="No.") for i in range(1, len(rows) + 1)
    ]
    assert check(text, FELL, given)[figure].verdict == verdict


def test_customers_can_be_in_several_rows() -> None:
    text = "| Product | Customers |\n|---|---|\n| A | 120 |\n| B | 80 |\n| Total | 150 |\n"
    given = [recipe(f"n{i}", None, status="not_in_data", reason="No.") for i in (1, 2, 3)]
    assert check(text, FELL, given)["n3"].verdict == "unchecked"


def test_the_cause_can_still_be_another_value_of_a_long_column() -> None:
    data = "region,product,net_amount\n" + "".join(
        f"R{i % 30},P{i % 2},{1000 + i * i}\n" for i in range(60)
    )
    picked = part("sum", "net_amount", on("region", "=", "R1"), on("product", "=", "P1"))
    right = 2 * 1000 + 7 * 7 + 37 * 37
    out = one(f"Sales were ₹{right:,}.", recipe("n1", "value", picked), data)
    assert (out.verdict, out.cause) == ("wrong", "the figure for R7")
