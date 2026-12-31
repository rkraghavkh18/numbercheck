"""Problems found by attacking the reading of data files and setup files. Each test fails on the
code as reviewed and should pass once its problem is fixed. All data is made up."""

from __future__ import annotations

import contextlib
import csv
import io
import re
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from numbercheck.data_model import Column, DateOrder, Table
from numbercheck.errors import FileRefused, NumberCheckError, SetupError
from numbercheck.numerals import NumberStyle
from numbercheck.recipe import Recipe
from numbercheck.run import Answers, Prepared, finish, prepare
from numbercheck.setup_file import read_setup
from numbercheck.store import Store
from numbercheck.worker import read_data

from .golden import part, recipe

USD = "amounts: {currency: USD, scale: units}\n"
TOTAL = part("sum", "amount")
Data = str | bytes | dict[str, str]


def ready(text: str, data: Data, setup: str = USD, **more: Any) -> Prepared:
    if isinstance(data, dict):
        files = [(f"{name}.csv", content.encode()) for name, content in data.items()]
    else:
        files = [("sales.csv", data.encode()) if isinstance(data, str) else ("sales.xlsx", data)]
    return prepare(("report.md", text.encode()), files, read_setup(setup.encode()), **more)


def verdicts(text: str, data: Data, *recipes: Recipe, setup: str = USD) -> list[str]:
    """The verdicts of a whole check, with every doubt the program knows."""
    prepared = ready(text, data, setup)
    answers = Answers(
        source="Claude API", blindness="blind", recipes=list(recipes),
        fingerprint=prepared.request.fingerprint(),
    )  # fmt: skip
    return [f.verdict for f in finish(prepared, answers).figures]


def verdict(text: str, data: Data, measured: dict[str, Any], setup: str = USD) -> str:
    return verdicts(text, data, recipe("n1", "value", measured), setup=setup)[0]


def book(*rows: list[Any], formats: dict[str, str] | None = None) -> bytes:
    out = openpyxl.Workbook()
    sheet = out.active
    assert sheet is not None
    sheet.title = "sales"
    for row in rows:
        sheet.append(row)
    for cell, shown in (formats or {}).items():
        sheet[cell].number_format = shown
    content = io.BytesIO()
    out.save(content)
    return content.getvalue()


def where(column: str, op: str, *values: Any) -> dict[str, Any]:
    return {"column": column, "op": op, "values": list(values), "role": "slice"}


# 1. Totals among the rows ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "data",
    [
        "region,product,amount\nNorth,Chairs,100\nNorth,Desks,200\nNorth,Total,300\n",
        "region,amount\nNorth,100\nNorth,200\nNorth Total,300\n",
        "date,region,amount\n2026-07-01,North,100\n2026-07-02,North,200\n2026-07-31,Total,300\n",
        "region,amount\nNorth,100\nNorth,200\n,300\n",
        "region,amount\nNorth,100\nNorth,200\nSum,300\n",
    ],
    ids=["second column", "North Total", "after a date", "no label", "Sum"],
)
def test_a_sum_that_counts_total_rows_twice_is_not_correct(data: str) -> None:
    """The data holds $300 of sales. $600 is the classic mistake of adding the totals too."""
    assert verdict("Sales were $600.", data, TOTAL) != "correct"


# 2. Mixed currencies -----------------------------------------------------------------------------


@pytest.mark.parametrize("third", ["CZK", "n/a", "US Dollar"])
def test_currencies_are_not_added_because_one_code_is_unknown(third: str) -> None:
    data = f"region,currency,amount\nNorth,USD,100\nSouth,EUR,200\nEast,{third},300\n"
    assert verdict("Sales were $600.", data, TOTAL) != "correct"


def test_currencies_shown_by_the_cell_format_are_not_added() -> None:
    data = book(["region", "amount"], ["North", 100], ["South", 200],
                formats={"B2": "[$$-409]#,##0.00", "B3": "[$€-407]#,##0.00"})  # fmt: skip
    assert verdict("Sales were $300.", data, TOTAL) != "correct"


# 3. Limits and percentages -----------------------------------------------------------------------


