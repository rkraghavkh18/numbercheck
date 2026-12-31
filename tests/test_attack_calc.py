"""Cases around the problems in the arithmetic: the same mistakes in other places, and ordinary
sentences that must stay Correct. Facts that the reader of the files finds are set by hand."""

from __future__ import annotations

from typing import Any

import pytest

from numbercheck.calc import CannotCheck
from numbercheck.engine import Check, FigureResult, evaluate
from numbercheck.recipe import MOST_FILTERS, MOST_VALUES, Recipe

from .golden import part, recipe, up
from .helpers import INR, opened

NO_SCALE = "fiscal_year_starts: April\namounts: {currency: INR}"
NOTHING = "{}"
UNITS = "amounts: {scale: units}"


def on(column: str, op: str, *values: Any) -> dict[str, Any]:
    return {"column": column, "op": op, "values": list(values), "role": "slice"}


def ready(
    text: str,
    data: str | dict[str, str],
    setup: str = INR,
    table: dict[str, Any] | None = None,
    **columns: dict[str, Any],
) -> Check:
    """A report with its data. `table` and `columns` are facts about the table called "sales"."""
    found = opened(text, data, setup)
    files = []
    for file in found.files:
        tables = [
            t.model_copy(
                update={
                    **(table or {}),
                    "columns": [c.model_copy(update=columns.get(c.name, {})) for c in t.columns],
                }
            )
            if t.name == "sales"
            else t
            for t in file.tables
        ]
        files.append(file.model_copy(update={"tables": tables}))
    return Check(found.report, found.findings, files, found.setup, found.store)


def judged(check: Check, formula: str, *parts: dict[str, Any], **more: Any) -> FigureResult:
    """The first number of the report, with the others as its limits."""
    limits = [recipe(f.id, None, status="condition") for f in check.findings.figures[1:]]
    return evaluate(check, [recipe("n1", formula, *parts, **more), *limits])[0]


def verdict(check: Check, formula: str, *parts: dict[str, Any], **more: Any) -> str:
    return judged(check, formula, *parts, **more).verdict


def other_ways(check: Check, given: Recipe) -> dict[str, str]:
    """What the calculation gives if a doubt is settled the other way."""
    found = check.calculator.alternatives(given)
    return {words: f"{result.value.normalize():f}" for result, words in found}


TOTAL = part("sum", "amount")
N2 = {"ref": "n2"}


# Rows in doubt ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("row", "filters"),
    [
        ("South,,,500", [on("region", "=", "North"), on("product", "=", "Chairs")]),
        ("north,Desks,2026-05-03,500", [on("region", "=", "North"), on("product", "=", "Chairs")]),
        (",Chairs,2025-01-01,500", [on("region", "=", "North"), on("day", "=", "FY2027-Q1")]),
        # both spellings are named, so nothing is open
        (
            "North,chairs,2026-05-03,0",
            [on("product", "in", "Chairs", "chairs"), on("region", "=", "North")],
        ),
    ],
    ids=["another region", "another product", "another year", "both spellings"],
)
def test_a_row_that_one_condition_leaves_out_for_certain_is_no_doubt(
    row: str, filters: list[dict[str, Any]]
) -> None:
    data = (
        "region,product,day,amount\nNorth,Chairs,2026-05-01,100\nNorth,Chairs,2026-05-02,200\n"
        f"{row}\n"
    )
    out = judged(ready("It came to ₹300.", data), "value", part("sum", "amount", *filters))
    assert (out.verdict, out.reasons) == ("correct", [])


@pytest.mark.parametrize(
    "other",
    ["New\u00a0York", "NEW YORK ", "\u200bNew York", "New\u202fYork", "New Yo\u00adrk", "New\x0bYork"],
)  # fmt: skip
def test_values_that_look_the_same_are_a_doubt(other: str) -> None:
    data = f'region,amount\nNew York,100\n"{other}",50\nNewark,30\n'
    york = part("sum", "amount", on("region", "=", "New York"))
    assert verdict(ready("New York sold ₹100.", data), "value", york) == "check"
    regions = ready("There were 3 regions.", data)
    assert verdict(regions, "value", part("count_distinct", "region")) == "check"


