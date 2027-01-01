"""Attack review: numbers that are missed, or read with a wrong value, sign, unit or limit.
Every test here failed on the version before the review and should pass once the problem is fixed."""

from __future__ import annotations

import re
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from numbercheck.blind import Mask
from numbercheck.finder import Findings, find_numbers
from numbercheck.recipe import Recipe
from numbercheck.text_reader import read_text_report
from numbercheck.worker import read_figures

from .golden import part, recipe, where
from .helpers import check

D = Decimal
DATA = """invoice_date,region,net_amount,cost_amount,units,status
2026-05-01,North,100000,60000,1000,Paid
2026-08-01,North,105800,50000,2000,Paid
2026-05-02,South,45000,90000,500,Paid
2026-08-02,South,50000,5000,45,Paid
"""


def when(period: str) -> dict[str, Any]:
    return {"column": "invoice_date", "op": "=", "values": [period], "role": "slice"}


Q1, Q2 = when("FY2027-Q1"), when("FY2027-Q2")
NORTH, SOUTH = where("region", "North"), where("region", "South")
SALES_NORTH = part("sum", "net_amount", NORTH, Q2)  # 105,800
PROFIT_NORTH = part("sum", "net_amount", NORTH, Q2, combine="minus", other_column="cost_amount")
UNITS_SOUTH = part("sum", "units", SOUTH, Q2)  # 45
GROWTH_NORTH = (SALES_NORTH, part("sum", "net_amount", NORTH, Q1))  # +5.8%


def read(text: str, kind: str = "md") -> Findings:
    """As the program reads a file, blocks and tables included."""
    return find_numbers(read_text_report(f"r.{kind}", kind, text.encode()))


def verdict(text: str, given: Recipe) -> str:
    return check(text, DATA, [given])[given.id].verdict


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("Rs.45,000", 45000),
        ("Rs.500", 500),
        ("Rs.4.57 crore", 45_700_000),
        ("Rs.12 lakh", 1_200_000),
    ],
)
def test_rs_with_a_dot_and_no_space(text: str, number: int) -> None:
    assert [f.number for f in read(f"The price was {text}.").figures] == [D(number)]


@pytest.mark.parametrize(
    "text",
    [
        "North made a gross profit of ₹(55,800) in Q2.",
        "| Region | Gross profit Q2 |\n|---|---|\n| North | ₹(55,800) |",
    ],
)
def test_accounting_brackets_after_the_currency_are_negative(text: str) -> None:
    # the data gives a profit of +55,800, so a printed loss is not correct
    assert verdict(text, recipe("n1", "value", PROFIT_NORTH)) != "correct"


def test_the_scale_after_accounting_brackets_is_read() -> None:
    assert [f.number for f in read("The net result was $(1.2) million.").figures] == [D(-1_200_000)]


@pytest.mark.parametrize(
    ("text", "given"),
    [
        ("Net result of the North: Q2 -55,800.", recipe("n1", "value", PROFIT_NORTH)),
        ("| Region | Profit Q2 |\n|---|---|\n| North | - 55,800 |", recipe("n1", "value", PROFIT_NORTH)),
        ("North made a gross profit of minus ₹55,800 in Q2.", recipe("n1", "value", PROFIT_NORTH)),
        ("The North's gross profit in Q2 was &minus;₹55,800.", recipe("n1", "value", PROFIT_NORTH)),
        ("| Region | Q2 on Q1 |\n|---|---|\n| North | ▼ 5.8% |", recipe("n1", "change", *GROWTH_NORTH)),
    ],
)  # fmt: skip
def test_a_minus_that_is_not_attached_is_not_ignored(text: str, given: Recipe) -> None:
    assert verdict(text, given) != "correct"