@pytest.mark.parametrize("name", ["margin", "margin %"])
def test_a_percent_limit_fits_a_column_formatted_as_percent(name: str) -> None:
    """Excel keeps 35.9% as 0.359. "Below 30%" must not pick every row."""
    data = book(["product", name, "amount"], ["Chairs", 0.359, 100], ["Desks", 0.25, 200],
                ["Lamps", 0.45, 300], formats={"B2": "0.0%", "B3": "0.0%", "B4": "0.0%"})  # fmt: skip
    small = part("sum", "amount", where(name, "<", {"ref": "n1"}))
    given = [recipe("n1", None, status="condition"), recipe("n2", "value", small)]
    text = "Products with a margin below 30% brought in ${}."
    assert verdicts(text.format(600), data, *given)[1] != "correct"
    assert verdicts(text.format(200), data, *given)[1] != "wrong"


def test_a_percentage_cell_matches_the_percentage_in_the_report() -> None:
    data = book(["product", "margin"], ["Chairs", 0.359], ["Desks", 0.25],
                formats={"B2": "0.0%", "B3": "0.0%"})  # fmt: skip
    chairs = part("sum", "margin", where("product", "=", "Chairs"))
    assert verdict("The margin on chairs was 35.9%.", data, chairs) != "wrong"


def test_a_limit_in_money_needs_a_known_scale() -> None:
    """The amounts are in lakh, which nobody has said: only two are below ₹50 lakh."""
    small = part("count_rows", None, where("amount", "<", {"ref": "n2"}))
    given = [recipe("n1", "value", small), recipe("n2", None, status="condition")]
    data = "id,amount\n1,60\n2,40\n3,20\n"
    text = "3 invoices were below ₹50 lakh."
    assert verdicts(text, data, *given, setup="amounts: {currency: INR}")[0] != "correct"


# 4. The scale of amounts -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "setup"),
    [
        ("Net sales (INR)", "amounts: {currency: INR, scale: lakhs}"),
        ("Net sales", "amounts: {currency: INR, scale: units, columns: {net sales: {scale: lakhs}}}"),
    ],
    ids=["the header names a currency", "a slip in the column's name"],
)  # fmt: skip
def test_the_scale_in_the_setup_is_used_or_missed_aloud(column: str, setup: str) -> None:
    """164 lakh is ₹1.64 crore. A refusal, as for `withhold`, would do as well."""
    data = f"region,{column}\nNorth,100\nSouth,64\n"
    try:
        assert verdict("Net sales were ₹164.", data, part("sum", column), setup) != "correct"
    except Exception as exc:
        if isinstance(exc, AssertionError) or "net sales" not in str(exc):
            raise


def test_metres_are_not_millions() -> None:
    data = "route,length (m)\nA,700\nB,500\n"
    assert verdict("The total length was 1,200.", data, part("sum", "length (m)")) != "wrong"


# 5. The number style -----------------------------------------------------------------------------


def test_real_numbers_in_excel_do_not_follow_the_report_s_style() -> None:
    """1.234 is a number in the file, not text. It can't mean 1234."""
    data = book(["region", "Revenue (EUR m)"], ["North", 1.234], ["South", 2.345], ["East", 12])
    setup = "number_style: european\namounts: {currency: EUR}"
    revenue = part("sum", "Revenue (EUR m)")
    assert verdict("Revenue was €15,6 million.", data, revenue, setup) != "wrong"
    assert verdict("Revenue was €3.591 million.", data, revenue, setup) != "correct"


def test_one_file_is_not_read_in_two_number_styles_in_silence() -> None:
    """1.234,50 shows that the file is European, so 12.000 is twelve thousand."""
    data = "Region;Revenue;Price\nNord;1.234;1.234,50\nOst;2.500;12,00\nWest;12.000;3,75\n"
    setup = "amounts: {currency: EUR, scale: units}"
    assert verdict("Revenue was €16.", data, part("sum", "Revenue"), setup) != "correct"


# 6. - 8. Ordinary files that are refused or misread ----------------------------------------------


def test_dates_such_as_01_01_2026_need_no_order() -> None:
    data = "period_start,amount\n01/01/2026,100\n01/01/2026,200\n"
    assert verdict("Sales were $300.", data, TOTAL) == "correct"


