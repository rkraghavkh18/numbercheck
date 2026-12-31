"""Phase 2: how a verdict is reached. When anything is uncertain, a figure is not Correct."""

from __future__ import annotations

from typing import Any

import pytest

from numbercheck.engine import open_check
from numbercheck.recipe import Recipe
from numbercheck.setup_file import read_setup

from .golden import down, part, recipe, up
from .helpers import INR, check

DATA = """day,region,status,units,net_amount,rate
2026-04-05,North,Paid,10,1000000,10%
2026-05-05,South,Paid,20,2000000,12%
2026-07-05,North,Paid,15,1500000,14%
2026-08-05,South,Paid,18,1800000,15%
2026-09-05,South,Cancelled,4,400000,9%
"""


def on(column: str, op: str, *values: Any) -> dict[str, Any]:
    return {"column": column, "op": op, "values": list(values), "role": "slice"}


Q1, Q2 = on("day", "=", "FY2027-Q1"), on("day", "=", "FY2027-Q2")
PAID = on("status", "=", "Paid")
SALES = part("sum", "net_amount", PAID, Q2)
BEFORE = part("sum", "net_amount", PAID, Q1)


def one(text: str, given: Recipe, data: str = DATA, setup: str = INR) -> Any:
    return check(text, data, [given], setup)["n1"]


# Direction --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "direction", "verdict"),
    [
        ("Sales rose 10.0%.", up("rose"), "correct"),
        ("Sales fell 10.0%.", down("fell"), "wrong"),
        ("Sales fell 10.0%.", up("rose"), "check"),  # the word is not there
        ("Sales fell 10.0%.", {}, "check"),  # Claude missed the word
        ("Sales fell 10.0%.", up("fell"), "check"),  # Claude read it the wrong way round
        ("Sales moved 10.0%.", {}, "correct"),
    ],
)
def test_direction(text: str, direction: dict[str, str], verdict: str) -> None:
    assert one(text, recipe("n1", "change", SALES, BEFORE, **direction)).verdict == verdict


def test_the_size_of_a_fall_without_a_word_is_not_correct() -> None:
    out = one("The change was 9.1%.", recipe("n1", "change", BEFORE, SALES))
    assert out.verdict == "check"
    assert "which way" in out.reasons[0]


def test_a_signed_change_in_a_table_is_compared_with_its_sign() -> None:
    table = "| Region | Change (%) |\n|---|---|\n| All | {} |\n"
    given = recipe("n1", "change", BEFORE, SALES)
    assert one(table.format("-9.1"), given).verdict == "correct"
    assert one(table.format("9.1"), given).verdict == "wrong"


def test_a_calculation_that_is_not_a_change_next_to_a_direction_word_is_checked() -> None:
    out = one("Sales rose ₹33.00 lakh.", recipe("n1", "value", SALES))
    assert out.verdict == "check"


# Units -------------------------------------------------------------------------------------------


def test_a_percent_sign_for_a_change_between_percentages_is_wrong() -> None:
    a, b = part("max", "rate", Q2), part("max", "rate", Q1)
    given = recipe("n1", "difference", a, b, **up("rose"))
    out = one("The top rate rose 3%.", given)
    assert (out.verdict, out.cause) == ("wrong", "percent written for percentage points")
    assert one("The top rate rose 3 percentage points.", given).verdict == "correct"
    assert one("The top rate rose 300 bps.", given).verdict == "correct"


def test_the_wrong_currency_is_wrong_even_when_the_size_matches() -> None:
    given = recipe("n1", "value", SALES)
    assert one("Sales were ₹33 lakh.", given).verdict == "correct"
    out = one("Sales were $3.3 million.", given)
    assert (out.verdict, out.cause) == ("wrong", "the wrong currency")


def test_money_and_shares_are_not_mixed_up() -> None:
    assert one("It was 45%.", recipe("n1", "value", SALES)).verdict == "unchecked"
    assert one("It was ₹1.1.", recipe("n1", "ratio", SALES, BEFORE)).verdict == "unchecked"
    assert one("It was 1.1.", recipe("n1", "ratio", SALES, BEFORE)).verdict == "check"


def test_words_that_claim_a_ratio() -> None:
    data = "day,net_amount\n2026-04-01,100\n2026-07-01,201\n"
    a, b = part("sum", "net_amount", Q2), part("sum", "net_amount", Q1)
    for given in (recipe("n1", "ratio", a, b), recipe("n1", "change", a, b)):
        assert one("Sales doubled.", given, data).verdict == "correct"
        assert one("Sales tripled.", given, data).verdict == "wrong"