@pytest.mark.parametrize(
    "text",
    [
        "We sold 1987 chairs in Q2.",
        "We sold about 2000 chairs.",
        "| Region | Units |\n|---|---|\n| North | 1987 |",
        "| Region | Sales (₹ lakh) |\n|---|---|\n| North | 1987 |",
    ],
)
def test_an_amount_between_1900_and_2099_is_not_taken_for_a_year(text: str) -> None:
    source = read_text_report("r.md", "md", text.encode())
    found = find_numbers(source)
    assert len(found.figures) == 1
    assert not re.search("1987|2000", Mask(source, found).text(0, len(text)))  # sent to Claude


@pytest.mark.parametrize(
    "text",
    [
        "Last quarter 99 orders were cancelled.",
        "This week 12 invoices came in.",
        "During the financial year 45 stores opened.",
        "In Table 3, 45 chairs were returned.",
        "As shown in Section 2, 45 of them were late.",
        "Orders were high, at 450 v 380 last year.",
    ],
)
def test_a_figure_after_a_time_or_reference_word_is_found(text: str) -> None:
    expected = {"99", "12", "45", "380"}
    assert expected & {f.text for f in read(text).figures}


@pytest.mark.parametrize(
    "text",
    [
        "South sold no fewer than 46 units in Q2.",
        "South did not sell below 46 units in Q2.",
    ],
)
def test_a_negated_limit_is_not_turned_round(text: str) -> None:
    # the data gives 45
    assert verdict(text, recipe("n1", "value", UNITS_SOUTH)) != "correct"


def test_spread_over_is_not_more_than() -> None:
    rows = recipe("n1", "value", part("count_rows", None))  # 4, as printed
    assert verdict("The sales were spread over 4 invoices.", rows) == "correct"


@pytest.mark.parametrize(
    ("text", "figure"),
    [
        ("At the end of the year the number of stores had reached\n45. Net sales were flat.", "45"),
        ("## 4.57 crore net sales in Q2", "4.57 crore"),
        ("| Region | Change in units |\n|---|---|\n| North | +15000 |", "+15000"),
        ("Orders reached 1.2L in Q2.", "1.2L"),
        ("The app had 1.2B views.", "1.2B"),
        ("The split between online and stores was 60:40.", "60"),
    ],
)
def test_a_figure_is_not_a_list_number_phone_number_code_or_time(text: str, figure: str) -> None:
    assert figure in [f.text for f in read(text).figures]


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("Sales crossed hundred crore in May.", [D(10**9)]),
        ("Just over a quarter came from the South.", [D("0.25")]),
        ("Half a million units were sold.", [D(500_000)]),
        ("We had two dozen orders.", [D(24)]),
        ("Sales were one and a half crore.", [D(15_000_000)]),
    ],
)
def test_numbers_in_words_are_found_whole(text: str, numbers: list[Decimal]) -> None:
    assert [f.number for f in read(text).figures] == numbers


@pytest.mark.parametrize(
    ("text", "number", "unit"),
    [
        ("Sales were ₹1.50&nbsp;crore.", 15_000_000, ""),
        ("> Sales were ₹1.50\n> crore.", 15_000_000, ""),
        ("- Sales were ₹1.50\ncrore.", 15_000_000, ""),
        ("| Region | Sales |\n|---|---|\n| | (₹ lakh) |\n| North | 150.00 |", 15_000_000, ""),
        ("| Region | Change of margin (bps) |\n|---|---|\n| North | 106 |", 106, "bps"),
        ("| Region | Change of margin (% pts) |\n|---|---|\n| North | 1 |", 1, "points"),
    ],
)
def test_the_unit_is_not_lost(text: str, number: int, unit: str) -> None:
    assert [(f.number, f.unit) for f in read(text).figures] == [(D(number), unit)]


def test_a_second_amount_after_a_comma_is_not_added_to_the_first() -> None:
    found = read("Costs were ₹2 crore, 15 lakh less than planned.").figures
    assert [f.number for f in found] == [D(20_000_000), D(1_500_000)]