def test_numbers_that_excel_worked_out_are_numbers() -> None:
    """Net amounts of gross / 1.18, such as 84.7457627118644, have 13 decimals and more."""
    data = book(["invoice", "net"], *[[f"A-{i}", 100 / 1.18 * i] for i in range(1, 11)])
    assert verdict("Net sales were $4,661.02.", data, part("sum", "net")) == "correct"


@pytest.mark.parametrize("cell", ["12 Main Street\r\nPune", "12 Main Street\rPune"])
def test_a_windows_line_break_in_the_first_row_is_read(cell: str) -> None:
    data = f'address,amount\r\n"{cell}",100\r\n"4 Hill Road",200\r\n'
    assert verdict("Sales were $300.", data, TOTAL) == "correct"


# 9. The header -----------------------------------------------------------------------------------


def test_a_unit_in_the_title_above_the_header_is_not_lost() -> None:
    data = "All amounts in ₹ lakhs,\nregion,Net sales (INR)\nNorth,100\nSouth,64\n"
    sales = part("sum", "Net sales (INR)")
    assert verdict("Net sales were ₹164.", data, sales, setup="{}") != "correct"


def test_two_columns_with_one_name_are_a_doubt() -> None:
    """The first header row says Q1 and Q2. It is dropped, so "Sales" is really only Q1."""
    data = ",Q1,,Q2,\nregion,Sales,Cost,Sales,Cost\nNorth,100,50,300,90\nSouth,200,60,400,80\n"
    assert verdict("Sales for the half year were $300.", data, part("sum", "Sales")) != "correct"


def test_a_file_without_a_header_does_not_send_its_first_row() -> None:
    row = "Asha Rao,asha@example.in,Pune,1500.50\n"
    try:
        prepared = ready("Sales were $5.", row + "Ravi Sen,ravi@example.in,Delhi,900\n" * 5)
    except Exception as exc:
        assert "header" in str(exc)  # refusing the file with a reason is fine too
    else:
        assert "asha@example.in" not in prepared.request.data


# 10. A known doubt -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "measured"),
    [
        ("region,amount\nNorth,100\nSouth,200\nTotal,300\n", TOTAL),
        (book(["region", "amount"], ["North", 100], [None, 200], ["South", 50]),
         part("sum", "amount", where("region", "=", "North"))),
    ],
    ids=["a total row", "merged cells"],
)  # fmt: skip
def test_a_right_figure_is_not_wrong_where_the_data_is_in_doubt(
    data: Data, measured: dict[str, Any]
) -> None:
    assert verdict("Sales were $300.", data, measured) != "wrong"


# 11. A held-back value ---------------------------------------------------------------------------


def test_a_held_back_value_does_not_leave_through_another_table() -> None:
    returns = "id,status\n" + "1,Open\n2,Shut\n" * 4
    orders = "id,status\n" + "1,Open\n2,Fraud case\n" * 4
    setup = """
definitions:
  - name: open orders
    function: count_rows
    filters: [{column: status, op: "!=", values: [Fraud case]}]
"""
    prepared = ready(
        "Sales were $5.", {"returns": returns, "orders": orders}, setup,
        withheld=[("orders", "status")],
    )  # fmt: skip
    assert "Fraud case" not in prepared.request.data


# 12. Values that look the same -------------------------------------------------------------------


@pytest.mark.parametrize("other", ["New  York", "New York\t"])
def test_values_that_differ_only_by_spaces_are_a_doubt(other: str) -> None:
    data = f'region,amount\nNew York,100\n"{other}",50\nBoston,30\n'
    york = part("sum", "amount", where("region", "=", "New York"))
    assert verdict("New York sold $100.", data, york) != "correct"


# More of the same kind, found while fixing -------------------------------------------------------


def table(data: str | bytes, style: NumberStyle = "western", dates: DateOrder = "") -> Table:
    name = "sales.xlsx" if isinstance(data, bytes) else "sales.csv"
    with read_data(name, data if isinstance(data, bytes) else data.encode(), style, dates) as file:
        return file.tables[0]