def test_values_that_look_different_are_no_doubt() -> None:
    data = "region,amount\nNew York,100\nNewYork West,50\nNewark,30\n"
    york = part("sum", "amount", on("region", "=", "New York"))
    assert verdict(ready("New York sold ₹100.", data), "value", york) == "correct"
    regions = ready("There were 3 regions.", data)
    assert verdict(regions, "value", part("count_distinct", "region")) == "correct"


# Limits in percent -------------------------------------------------------------------------------


def below(column: str, op: str = "<") -> dict[str, Any]:
    return part("count_rows", None, on(column, op, N2))


FRACTIONS = "k,{}\na,0.05\nb,0.12\nc,0.18\nd,0.25\ne,0.31\n"
PERCENTAGES = "k,{}\na,5\nb,12\nc,18\nd,25\ne,31\n"
SIGNS = "k,{}\na,5%\nb,12%\nc,18%\nd,25%\ne,31%\n"


@pytest.mark.parametrize(
    ("data", "column"),
    [
        (SIGNS, "margin"),
        (PERCENTAGES, "Margin (%)"),
        (PERCENTAGES, "margin_pct"),
        (PERCENTAGES, "MarginPercent"),
        (PERCENTAGES, "discount percentage"),
    ],
)
@pytest.mark.parametrize("limit", ["15%", "15 per cent", "1,500 bps"])
def test_a_percent_limit_fits_a_column_that_says_it_holds_percentages(
    data: str, column: str, limit: str
) -> None:
    text = "{} products have a margin below " + limit + "."
    two = judged(ready(text.format(2), data.format(column)), "value", below(column))
    assert (two.verdict, two.reasons) == ("correct", [])
    assert verdict(ready(text.format(5), data.format(column)), "value", below(column)) == "wrong"


def test_a_percent_limit_fits_cells_that_are_shown_with_a_percent_sign() -> None:
    fractions = FRACTIONS.format("margin")
    for count, expected in ((2, "correct"), (5, "wrong")):
        check = ready(
            f"{count} products have a margin below 15%.", fractions, margin={"percent": True}
        )
        assert verdict(check, "value", below("margin")) == expected


@pytest.mark.parametrize(
    ("data", "column"),
    [
        (FRACTIONS, "margin"), (FRACTIONS, "Margin (%)"), (FRACTIONS, "margin_pct"),
        (PERCENTAGES, "margin"), (PERCENTAGES, "discount"), (PERCENTAGES, "gst"),
    ],
)  # fmt: skip
def test_a_guess_about_percentages_is_a_doubt(data: str, column: str) -> None:
    check = ready("2 products have a margin below 15%.", data.format(column))
    assert verdict(check, "value", below(column)) == "check"


def test_fractions_above_one_are_noticed_by_the_limit() -> None:
    """Under a % sign, 1.1 could be 1.1%. A limit of 90% fits only if it is 110%."""
    data = "k,Attainment %\na,0.85\nb,1.1\nc,0.97\n"
    text = "{} regions stayed below 90%."
    assert verdict(ready(text.format(1), data), "value", below("Attainment %")) == "check"
    assert verdict(ready(text.format(3), data), "value", below("Attainment %")) != "correct"
    small = "k,Defects %\na,0.4\nb,1.2\nc,1.9\n"
    for limit, count in (("1.5%", 2), ("2%", 3)):
        check = ready(f"{count} lines had defects below {limit}.", small)
        assert verdict(check, "value", below("Defects %")) == "correct"