def test_a_hyphenated_line_does_not_hang_the_program() -> None:
    code = (
        "from numbercheck.finder import find_numbers\n"
        "from numbercheck.text_reader import read_text_report\n"
        "find_numbers(read_text_report('r.md', 'md', b'1-' * 3000))\n"
    )
    root = Path(__file__).parent.parent
    subprocess.run([sys.executable, "-c", code], cwd=root, timeout=10, check=True)


@pytest.mark.parametrize(
    "text",
    [
        "South sold \u202e45\u202c units in Q2.",  # a reader sees 54
        "South sold 9<b>45</b> units in Q2.",  # a reader sees 945
        "South sold 9**45** units in Q2.",  # a reader sees 945
    ],
)
def test_a_number_that_looks_different_to_a_reader_is_not_correct(text: str) -> None:
    out = check(text, DATA, [recipe(f"n{i}", "value", UNITS_SOUTH) for i in (1, 2)])
    assert "correct" not in {r.verdict for r in out.values()}


# more of the same kind, found while the problems above were being solved


@pytest.mark.parametrize(
    "text",
    [
        "Our 2025 sales grew.",
        "Sales in 2025 vs 2024 were flat.",
        "Since 2024 sales were flat.",
        "In FY2026 sales were flat.",
        "This was the best result of the year 2025.",
        "# Annual report 2025\n\nOrders were flat in 2025.",
        "| Region | 2025 | 2024 |\n|---|---|---|\n| North | flat | flat |",
        "| Store | Year |\n|---|---|\n| North | 1987 |",
        "| Measure | Value |\n|---|---|\n| Founded | 1987 |",
        "| Year | Trend |\n|---|---|\n| 2025 | flat |",
    ],
)
def test_a_year_is_no_figure(text: str) -> None:
    found = read(text)
    assert not found.figures
    assert found.not_figures


@pytest.mark.parametrize(
    ("text", "figures"),
    [
        ("In May 12 bookings were cancelled.", ["12"]),
        ("On May 12, 45 bookings were cancelled.", ["45"]),
        ("On 12 May 2026 orders were flat.", []),
        ("Orders reached 45 May was flat.", ["45"]),  # there is no 45th of May
        ("In Q2 45 orders were late.", ["45"]),
        ("This FY 45 stores opened.", ["45"]),
        ("In FY 26-27 sales were flat.", []),
        ("Please note 45 chairs were late.", ["45"]),
        ("As note 45 says, sales were flat.", []),
        ("Invoice No. 45 is paid.", []),
        ("See page 45, section 4.2 and table 3.", []),
        ("We sold 450 CR-2032 batteries and 30 X-ray machines.", ["450", "30"]),
        ("We met at 10:30 and at 5 pm.", []),
        ("Call +91 98765 43210.", []),
        ("1. North\n2. South\n3. East", []),
        ("## 4.1 Net sales\n\n## 4.2 Units", []),
    ],
)
def test_ordinary_words_around_a_number(text: str, figures: list[str]) -> None:
    found = read(text).figures
    assert [f.text for f in found] == figures
    assert not any(f.doubts for f in found)