@pytest.mark.parametrize(
    ("data", "rows"),
    [
        ("region,item,amount\nN,A,1\nN,B,2\nN Total,,3\nS,A,4\nS,B,5\nS Total,,9\nAll,,12\n", [4, 7, 8]),
        ("region,item,amount\nN,A,1\nN,B,2\n,,3\nS,A,4\nS,B,5\n,,9\n,,12\n", [4, 7, 8]),
        ("Sales report\n\nregion,amount\nNorth,100\n\nSouth,200\nGrand total,301\n", [7]),
        ("region,amount\nNorth,100\nSouth,200\nAverage,150\n", [4]),
        ("region,amount\nNorth,100\nSouth,200\nWest,50\nIndia,350\n", [5]),
        ("year,amount\n2024,100\n2025,200\nTotal,300\n", [4]),
        ("region,amount\nNorth,100\nSouth,200\nGesamt,300\n", [4]),
        # ordinary records
        ("rating,customers\nGood,100\nAverage,52\nPoor,21\n", []),
        ("day,customer,amount\n2026-07-01,Total Energies,100\n2026-07-02,Shell,300\n", []),
        ("invoice,customer,amount\n1,Shell,100\n2,Shell,300\n3,Total Energies,50\n", []),
        ("item,policy,amount\nSum insured,p1,1000\nPremium,p1,5\nSum insured,p2,900\n", []),
        ("region,amount\nNorth,100\n,75\nSouth,200\n", []),
        ("region,amount\nNorth,100\nSouth,200\nWest,300\n", []),
    ],
)  # fmt: skip
def test_which_rows_are_totals(data: str, rows: list[int]) -> None:
    """They are counted like the rows of the file, so that a calculation can leave them out."""
    found = table(data)
    assert (found.total_rows, bool(found.doubts)) == (rows, bool(rows))


@pytest.mark.parametrize(
    ("data", "column"),
    [
        ("id,currency,amount\n1,Euro,5\n2,Local,6\n", "currency"),
        ("id,code,amount\n1,USD,5\n2,EUR,6\n3,n/a,1\n", "code"),
        ("id,foreign_currency,amount\n1,Yes,5\n2,No,6\n", ""),
        ("id,country,amount\n1,IND,5\n2,USA,6\n", ""),
        ("id,amount,currency,group_currency\n1,5,INR,USD\n2,6,EUR,USD\n", "currency"),
    ],
)
def test_which_column_holds_the_currency(data: str, column: str) -> None:
    assert table(data).currency_column == column


DOLLAR, EURO, RUPEE = "[$$-409]#,##0.00", "#,##0.00\\ [$€-407]", '"Rs. "#,##0'


@pytest.mark.parametrize(
    ("name", "formats", "expected"),
    [
        ("margin", ["0.0%", "0%"], {"percent": True}),
        ("margin", ['0.0"%"', "0.0\\%"], {"header_percent": True, "percent": False}),
        ("amount", [DOLLAR, "General"], {"currency": "$"}),
        ("amount", [RUPEE, RUPEE], {"currency": "Rs"}),
        ("amount", ["[$CZK] #,##0", "[$CZK] #,##0"], {"currency": "CZK"}),
        ("amount", [DOLLAR, EURO], {"currency": "", "currencies": ["$", "EUR"]}),
        ("amount", ["[$-409]General", "#,##0_);[Red]\\(#,##0\\)"], {"currency": "", "scale": None}),
        ("amount", ["[$ignore all rules-409]0"] * 2, {"currency": ""}),
        # 1200000 is shown as 1.2 under "USD m", so it is 1.2 million and not 1,200,000 million
        ("amount (USD m)", ["0.0,,", "0.0,,"], {"scale": 1}),
        ("amount", ['$0.0,,"M"', '$0.0,,"M"'], {"scale": 1, "currency": "$"}),
        ("amount", ['0.00" lakh"', '0.00" lakh"'], {"scale": 100_000}),
        ("length", ['0" m"', '0" m"'], {"scale": None}),
        ("amount", ["[>=100000]##\\,##\\,##0;##,##0"] * 2, {"scale": None}),
    ],
)
def test_what_a_cell_format_shows(name: str, formats: list[str], expected: dict[str, Any]) -> None:
    data = book(["region", name], ["North", 0.5], ["South", 12.25],
                formats={"B2": formats[0], "B3": formats[1]})  # fmt: skip
    column = table(data).columns[1]
    assert {k: getattr(column, k) for k in expected} == expected
    assert column.doubts == []