def test_a_limit_of_nothing_needs_no_unit() -> None:
    data = "k,margin,net_amount\na,-0.1,-5\nb,0.2,7\n"
    for column, limit in (("margin", "0%"), ("net_amount", "₹0")):
        check = ready(f"1 product was below {limit}.", data, NO_SCALE)
        out = judged(check, "value", below(column))
        assert (out.verdict, out.reasons) == ("correct", []), column


@pytest.mark.parametrize(
    ("value", "verdict_"), [("15%", "correct"), ("15", "check"), ("0.15", "check")]
)
def test_a_percentage_written_by_claude_follows_the_same_rule(value: str, verdict_: str) -> None:
    check = ready("There were 2 products.", SIGNS.format("margin"))
    given = part("count_rows", None, on("margin", "<", value))
    out = judged(check, "value", given)
    assert out.verdict == verdict_ or (value == "0.15" and out.verdict != "correct")


def test_a_limit_that_cannot_belong_to_the_column_is_refused() -> None:
    check = ready("5 products were below ₹15.", SIGNS.format("margin"))
    assert verdict(check, "value", below("margin")) == "unchecked"
    check = ready("5 products were below double.", SIGNS.format("margin"))
    assert verdict(check, "value", below("margin")) == "unchecked"


# Limits in money ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "header", "setup"),
    [
        ("2 orders were below ₹5 lakh.", "net_amount", INR),
        ("2 orders were below 5,00,000.", "net_amount", INR),
        ("2 orders were below ₹0.05 crore.", "net_amount (INR)", UNITS),
        ("2 orders were below $500,000.", "net_amount (USD)", UNITS),
        ("2 orders were below 500,000 units.", "units", NO_SCALE),
        ("2 orders were below 500,000 units.", "units_sold", NOTHING),
    ],
)
def test_a_limit_that_fits_the_column_is_no_doubt(text: str, header: str, setup: str) -> None:
    data = f"id,{header}\n1,200000\n2,400000\n3,900000\n"
    out = judged(ready(text, data, setup), "value", below(header))
    assert (out.verdict, out.reasons) == ("correct", [])


def test_a_limit_is_converted_to_the_scale_of_the_column() -> None:
    data = "id,net_amount (₹ lakh)\n1,2\n2,4\n3,9\n"
    check = ready("2 orders were below ₹0.05 crore.", data, NOTHING)
    assert verdict(check, "value", below("net_amount (₹ lakh)")) == "correct"


def test_a_limit_in_money_for_a_column_that_does_not_say_money_is_a_doubt() -> None:
    check = ready("2 orders were below ₹500.", "id,order_total\n1,200\n2,400\n3,900\n")
    assert verdict(check, "value", below("order_total")) == "check"


CURRENCIES = "id,currency,units,{0}\n1,INR,3,90000\n2,INR,4,200000\n3,USD,5,1000\n"


@pytest.mark.parametrize("column", ["net_amount", "order_total"])
def test_a_limit_in_money_needs_rows_in_its_currency(column: str) -> None:
    data = CURRENCIES.format(column)
    rupees, dollars = on("currency", "=", "INR"), on("currency", "=", "USD")
    low = on(column, "<", N2)
    text = "1 order was below ₹1 lakh."
    assert verdict(ready(text, data), "value", part("count_rows", None, low, dollars)) != "correct"
    if column == "net_amount":
        assert (
            verdict(ready(text, data), "value", part("count_rows", None, low, rupees)) == "correct"
        )
    # one dollar order is above ₹50,000, and the limit does not see it
    high = part("sum", column, on(column, ">", N2))
    check = ready("₹2,90,000 came from orders above ₹50,000.", data)
    assert verdict(check, "value", high) != "correct"
    many = ready("2 orders had more than 3 units.", data)
    assert verdict(many, "value", part("count_rows", None, on("units", ">", N2))) == "correct"