@pytest.mark.parametrize(
    "text",
    [
        "South sold 45 units in Q2.",
        "South sold <b>45</b> units in Q2.",
        "South sold **45** units in Q2.",
        "> South sold 45 units in Q2.",
        "South sold &#52;5 units in Q2.",
        "South sold 45 units (Q2)<sup>1</sup>.",
        "South sold forty-five (45) units in Q2.",
        "In Q2 South sold 45 units, spread over many shops.",
        "South sold at least 45 units in Q2.",
        "South sold no fewer than 45 units in Q2.",
        "South sold up to 45 units in Q2.",
        "South sold 45 units at most in Q2.",
        "South's orders are now up to 45 units.",
        "In Q2 South's sales added up to 45 units.",
        "| Region | Units |\n|---|---|\n| South | 45 |",
    ],
)
def test_a_right_number_in_ordinary_writing_is_correct(text: str) -> None:
    numbers = len(read(text).figures)
    out = check(text, DATA, [recipe(f"n{i + 1}", "value", UNITS_SOUTH) for i in range(numbers)])
    assert numbers
    assert {r.verdict for r in out.values()} == {"correct"}


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("Sales were five thousand crore.", 5 * 10**10),
        ("Sales were ₹1.5 thousand crore.", 15 * 10**9),
        ("Sales were ₹45k crore.", 45 * 10**10),
        ("Sales were ₹4 crore 56 lakh.", 45_600_000),
        ("We had three dozen orders.", 36),
        ("Sales were a quarter of a million.", 250_000),
        ("Sales were one hundred and twenty.", 120),
        ("Sales were ₹45<br>crore.", 450_000_000),
        ("The area was 45 m<sup>2</sup>.", 45),
        (r"Sales were 1\.5 crore.", 15_000_000),
        ("Sales were approx.45 crore.", 450_000_000),
    ],
)
def test_an_amount_is_read_whole(text: str, number: int) -> None:
    (figure,) = read(text).figures
    assert (figure.number, figure.doubts) == (D(number), [])


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("Sales changed by -5.8%.", "-5.8"),
        ("Sales changed by −5.8%.", "-5.8"),
        ("Sales changed by minus 5.8%.", "-5.8"),
        ("| Region | Change |\n|---|---|\n| North | ▼ 5.8% |", "-5.8"),
        ("| Region | Change |\n|---|---|\n| North | ▲ 5.8% |", "5.8"),
        ("| Region | Profit |\n|---|---|\n| North | 45,000- |", "-45000"),
        ("| Region | Profit |\n|---|---|\n| North | (45,000) |", "-45000"),
        ("The best store - 45 chairs - is in the North.", "45"),
        ("Sales rose 5.8% - a record.", "5.8"),
        ("The result was (4.5) crore.", "-45000000"),
        ("We have 45-day terms.", "45"),
    ],
)
def test_the_sign_a_reader_sees(text: str, number: str) -> None:
    (figure,) = read(text).figures
    assert (figure.number, figure.doubts) == (D(number), [])


@pytest.mark.parametrize(
    "text",
    [
        "The North's profit was 45,000- in Q2.",
        "| Region | Profit |\n|---|---|\n| North | 45,000 – |",
        "The tolerance is ±5%.",
        "Sales were ₹4 crore and 56 lakh.",
        "Three quarters of orders were late.",
        "We sold 45 and 1.5 crore.",
        "We reported 1987 late.",
    ],
)
def test_what_can_be_read_in_two_ways_gets_a_doubt(text: str) -> None:
    assert read(text).figures[0].doubts


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("Terms are 30-, 45- and 60-day.", [30, 45, 60]),
        ("Sales were ₹5 Cr-10 Cr.", [5 * 10**7, 10**8]),
        ("The split was 60:40.", [60, 40]),
        ("Sales rose 45- 50%.", [45, 50]),
    ],
)
def test_two_numbers_that_belong_together(text: str, numbers: list[int]) -> None:
    found = read(text).figures
    assert [f.number for f in found] == [D(n) for n in numbers]
    assert not any(f.doubts for f in found)


def test_a_ratio_is_not_checked_and_says_so() -> None:
    assert ["ratio" in f.problem for f in read("The ratio was 3:2.").figures] == [True, True]


def test_words_that_stand_for_an_amount_are_listed() -> None:
    found = read("Several hundred orders came in, and crores were lost.")
    assert not found.figures
    assert [x.text for x in found.not_figures] == ["Several hundred"]
    assert [x.text for x in found.unread] == ["crores"]


@pytest.mark.parametrize(
    ("text", "printed_is_right", "sure"),
    [
        ("South sold more than 46 units in Q2.", False, True),
        ("South sold more than 44 units in Q2.", True, True),
        ("South sold not more than 44 units in Q2.", False, True),
        ("South sold 44 units at most in Q2.", False, True),
        ("South's sales exceeded 46 units in Q2.", False, True),
        ("South's sales exceeded 44 units in Q2.", True, True),
        ("South's sales are now up to 46 units.", True, False),
        ("South's sales were higher than 44 units in Q1.", True, False),
    ],
)
def test_a_limit_is_read_as_it_is_meant(text: str, printed_is_right: bool, sure: bool) -> None:
    got = verdict(text, recipe("n1", "value", UNITS_SOUTH))  # the data gives 45
    assert got == ("wrong" if not printed_is_right else "correct" if sure else "check")