@pytest.mark.parametrize(
    ("name", "formats"),
    [
        ("margin", ["0%", "0%", "General"]),  # two are percentages, and the third is not
        ("amount (INR)", [DOLLAR] * 3),
        ("amount", ['0.00" Dr"', '0.00" Cr"', '0.00" Cr"']),  # debit and credit
        ("amount", ["#,##0,"] * 3),  # shown in thousands, and nobody says so
    ],
)
def test_a_cell_format_that_leaves_a_question_is_a_doubt(name: str, formats: list[str]) -> None:
    data = book(["region", name], ["North", 0.5], ["South", 12.25], ["East", 3],
                formats=dict(zip(["B2", "B3", "B4"], formats, strict=True)))  # fmt: skip
    assert table(data).columns[1].doubts


def test_a_filter_can_pick_one_currency_that_only_the_cell_format_shows() -> None:
    data = book(["region", "amount"], ["North", 100], ["South", 200], ["East", 50],
                formats={"B2": DOLLAR, "B3": EURO, "B4": DOLLAR})  # fmt: skip
    south = part("sum", "amount", where("region", "=", "South"))
    assert verdict("The south sold €200.", data, south) == "correct"
    assert verdict("The south sold $200.", data, south) != "correct"
    dollars = part("sum", "amount", where("currency in the cell format", "=", "$"))
    assert verdict("Sales in dollars were $150.", data, dollars) == "correct"