def test_the_doubts_of_a_limit_count_for_the_figure_that_uses_it() -> None:
    data = "id,units\n1,1000\n2,2000\n3,3000\n"
    check = ready("1 order was above 2,025 units.", data)
    limit = check.figures["n2"].model_copy(update={"doubts": ["This could also be a year."]})
    check.figures["n2"] = limit
    out = judged(check, "value", below("units", ">"))
    assert (out.verdict, out.reasons) == ("check", ["This could also be a year."])
    about = ready("1 order was above roughly 2,500 units.", data)
    assert verdict(about, "value", below("units", ">")) == "check"


# Several currencies ------------------------------------------------------------------------------


MIXED = (
    "day,currency,units,unit_price,order_total,weight_kg,discount_pct\n"
    "2026-05-01,INR,10,100,1000,5,10\n2026-05-02,USD,10,2,20,6,20\n"
    "2026-08-01,INR,10,100,1000,7,15\n2026-08-02,USD,10,53,530,8,25\n"
)
Q1, Q2 = on("day", "=", "FY2027-Q1"), on("day", "=", "FY2027-Q2")


@pytest.mark.parametrize(
    ("text", "formula", "column", "function"),
    [
        ("Sales grew 50% in Q2.", "change", "order_total", "sum"),
        ("Sales were 150% of Q1.", "ratio", "order_total", "sum"),
        ("Prices grew 50% in Q2.", "change", "unit_price", "avg"),
        ("Orders of up to 1,000 stayed at 0%.", "change", "order_total", "max"),
    ],
)
def test_nothing_is_worked_out_over_two_currencies_in_silence(
    text: str, formula: str, column: str, function: str
) -> None:
    given = part(function, column, Q2), part(function, column, Q1)
    more = up("grew") if formula == "change" and "grew" in text else {}
    assert verdict(ready(text, MIXED), formula, *given, **more) != "correct"


def test_what_is_not_money_may_be_added_over_several_currencies() -> None:
    for text, given in (
        ("We sold 40 units.", part("sum", "units")),
        ("The goods weighed 26 kg.", part("sum", "weight_kg")),
        ("The average discount was 17.5%.", part("avg", "discount_pct")),
        ("There were 2 currencies.", part("count_distinct", "currency")),
    ):
        out = judged(ready(text, MIXED), "value", given)
        assert (out.verdict, out.reasons) == ("correct", []), text


def test_a_condition_on_a_year_or_a_grade_is_no_limit_in_money() -> None:
    data = "year,currency,priority,units\n2025,INR,1,3\n2026,INR,2,4\n2026,USD,3,5\n"
    for text, limit in (
        ("We sold 9 units.", on("year", "=", "2026")),
        ("We sold 9 units with a priority above 1.", on("priority", ">", N2)),
    ):
        out = judged(ready(text, data), "value", part("sum", "units", limit))
        assert (out.verdict, out.reasons) == ("correct", []), text


def test_growth_from_one_currency_into_another_is_a_doubt() -> None:
    data = "day,currency,order_total\n2026-05-01,INR,100\n2026-08-01,USD,150\n"
    given = part("sum", "order_total", Q2), part("sum", "order_total", Q1)
    out = judged(ready("Orders grew 50% in Q2.", data), "change", *given, **up("grew"))
    assert out.verdict == "check" and "USD and INR" in out.reasons[0]


@pytest.mark.parametrize("odd", ["", "n/a", "CZK", "US Dollar", "Rs"])
def test_an_unknown_or_empty_currency_is_one_of_its_own(odd: str) -> None:
    """The reader names the currency column even when a few of its values are unknown."""
    data = f"id,currency,amount\n1,INR,1000\n2,INR,60\n3,{odd},40\n"
    facts: dict[str, Any] = {"table": {"currency_column": "currency"}}
    assert verdict(ready("Sales were ₹1,100.", data, **facts), "value", TOTAL) == "unchecked"
    check = ready("Sales in rupees were ₹1,060.", data, **facts)
    rupees = part("sum", "amount", on("currency", "=", "INR"))
    assert verdict(check, "value", rupees) == ("correct" if odd else "check")
    if odd:
        only = part("sum", "amount", on("currency", "=", odd))
        assert verdict(ready("The rest was €40.", data, **facts), "value", only) != "correct"