# Facts that are not known -----------------------------------------------------------------------


def test_an_unknown_scale_is_never_correct_and_never_wrong_for_that_alone() -> None:
    data = "k,net_amount\na,45.6\n"
    given = recipe("n1", "value", part("sum", "net_amount"))
    for text in ("Sales were ₹45.6 lakh.", "Sales were ₹45.6."):
        out = one(text, given, data, "amounts: {currency: INR}")
        assert out.verdict == "check", out
        assert any("single units" in r for r in out.reasons)


def test_an_unknown_currency_is_never_correct() -> None:
    out = one(
        "Sales were ₹33 lakh.",
        recipe("n1", "value", SALES),
        setup=INR.replace("currency: INR, ", ""),
    )
    assert out.verdict == "check"


def test_a_file_that_leaves_facts_open_raises_questions() -> None:
    opened = open_check(
        ("r.md", b"Net sales in Q2 were \xe2\x82\xb933 lakh."),
        [("sales.csv", b"day,net_amount\n03/04/2026,1\n05/06/2026,2\n")],
    )
    assert [q.id for q in opened.questions()] == [
        "fiscal_year_starts",
        "currency",
        "scale",
        "dates",
    ]
    opened.close()
    settled = open_check(
        ("r.md", b"Net sales in Q2 were \xe2\x82\xb933 lakh."),
        [("sales.csv", b"day,net_amount\n03/04/2026,1\n05/06/2026,2\n")],
        read_setup(f"{INR}dates: day_first".encode()),
    )
    assert settled.questions() == []
    settled.close()


# Other readings and the second read --------------------------------------------------------------


def other(why: str, *parts: dict[str, Any]) -> dict[str, Any]:
    return {"why": why, "formula": "value", "parts": [{**parts[0], "name": "a"}]}


def test_another_reading_that_fits_means_check_the_meaning() -> None:
    everything = part("sum", "net_amount", Q2)
    given = recipe(
        "n1", "value", SALES, other_readings=[other("Cancelled orders may count.", everything)]
    )
    out = one("Sales were ₹37 lakh.", given)
    assert out.verdict == "check"
    assert [(o.recalculated, o.matches) for o in out.other_readings] == [("₹37,00,000", True)]
    assert one("Sales were ₹33 lakh.", given).verdict == "correct"
    assert one("Sales were ₹39 lakh.", given).verdict == "wrong"


@pytest.mark.parametrize("opinion", ["different", "unsure", "missing"])
def test_the_second_read_only_takes_correct_away(opinion: Any) -> None:
    given = [recipe("n1", "value", SALES)]
    assert (
        check("Sales were ₹33 lakh.", DATA, given, second={"n1": ("same", "")})["n1"].verdict
        == "correct"
    )
    assert (
        check("Sales were ₹33 lakh.", DATA, given, second={"n1": (opinion, "")})["n1"].verdict
        == "check"
    )
    for answer in ("same", opinion):
        assert (
            check("Sales were ₹39 lakh.", DATA, given, second={"n1": (answer, "")})["n1"].verdict
            == "wrong"
        )


# Every number gets a result -------------------------------------------------------------------------


def test_missing_and_double_answers() -> None:
    out = check("Sales were ₹33 lakh and 33 units.", DATA, [recipe("n1", "value", SALES)] * 2)
    assert [r.verdict for r in out.values()] == ["unchecked", "unchecked"]
    assert out["n1"].no_answer
    assert out["n2"].headline == "Can't be checked: Claude didn't answer for this number."


def test_an_answer_for_a_number_that_does_not_exist_is_ignored() -> None:
    out = check(
        "Sales were ₹33 lakh.", DATA, [recipe("n1", "value", SALES), recipe("n9", "value", SALES)]
    )
    assert list(out) == ["n1"]


def test_a_limit_must_be_used() -> None:
    big = part("count_rows", None, on("net_amount", ">", {"ref": "n1"}))
    limit = recipe("n1", None, status="condition")
    text = "Above ₹15 lakh there were 2 orders."
    out = check(text, DATA, [limit, recipe("n2", "value", big)])
    assert (out["n1"].verdict, out["n2"].verdict) == ("limit", "correct")
    assert "above ₹15 lakh" in out["n2"].explanation
    assert check(text, DATA, [limit])["n1"].verdict == "unchecked"