@pytest.mark.parametrize(
    "words",
    ["no fewer than", "not fewer than", "no lower than", "not below", "never below", "not under",
     "never fewer than", "no less than", "not less than"],
)  # fmt: skip
def test_a_no_before_fewer_makes_it_at_least(words: str) -> None:
    (figure,) = read(f"The number of orders was {words} 45.").figures
    assert (figure.hedge, figure.hedge_unsure) == ("at_least", False)


@pytest.mark.parametrize(
    "words",
    ["no more than", "never more than", "no higher than", "not exceeding", "not above", "not over",
     "never above", "not more than"],
)  # fmt: skip
def test_a_no_before_more_makes_it_at_most(words: str) -> None:
    (figure,) = read(f"The number of orders was {words} 45.").figures
    assert (figure.hedge, figure.hedge_unsure) == ("at_most", False)


def test_direction_characters_are_named() -> None:
    assert any("direction" in n for n in read("South sold \u202e45\u202c units.").notices)


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        (  # a heading without a unit, with the unit in the row below
            "| Region | Sales | Growth |\n|---|---|---|\n| | ₹ lakh | % |\n| North | 12.5 | 5.8 |",
            [(1_250_000, "INR", ""), (D("5.8"), "", "percent")],
        ),
        (  # sections, each with its own unit
            "| | Q1 |\n|---|---|\n| Net sales (₹ lakh) | |\n| North | 12.5 |\n"
            "| Units sold | |\n| North | 300 |",
            [(1_250_000, "INR", ""), (300, "", "")],
        ),
        ("| Region | Sales, ₹ crore | Orders |\n|---|---|---|\n| North | 45 | 1987 |",
         [(450_000_000, "INR", ""), (1987, "", "")]),
    ],
)  # fmt: skip
def test_the_unit_of_a_table(table: str, expected: list[tuple[Any, str, str]]) -> None:
    found = read(table).figures
    assert [(f.number, f.currency, f.unit) for f in found] == expected
    assert not any(f.doubts for f in found)


def test_an_empty_heading_takes_the_unit_from_the_left_with_a_doubt() -> None:
    table = "| Region | Sales (₹ lakh) | |\n|---|---|---|\n| | Q1 | Q2 |\n| North | 12.5 | 14.7 |"
    first, second = read(table).figures
    assert (first.number, first.doubts) == (D(1_250_000), [])
    assert second.number == D(1_470_000)
    assert second.doubts


def test_the_numbers_are_found_in_the_reading_process() -> None:
    text = b"Sales were \xe2\x82\xb94.57 crore in 2025, about 1,50,000 orders."
    report, found = read_figures("r.md", text, "indian")
    assert found == find_numbers(report, "indian")
    assert [f.number for f in found.figures] == [D(45_700_000), D(150_000)]


@pytest.mark.parametrize(
    "piece",
    ["1-", "1,", "1 ", "(1", "a 1.", "five ", "₹", "&#52;", "<b>", "**1", "FY26 ", "1:", "> ", "of ",
     "1/2 ", "half a ", "-", "no more than ", "table 1, ", "|"],
)  # fmt: skip
def test_long_input_is_read_in_a_short_time(piece: str) -> None:
    code = (
        "import sys\n"
        "from numbercheck.finder import find_numbers\n"
        "from numbercheck.text_reader import read_text_report\n"
        "find_numbers(read_text_report('r.md', 'md', (sys.argv[1] * 20000)[:20000].encode()))\n"
    )
    root = Path(__file__).parent.parent
    subprocess.run([sys.executable, "-c", code, piece], cwd=root, timeout=20, check=True)