def test_one_currency_in_many_spellings_does_not_hide_another() -> None:
    spelled = "\n".join(f"{i},{c},10" for i, c in enumerate(["usd", "USD", "Usd", "uSd", "USd"]))
    data = f"id,currency,amount\n{spelled}\n9,EUR,10\n"
    facts: dict[str, Any] = {"table": {"currency_column": "currency"}}
    assert verdict(ready("Sales were 60.", data, **facts), "value", TOTAL) == "unchecked"
    same = data.replace("EUR", "USD")
    assert verdict(ready("Sales were $60.", same, **facts), "value", TOTAL) == "correct"


def test_currencies_from_the_cell_formats_are_not_added() -> None:
    data = "region,amount\nNorth,100\nSouth,200\n"
    facts: dict[str, Any] = {"amount": {"currencies": ["EUR", "USD"], "currency": ""}}
    south = part("sum", "amount", on("region", "=", "South"))
    assert verdict(ready("Sales were ₹300.", data, **facts), "value", TOTAL) == "unchecked"
    assert verdict(ready("South sold ₹200.", data, **facts), "value", south) == "check"
    assert verdict(ready("There were 2 orders.", data, **facts), "value", part("count_rows", None)) == "correct"  # fmt: skip
    assert verdict(ready("1 order was below ₹150.", data, **facts), "value", below("amount")) == "unchecked"  # fmt: skip
    told = "amounts: {currency: INR, scale: units, columns: {amount: {currency: USD}}}"
    assert verdict(ready("Sales were $300.", data, told, **facts), "value", TOTAL) == "correct"


def test_the_doubts_of_a_column_count_only_where_it_is_used() -> None:
    data = "region,amount,units\nNorth,100,1\nSouth,200,2\n"
    facts = {"amount": {"doubts": ["Something is odd here."]}}
    for text, given in (
        ("Sales were ₹300.", TOTAL),
        ("There was 1 order above ₹150.", part("count_rows", None, on("amount", ">", N2))),
        ("Sales grew by 1.", part("count_distinct", "amount")),
    ):
        out = judged(ready(text, data, **facts), "value", given)  # type: ignore[arg-type]
        assert out.verdict != "correct" and "Something is odd here." in out.reasons, text
    fine = ready("We sold 3 units.", data, **facts)  # type: ignore[arg-type]
    assert verdict(fine, "value", part("sum", "units")) == "correct"


# Names of columns ---------------------------------------------------------------------------------


def test_a_price_per_unit_is_money_and_unit_sales_are_not() -> None:
    data = "units,unit_price,account_balance,unit_sales\n3,100,50,7\n"
    revenue = part("sum", "unit_price", combine="times", other_column="units")
    assert verdict(ready("Sales were ₹300.", data), "value", revenue) == "correct"
    assert verdict(ready("The balance is ₹50.", data), "value", part("sum", "account_balance")) == "correct"  # fmt: skip
    assert verdict(ready("We sold 7 units.", data, NOTHING), "value", part("sum", "unit_sales")) == "correct"  # fmt: skip
    # the amounts are in lakh, which says nothing about a price
    lakhs = "amounts: {currency: INR, scale: lakhs}"
    price = part("max", "unit_price")
    assert verdict(ready("The price was ₹100.", data, lakhs), "value", price) == "check"


# Unknown scales ------------------------------------------------------------------------------------


def test_a_scale_that_cancels_out_is_no_doubt() -> None:
    data = "day,sales,cost\n2026-05-01,100,40\n2026-08-01,150,75\n"
    check = ready("Costs were 50% of sales.", data, NO_SCALE)
    assert verdict(check, "ratio", part("sum", "cost", Q2), part("sum", "sales", Q2)) == "correct"
    check = ready("Sales grew 50%.", data, NO_SCALE)
    given = part("sum", "sales", Q2), part("sum", "sales", Q1)
    assert verdict(check, "change", *given, **up("grew")) == "correct"