def test_calculations_that_point_at_each_other_are_refused() -> None:
    def using(id: str, ref: str) -> Recipe:
        return recipe(id, "value", part("count_rows", None, on("units", ">", {"ref": ref})))

    out = check("Between 2 and 3 orders.", DATA, [using("n1", "n2"), using("n2", "n1")])
    assert {r.verdict for r in out.values()} == {"unchecked"}


def test_not_a_figure_is_not_believed_when_it_has_a_unit() -> None:
    given = recipe("n1", None, status="not_a_figure", reason="A plan name.")
    assert one("We are on plan 5.", given).verdict == "not_a_figure"
    assert one("We grew 5%.", given).verdict == "check"


def test_a_range_needs_the_same_calculation_for_both_ends() -> None:
    text = "Sales were ₹30-35 lakh."
    both = [recipe(i, "value", SALES) for i in ("n1", "n2")]
    assert {r.verdict for r in check(text, DATA, both).values()} == {"correct"}
    mixed = [recipe("n1", "value", SALES), recipe("n2", "value", BEFORE)]
    assert {r.verdict for r in check(text, DATA, mixed).values()} <= {"check", "wrong"}
    low = "Sales were ₹20-25 lakh."
    assert {r.verdict for r in check(low, DATA, both).values()} == {"wrong"}


# Likely causes --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("printed", "cause"),
    [
        ("₹30.0 lakh", "the figure for Q1 FY27"),
        ("₹37.0 lakh", "it matches without the condition “status is Paid”"),
        ("₹33.0 crore", "crore written for lakh"),
        ("₹33,00,000 lakh", "“lakh” does not belong here"),
        ("₹4.0 lakh", ""),  # only two digits, so no guessing
        ("₹99.9 lakh", ""),
    ],
)
def test_likely_causes(printed: str, cause: str) -> None:
    out = one(f"Sales were {printed}.", recipe("n1", "value", SALES))
    assert (out.verdict, out.cause) == ("wrong", cause)


def test_two_possible_causes_mean_no_hint() -> None:
    data = "region,qty\nN,111\nS,222\nW,222\n"
    given = recipe("n1", "value", part("sum", "qty", on("region", "=", "N")))
    assert one("It was 222.", given, data).cause == ""
    assert one("It was 222.", given, data.replace("W,222", "W,333")).cause == "the figure for S"


# Inside the report -----------------------------------------------------------------------------------


TABLE = "| Region | Orders | Share % |\n|---|---|---|\n| A | 10 | 50% |\n| B | 20 | 60% |\n| Total | {} | 90% |\n"


def test_a_total_that_contradicts_its_rows_is_wrong_without_data() -> None:
    nothing = [recipe(f"n{i}", None, status="not_in_data", reason="No.") for i in range(1, 7)]
    out = check(TABLE.format(31), DATA, nothing)
    assert out["n5"].verdict == "wrong"
    assert out["n5"].headline == "Wrong: the 2 rows printed above it add up to 30."
    assert out["n6"].verdict == "unchecked"  # percentages do not add up
    fine = check(TABLE.format(30), DATA, nothing)
    assert fine["n5"].verdict == "unchecked"  # agreeing rows prove nothing about the data
    assert fine["n5"].notes == ["It equals the sum of the 2 rows printed above it."]


def test_rounded_rows_may_miss_their_total_by_the_rounding() -> None:
    table = "| R | ₹ crore |\n|---|---|\n| A | 1.4 |\n| B | 1.4 |\n| Total | {} |\n"
    nothing = [recipe(f"n{i}", None, status="not_in_data", reason="No.") for i in range(1, 4)]
    assert check(table.format("2.9"), DATA, nothing)["n3"].verdict == "unchecked"
    assert check(table.format("3.0"), DATA, nothing)["n3"].verdict == "wrong"


def test_the_same_calculation_with_two_values_is_noted() -> None:
    given = [recipe("n1", "value", SALES), recipe("n2", "value", SALES)]
    out = check("Sales were ₹33.0 lakh. Sales of ₹33.4 lakh are good.", DATA, given)
    assert out["n1"].notes == ["The report also gives ₹33.4 lakh for the same calculation (n2)."]
    fine = check("Sales were ₹33.0 lakh. Sales of ₹0.33 crore are good.", DATA, given)
    assert fine["n1"].notes == []


def test_two_files_with_the_same_table_name_stay_apart() -> None:
    opened = open_check(
        ("r.md", b"It was 5."),
        [("sales.csv", b"k,qty\na,1\n"), ("SALES.csv", b"k,qty\na,2\n")],
    )
    assert list(opened.tables) == ["sales", "SALES 2"]
    opened.close()
