"""Attack on the arithmetic: each test fails on the current code and names one real problem."""

from __future__ import annotations

import io
from typing import Any

import openpyxl
import pytest

from numbercheck.engine import FigureResult, evaluate, open_check
from numbercheck.recipe import Recipe
from numbercheck.setup_file import read_setup

from .golden import down, part, recipe, up
from .helpers import INR, check

NO_SCALE = "amounts: {currency: INR}"


def on(column: str, op: str, *values: Any) -> dict[str, Any]:
    return {"column": column, "op": op, "values": list(values), "role": "slice"}


def limit(id: str) -> Recipe:
    return recipe(id, None, status="condition")


def from_excel(text: str, rows: list[list[Any]], given: Recipe, percent: bool) -> FigureResult:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "sales"
    for row in rows:
        sheet.append(row)
    if percent:
        for cell in sheet["B"][1:]:
            cell.number_format = "0%"
    out = io.BytesIO()
    book.save(out)
    opened = open_check(
        ("r.md", text.encode()), [("d.xlsx", out.getvalue())], read_setup(INR.encode())
    )
    try:
        return evaluate(opened, [given])[0]
    finally:
        opened.close()


Q1, Q2 = on("day", "=", "FY2027-Q1"), on("day", "=", "FY2027-Q2")
SALES, BEFORE = part("sum", "net_amount", Q2), part("sum", "net_amount", Q1)


# Wrong figures that become Correct ----------------------------------------------------------


@pytest.mark.parametrize("text", ["Orders added up to ₹104.", "The orders add up to ₹104."])
def test_added_up_to_is_a_sum_and_not_a_limit(text: str) -> None:
    data = "k,amount\n1,60\n2,40\n"
    out = check(text, data, [recipe("n1", "value", part("sum", "amount"))])["n1"]
    assert out.verdict == "wrong"


@pytest.mark.parametrize("column", ["margin", "Margin (%)"])
def test_a_percent_limit_is_not_compared_with_fractions(column: str) -> None:
    """2 products are below 15%, not 5: the query says margin < 15 where 15% is stored as 0.15."""
    data = f"product,{column}\na,0.05\nb,0.12\nc,0.18\nd,0.25\ne,0.31\n"
    low = part("count_rows", None, on(column, "<", {"ref": "n2"}))
    out = check(
        "5 products have a margin below 15%.", data, [recipe("n1", "value", low), limit("n2")]
    )
    assert out["n1"].verdict != "correct"


@pytest.mark.parametrize(
    ("text", "data", "setup"),
    [
        # the amounts may be in thousands, and nobody has said so
        ("3 orders were below ₹5 lakh.", "id,net_amount\n1,200\n2,700\n3,900\n", NO_SCALE),
        # the amounts are in rupees
        ("3 orders were below $5,000.", "id,net_amount\n1,200\n2,700\n3,900\n", INR),
        # one of the amounts is in dollars
        ("2 orders were below ₹1 lakh.", "id,currency,net_amount\n1,INR,90000\n2,USD,90000\n", INR),
    ],
    ids=["unknown scale", "other currency", "two currencies"],
)
def test_a_money_limit_needs_the_same_scale_and_currency(text: str, data: str, setup: str) -> None:
    low = part("count_rows", None, on("net_amount", "<", {"ref": "n2"}))
    out = check(text, data, [recipe("n1", "value", low), limit("n2")], setup)
    assert out["n1"].verdict != "correct"


def test_growth_over_two_currencies_is_not_correct_whatever_the_column_is_called() -> None:
    data = (
        "day,currency,units,unit_price\n2026-05-01,INR,10,100\n2026-05-02,USD,10,2\n"
        "2026-08-01,INR,10,100\n2026-08-02,USD,10,53\n"
    )
    now, then = (
        part("sum", "unit_price", q, combine="times", other_column="units") for q in (Q2, Q1)
    )
    given = recipe("n1", "change", now, then, **up("grew"))
    assert check("Sales grew 50% in Q2.", data, [given])["n1"].verdict != "correct"


@pytest.mark.parametrize("odd", ["n/a", "Rs", "Euro"])
def test_one_odd_currency_code_does_not_switch_the_currency_check_off(odd: str) -> None:
    data = f"id,currency,amount\n1,INR,1000\n2,{odd},60\n3,USD,40\n"
    given = recipe("n1", "value", part("sum", "amount"))
    assert check("Sales were ₹1,100.", data, [given])["n1"].verdict != "correct"


def test_a_range_with_fell_is_not_correct_when_the_data_rose() -> None:
    data = "day,net_amount\n2026-05-01,100\n2026-08-01,111\n"
    given = [recipe(i, "change", SALES, BEFORE, **down("fell")) for i in ("n1", "n2")]
    out = check("Sales fell 10-12% in Q2.", data, given)
    assert {r.verdict for r in out.values()} == {"wrong"}


NORTH, CHAIRS = on("region", "=", "North"), on("product", "=", "Chairs")