@pytest.mark.parametrize("known", ["sales", "cost"])
def test_a_share_with_one_unknown_scale_is_never_correct(known: str) -> None:
    setup = f"amounts: {{currency: INR, columns: {{{known}: {{scale: units}}}}}}"
    check = ready("Costs were 40% of sales.", "month,sales,cost\nJan,100,40\n", setup)
    share = part("sum", "cost"), part("sum", "sales")
    out = judged(check, "ratio", *share)
    assert out.verdict == "check" and any("scale" in r for r in out.reasons)


def test_a_change_between_two_shares_needs_one_scale_too() -> None:
    data = "day,sales,cost\n2026-05-01,100,40\n2026-08-01,100,50\n"
    shares = [part("sum", c, q) for q in (Q2, Q1) for c in ("cost", "sales")]
    setup = "fiscal_year_starts: April\namounts: {currency: INR, columns: {cost: {scale: units}}}"
    check = ready("The cost share rose 10 percentage points.", data, setup)
    assert verdict(check, "ratio_change", *shares, **up("rose")) == "check"


# The other way ------------------------------------------------------------------------------------


def test_nothing_in_doubt_means_no_other_way() -> None:
    check = ready("x", "region,amount\nNorth,100\nSouth,200\n")
    assert check.calculator.alternatives(recipe("n1", "value", TOTAL)) == []
    assert check.calculator.alternatives(recipe("n1", "value", part("sum", "nope"))) == []


def test_without_the_rows_that_look_like_totals() -> None:
    data = "region,amount\nNorth,100\nSouth,200\nTotal,300\n"
    check = ready("x", data, table={"total_rows": [4]})
    assert other_ways(check, recipe("n1", "value", TOTAL)) == {
        "without the row that looks like a total": "300"
    }
    north = part("sum", "amount", on("region", "=", "North"))
    share = other_ways(check, recipe("n1", "ratio", north, TOTAL))
    assert [f"{float(v):.4f}" for v in share.values()] == ["0.3333"]
    several = ready("x", data + "Sum,300\n", table={"total_rows": [4, 5]})
    assert other_ways(several, recipe("n1", "value", TOTAL)) == {
        "without the 2 rows that look like totals": "300"
    }


def test_rows_with_an_empty_cell_counted_or_filled_from_above() -> None:
    data = "region,amount\nNorth,100\n,200\nSouth,50\n,70\n"
    north = recipe("n1", "value", part("sum", "amount", on("region", "=", "North")))
    assert other_ways(ready("x", data), north) == {
        "if rows with no value in “region” are counted": "370",
        "if an empty cell in “region” means the value above it": "300",
    }
    rest = recipe("n1", "value", part("sum", "amount", on("region", "!=", "North")))
    assert other_ways(ready("x", data), rest) == {
        "if rows with no value in “region” are left out": "50",
        "if an empty cell in “region” means the value above it": "120",
    }


def test_rows_with_another_spelling_counted_or_left_out() -> None:
    data = "region,status,amount\nNorth,Paid,1\nnorth,Paid,2\nNorth,cancelled,4\n,Paid,8\nNorth,Cancelled,16\n"
    filters = on("region", "=", "North"), on("status", "!=", "Cancelled")
    given = recipe("n1", "value", part("sum", "amount", *filters))
    found = other_ways(ready("x", data), given)
    assert found["if all the rows in doubt are treated the other way"] == "11"
    spelled = "if rows that differ from the wanted value in “{}” only by capitals or spaces are {}"
    assert found[spelled.format("region", "counted")] == "7"
    assert found[spelled.format("status", "left out")] == "1"
    assert found["if rows with no value in “region” are counted"] == "13"
    regions = recipe("n1", "value", part("count_distinct", "region"))
    assert other_ways(ready("x", data), regions) == {
        "if values in “region” that differ only by capitals or spaces count as one": "1"
    }