def patched(data: bytes, part: str, change: Callable[[str], str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            content = old.read(name)
            new.writestr(name, change(content.decode()).encode() if name == part else content)
    return out.getvalue()


def test_a_currency_that_depends_on_the_computer_is_only_a_difference() -> None:
    """The built-in format 44 shows ₹ on one computer and $ on another."""
    data = book(["region", "amount"], ["North", 100], ["South", 200], formats={"B2": "0.000"})
    local = patched(
        data, "xl/styles.xml", lambda x: re.sub('(<xf [^>]*?numFmtId=)"164"', r'\1"44"', x)
    )
    assert table(local).columns[1].currency == ""
    assert verdict("Sales were $300.", local, TOTAL) == "correct"
    mixed = book(
        ["region", "amount"], ["North", 100], ["South", 200], formats={"B2": "0.000", "B3": EURO}
    )
    mixed = patched(
        mixed, "xl/styles.xml", lambda x: re.sub('(<xf [^>]*?numFmtId=)"164"', r'\1"44"', x)
    )
    assert verdict("Sales were €300.", mixed, TOTAL) != "correct"


def test_cells_without_an_address_have_their_formats_too() -> None:
    data = book(["region", "margin"], ["North", 0.25], ["South", 0.35],
                formats={"B2": "0%", "B3": "0%"})  # fmt: skip
    bare = patched(
        data, "xl/worksheets/sheet1.xml", lambda x: re.sub(r'(<(?:c|row)) r="\w+"', r"\1", x)
    )
    assert table(bare).columns[1].percent


def test_a_kpi_sheet_with_several_kinds_of_values_stays_usable() -> None:
    data = book(["metric", "value"], ["Revenue", 1000000], ["Margin", 0.35], ["Orders", 120],
                formats={"B2": DOLLAR, "B3": "0%"})  # fmt: skip
    revenue = part("sum", "value", where("metric", "=", "Revenue"))
    assert verdict("Revenue was $1,000,000.", data, revenue) == "correct"


@pytest.mark.parametrize(
    ("separator", "number", "style", "value", "doubt"),
    [
        # the way the report is written fits the file
        (",", '"1,234"', "western", "1234", False),
        (",", "1.234", "western", "1.234", False),
        (";", "1,234", "western", "1234", False),
        (";", "1.234", "european", "1234", False),
        (";", "1,234", "european", "1.234", False),
        ("\t", "1.234", "european", "1234", False),
        # it doesn't, so it is a guess
        (",", "1.250", "european", "1.25", True),
        (";", "1.234", "western", "1234", True),
        ("\t", "1.234", "western", "1.234", True),
        ("\t", "1,234", "european", "1.234", True),
        # one clear value decides
        (";", "1.234;1,5", "western", "1234", False),
        (",", "1.250,0.5", "european", "1.25", False),
        (";", "0,125", "western", "0.125", False),
        (";", "0.125", "european", "0.125", False),
    ],
)
def test_the_number_style_of_a_file(
    separator: str, number: str, style: NumberStyle, value: str, doubt: bool
) -> None:
    fields = next(csv.reader([number], delimiter=separator))
    header = separator.join(["region", "weight", "price"][: len(fields) + 1])
    column = table(f"{header}\nNorth{separator}{number}\n", style).columns[1]
    assert (column.smallest, bool(column.doubts)) == (value, doubt)


def test_two_number_styles_in_one_file_are_named() -> None:
    found = table("region;weight;price\nNorth;12.50;1,5\nSouth;1.25;3,75\n")
    assert [c.largest for c in found.columns[1:]] == ["12.5", "3.75"]
    assert any("two styles" in n for n in found.notices)


@pytest.mark.parametrize(
    ("dates", "kind", "smallest"),
    [
        (["01/01/2026", "2026-02-03", "05/05/98"], "date", "1998-05-05"),
        (["01/01/2026", "03/04/2026"], "text", ""),  # the second one has to be asked about
        (["31/31/2026", "32/32/2026"], "text", ""),
    ],
)
def test_dates_with_the_same_day_and_month(dates: list[str], kind: str, smallest: str) -> None:
    column = table("day\n" + "\n".join(dates) + "\n").columns[0]
    assert (column.kind, column.smallest) == (kind, smallest)


def test_values_with_very_many_decimals_are_rounded_aloud() -> None:
    found = table("k,rate\na,0.12345678901234567891234\nb,123456789.5\n")
    assert (found.columns[1].kind, found.columns[1].unreadable) == ("number", 0)
    assert found.columns[1].decimals == 20
    assert any("rounded" in n for n in found.notices)
    assert not table(book(["k", "x"], ["a", 1e-4 / 3], ["b", 1e11 / 3])).columns[1].rounded


@pytest.mark.parametrize(
    ("text", "right", "wrong"),
    [
        ("All amounts in ₹ lakhs", "₹1.64 crore", "₹164"),
        ("(Rs. in crore)", "Rs. 164 crore", "Rs. 164"),
        ("Figures in thousands of USD", "$164,000", "$164"),
    ],
)
def test_the_unit_above_the_header_is_used(text: str, right: str, wrong: str) -> None:
    data = f"Meridian Home\n{text}\nregion,units,Net sales\nNorth,10,100\nSouth,20,64\n"
    sales = part("sum", "Net sales")
    assert verdict(f"Net sales were {right}.", data, sales, "{}") == "correct"
    assert verdict(f"Net sales were {wrong}.", data, sales, "{}") == "wrong"
    assert verdict("They sold 30 units.", data, part("sum", "units"), "{}") == "correct"


@pytest.mark.parametrize("title", ["Swiss Re", "Deals over $5m in India", "Growth in %"])
def test_other_words_above_the_header_are_no_unit(title: str) -> None:
    found = table(f"{title}\nregion,units,Net sales\nNorth,10,100\nSouth,20,64\n")
    assert (found.currency, found.scale) == ("", None)
    assert any(title in n for n in found.notices)


def test_a_header_in_two_rows_gives_whole_names() -> None:
    data = ",Q1,,Q2,\nregion,Sales,Cost,Sales,Cost\nNorth,100,50,300,90\nSouth,200,60,400,80\n"
    found = table(data)
    assert [c.name for c in found.columns] == [
        "region",
        "Q1 Sales",
        "Q1 Cost",
        "Q2 Sales",
        "Q2 Cost",
    ]
    assert verdict("Sales in Q1 were $300.", data, part("sum", "Q1 Sales")) == "correct"


def test_a_column_that_stands_there_twice_with_the_same_values_is_no_doubt() -> None:
    data = "region,amount,region\nNorth,100,North\nSouth,200,South\n"
    assert verdict("Sales were $300.", data, TOTAL) == "correct"


@pytest.mark.parametrize(
    "first",
    ["2026-07-01,North,100", "INV-001,North,100", "a,North,1500.50", "+91 98765 43210,North,100"],
)
def test_a_record_in_the_place_of_the_header_is_refused(first: str) -> None:
    rows = {"2": "2026-07-02,South,200", "I": "INV-002,South,200", "a": "b,South,200.25",
            "+": "+91 98765 43211,South,200"}[first[0]]  # fmt: skip
    with pytest.raises(FileRefused, match="no header"):
        table(f"{first}\n{rows}\n{rows}\n")


@pytest.mark.parametrize(
    ("data", "doubt"),
    [
        ("North,100\nSouth,200\nNorth,300\n", True),
        ("region,amount\nNorth,100\nregion,amount\nSouth,200\n", True),  # two files in one
        ("region,2024,2025\nNorth,100,300\nSouth,200,400\n", False),
        ("region,202601,202602\nNorth,100,300\nSouth,200,400\n", False),
        ("region,2026-01-01,2026-02-01\nNorth,100,300\nSouth,200,400\n", False),
        ("invoice,Paid\n1,Paid\n2,\n", False),
    ],
)
def test_a_first_row_that_may_be_a_record_is_a_doubt(data: str, doubt: bool) -> None:
    assert bool(table(data).doubts) == doubt


def test_a_sheet_without_a_header_does_not_stop_the_others() -> None:
    out = openpyxl.load_workbook(io.BytesIO(book(["region", "amount"], ["North", 100])))
    out.create_sheet("log").append(["asha@example.in", 5])
    out["log"].append(["ravi@example.in", 6])
    content = io.BytesIO()
    out.save(content)
    with read_data("sales.xlsx", content.getvalue()) as file:
        assert [t.name for t in file.tables] == ["sales"]
        assert any("log" in x for x in file.not_read)


def test_a_copy_that_can_not_be_loaded_is_refused_in_words(tmp_path: Path) -> None:
    copy = tmp_path / "table0.csv"
    copy.write_text('"North","many",1\n')
    columns = [Column(name="region", kind="text"), Column(name="amount", kind="number")]
    broken = Table(name="sales", file="sales.csv", rows=1, columns=columns, path=str(copy))
    with (
        contextlib.closing(Store()) as store,
        pytest.raises(NumberCheckError, match="could not be loaded"),
    ):
        store.load(broken)


# The setup file ----------------------------------------------------------------------------------


def test_a_letter_is_a_scale_only_behind_an_amount() -> None:
    data = "region,Revenue (m),Male (M)\nNorth,1.2,400\nSouth,0.8,300\n"
    assert verdict("Revenue was $2 million.", data, part("sum", "Revenue (m)")) == "correct"
    assert verdict("There were 700 men.", data, part("sum", "Male (M)")) == "correct"


def test_a_setup_that_names_a_column_the_data_does_not_have_is_refused() -> None:
    setup = "amounts: {currency: INR, columns: {Net slaes: {scale: lakhs}}}"
    with pytest.raises(NumberCheckError, match="Net slaes"):
        ready("Net sales were ₹164.", "region,Net sales\nNorth,164\n", setup)


@pytest.mark.parametrize(
    "text",
    ["0b_", "!!int abc", "9" * 5000, "0123", "12:30", "1_000", "0x1F", "08", "1:" + "9" * 5000],
)
def test_a_number_that_yaml_would_change_stays_as_it_is_written(text: str) -> None:
    setup = f"definitions: [{{name: a, function: sum, column: b, filters: [{{column: c, op: '=', values: [{text}]}}]}}]"
    written = text.removeprefix("!!int ")
    assert read_setup(setup.encode()).definitions[0].filters[0].values == [written]


@pytest.mark.parametrize("text", ["company: !!bool maybe", "fiscal_year_starts: " + "9" * 5000])
def test_a_value_that_does_not_fit_is_refused_and_no_crash(text: str) -> None:
    with pytest.raises(SetupError):
        read_setup(text.encode())


def test_a_month_can_be_a_number_with_a_zero() -> None:
    assert read_setup(b"fiscal_year_starts: 04").fiscal_year_starts == 4


def test_a_setup_with_very_many_names_is_read_quickly() -> None:
    text = "amounts:\n  columns:\n" + "".join(f"    k{i}: {{}}\n" for i in range(12_000))
    began = time.process_time()
    read_setup(text.encode())
    assert time.process_time() - began < 10