@pytest.mark.parametrize(
    ("row", "filters"),
    [
        ("north,chairs,2026-05-03,500", [NORTH, CHAIRS]),  # both written in small letters
        (",Chairs,,500", [NORTH, Q1]),  # both blank
        ("North,Chairs,,500", [on("day", ">=", "2026-04"), on("day", "<=", "2026-08")]),
    ],
    ids=["two spellings", "two blanks", "from and up to"],
)
def test_a_row_that_is_uncertain_in_two_conditions_is_a_doubt(
    row: str, filters: list[dict[str, Any]]
) -> None:
    data = f"region,product,day,amount\nNorth,Chairs,2026-05-01,100\nNorth,Chairs,2026-05-02,200\n{row}\n"
    given = recipe("n1", "value", part("sum", "amount", *filters))
    out = check("It came to ₹300.", data, [given])["n1"]
    assert (out.verdict, bool(out.reasons)) == ("check", True)


@pytest.mark.parametrize(
    ("wanted", "written"),
    [("Cancelled", "Cancelled\t"), ("Cancelled", '"Cancelled\n"'), ("Not paid", "Not  paid")],
    ids=["tab", "line break", "two spaces"],
)
def test_a_value_that_differs_only_by_white_space_is_a_doubt(wanted: str, written: str) -> None:
    data = f"k,status,amount\n1,Paid,100\n2,{wanted},50\n3,{written},70\n"
    given = recipe("n1", "value", part("sum", "amount", on("status", "!=", wanted)))
    assert check("Sales were ₹170.", data, [given])["n1"].verdict == "check"


# Right figures that become Wrong -----------------------------------------------------------------


def test_a_range_with_fell_is_correct_when_the_data_fell() -> None:
    data = "day,net_amount\n2026-05-01,100\n2026-08-01,89\n"
    given = [recipe(i, "change", SALES, BEFORE, **down("fell")) for i in ("n1", "n2")]
    out = check("Sales fell 10-12% in Q2.", data, given)
    assert {r.verdict for r in out.values()} == {"correct"}


@pytest.mark.parametrize(
    ("text", "header", "function", "values"),
    [
        ("The average margin was 18.2%.", "margin", "avg", [0.05, 0.12, 0.18, 0.25, 0.31]),
        ("The best attainment was 110%.", "Attainment %", "max", [0.85, 1.1, 0.97]),
    ],
)
def test_percent_cells_in_excel_do_not_make_a_right_figure_wrong(
    text: str, header: str, function: str, values: list[float]
) -> None:
    rows: list[list[Any]] = [["k", header], *[[f"r{i}", v] for i, v in enumerate(values)]]
    out = from_excel(text, rows, recipe("n1", "value", part(function, header)), percent=True)
    assert out.verdict != "wrong"


def test_a_value_that_excel_worked_out_is_read() -> None:
    """=100/3 is kept as 33.3333333333333, which has 13 decimals."""
    rows: list[list[Any]] = [["k", "cost"], *[[f"r{i}", 10] for i in range(29)], ["z", 100 / 3]]
    given = recipe("n1", "value", part("sum", "cost"))
    assert from_excel("Costs were ₹323.33.", rows, given, percent=False).verdict == "correct"


def test_a_share_with_one_unknown_scale_is_not_simply_wrong() -> None:
    data = "month,Sales (₹ lakh),Cost\nJan,100,40\n"
    given = recipe("n1", "ratio", part("sum", "Cost"), part("sum", "Sales (₹ lakh)"))
    assert check("Costs were 40% of sales.", data, [given], NO_SCALE)["n1"].verdict != "wrong"


def test_a_change_between_tables_of_unknown_scale_is_not_simply_wrong() -> None:
    data = {"actual": "month,sales\nJan,11000000\n", "plan": "month,budget\nJan,100\n"}
    a, b = {**part("sum", "sales"), "table": "actual"}, {**part("sum", "budget"), "table": "plan"}
    given = recipe("n1", "change", a, b, **up("above"))
    out = check("Sales were 10% above budget.", data, [given], NO_SCALE)["n1"]
    assert out.verdict != "wrong" or any("scale" in r for r in out.reasons)


# Words that say less than the query ---------------------------------------------------------------


def test_the_explanation_says_which_table_was_used() -> None:
    data = {"sales_2025": "region,sales\nN,100\n", "sales_2026": "region,sales\nN,150\n"}
    old = {**part("sum", "sales"), "table": "sales_2025"}
    out = check("Sales in 2026 were ₹100.", data, [recipe("n1", "value", old)])["n1"]
    assert "sales_2025" in out.explanation


def test_the_explanation_says_which_date_was_used() -> None:
    data = "order_date,paid_date,amount\n2026-05-01,2026-07-15,100\n2026-07-02,2026-07-20,40\n"
    given = recipe("n1", "value", part("sum", "amount", on("paid_date", "=", "FY2027-Q2")))
    assert "paid_date" in check("Orders in Q2 came to ₹140.", data, [given])["n1"].explanation


# Crashes --------------------------------------------------------------------------------------------


def test_a_windows_line_break_in_the_first_row_does_not_crash() -> None:
    data = 'office,units\r\n"High Street\r\nLeeds",3\r\nYork,4\r\n'
    given = recipe("n1", "value", part("sum", "units"))
    assert check("There were 7 units.", data, [given])["n1"].verdict == "correct"