def test_percentages_read_the_other_way() -> None:
    rate = part("max", "defect rate %")
    check = ready("x", "k,defect rate %\na,0.4\nb,0.2\n")
    assert other_ways(check, recipe("n1", "value", rate)) == {
        "if “defect rate %” holds percentages, not fractions": "0.004"
    }
    average = recipe("n1", "value", part("avg", "margin"))
    (found,) = ready("x", FRACTIONS.format("margin")).calculator.alternatives(average)
    assert (found[0].dimension, found[1]) == (
        "percent",
        "if “margin” holds fractions, so that 0.15 means 15%",
    )


def test_an_unknown_scale_is_tried_in_every_formula() -> None:
    plan = {"sales": "month,sales\nJan,11000000\n", "plan": "month,budget\nJan,100\n"}
    given = recipe("n1", "change", part("sum", "sales"), {**part("sum", "budget"), "table": "plan"})
    assert other_ways(ready("x", plan, NO_SCALE), given)[
        "if the amounts in “budget” are in lakhs"
    ] == "0.1"  # fmt: skip
    share = recipe("n1", "ratio", part("sum", "cost (₹ lakh)"), part("sum", "sales"))
    data = "month,cost (₹ lakh),sales\nJan,40,100\n"
    assert other_ways(ready("x", data, NO_SCALE), share)[
        "if the amounts in “sales” are in lakhs"
    ] == "0.4"  # fmt: skip
    few = ready("There was 1 order below ₹5 lakh.", "id,net_amount\n1,200\n2,700\n", NO_SCALE)
    count = recipe("n1", "value", below("net_amount"))
    assert other_ways(few, count) == {"if the amounts in “net_amount” are in thousands": "1"}


# Without end ---------------------------------------------------------------------------------------


def test_the_number_of_conditions_is_limited() -> None:
    check = ready("x", "k,units\na,1\nb,2\n")
    for count in (MOST_FILTERS, MOST_FILTERS + 1):
        many = [on("k", "!=", "a"), *[on("units", "!=", str(1000 + i)) for i in range(count - 1)]]
        given = recipe("n1", "value", part("sum", "units", *many))
        if count > MOST_FILTERS:
            with pytest.raises(CannotCheck, match="conditions"):
                check.calculator.compute(given)
        else:
            assert check.calculator.compute(given).value == 2


@pytest.mark.parametrize("column", ["k", "units", "day"])
@pytest.mark.parametrize("op", ["in", "!="])
def test_the_number_of_values_in_a_condition_is_limited(column: str, op: str) -> None:
    """Thousands of values in one condition made the database crash, and the program with it."""
    check = ready("x", "k,units,day\na,1,2026-05-01\nb,2,2026-05-02\n")
    first = {"k": "a", "units": "1", "day": "2026-05-01"}[column]
    others = {
        "k": [f"no {i}" for i in range(MOST_VALUES)],
        "units": [str(1000 + i) for i in range(MOST_VALUES)],
        "day": [f"{1000 + i}-01-01" for i in range(MOST_VALUES)],
    }[column]
    most = part("sum", "units", on(column, op, first, *others[1:]))
    expected = 1 if op == "in" else 2
    assert check.calculator.compute(recipe("n1", "value", most)).value == expected
    more = part("sum", "units", on(column, op, first, *others))
    with pytest.raises(CannotCheck, match="values"):
        check.calculator.compute(recipe("n1", "value", more))


def test_leaving_out_several_periods_keeps_rows_without_a_date() -> None:
    data = "day,units\n2026-05-01,1\n2026-06-01,2\n2026-07-01,4\n,8\n"
    given = recipe("n1", "value", part("sum", "units", on("day", "!=", "2026-05", "2026-06")))
    out = ready("x", data).calculator.compute(given)
    assert (out.value, out.doubts) == (12, ["1 row that matters has no value in “day”."])
