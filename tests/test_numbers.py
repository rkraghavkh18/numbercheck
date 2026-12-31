"""Phase 1: every way a number can be written is read exactly, or listed with a reason."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from numbercheck.finder import find_numbers, pieces
from numbercheck.numerals import CRORE, LAKH, NumberStyle

from .helpers import find, only, report

D = Decimal


@pytest.mark.parametrize("text", ["₹4,56,52,500", "45,652,500"])
def test_indian_and_western_grouping_are_the_same_value(text: str) -> None:
    assert only(text).number == 45652500


@pytest.mark.parametrize(
    ("text", "value", "scale", "currency"),
    [
        ("Rs. 3.2 cr", "3.2", "10000000", "Rs"),
        ("₹4.8-crore", "4.8", "10000000", "INR"),
        ("$4.8M", "4.8", "1000000", "$"),
        ("€1.2bn", "1.2", "1000000000", "EUR"),
        ("USD 5m", "5", "1000000", "USD"),
        ("5k", "5", "1000", ""),
        ("₹12L", "12", "100000", "INR"),
        ("₹1.2 lakh crore", "1.2", "1000000000000", "INR"),
        ("45,000 rupees", "45000", "1", "Rs"),
        ("Rs 45,000/-", "45000", "1", "Rs"),
        ("₹4 crore 56 lakh", "456", "100000", "INR"),
        ("five lakh", "5", "100000", ""),
        ("two lakh forty thousand", "240000", "1", ""),
        ("2½ crore", "2.5", "10000000", ""),
        ("£1'234'567", "1234567", "1", "GBP"),
        ("**₹4.57** crore", "4.57", "10000000", "INR"),
        ("₹4\u200b.57 crore", "4.57", "10000000", "INR"),
        ("４５ units", "45", "1", ""),
    ],
)
def test_scales_and_currencies(text: str, value: str, scale: str, currency: str) -> None:
    f = only(text)
    assert (f.value, f.scale, f.currency) == (D(value), D(scale), currency)


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("(1,234.50)", "-1234.50"),
        ("The result was (1,234.50) for the year.", "-1234.50"),
        ("−₹12 lakh", "-12"),
        ("₹-12 lakh", "-12"),
        ("-5.8%", "-5.8"),
        ("(5.8%)", "-5.8"),
        ("(5.8)%", "-5.8"),
        ("Sales reached a record (₹4.57 crore) in May.", "4.57"),
        ("Customers (1,250) grew.", "1250"),
        ("growth – 5.8% – was", "5.8"),
        ("the top-10 list", "10"),
        ("+5.8%", "5.8"),
    ],
)
def test_signs_belong_to_the_number_or_not(text: str, value: str) -> None:
    assert only(text).value == D(value)


@pytest.mark.parametrize(
    ("text", "low", "high", "unit", "scale"),
    [
        ("10-12%", 10, 12, "percent", 1),
        ("10–12%", 10, 12, "percent", 1),
        ("10 to 12%", 10, 12, "percent", 1),
        ("between ₹4 and ₹5 crore", 4, 5, "", 10_000_000),
        ("₹4-5 crore", 4, 5, "", 10_000_000),
        ("5 to 10 stores", 5, 10, "", 1),
    ],
)
def test_ranges_share_their_unit(text: str, low: int, high: int, unit: str, scale: int) -> None:
    a, b = find(text).figures
    assert (a.value, b.value) == (low, high)
    assert (a.range_end, b.range_end) == ("low", "high")
    assert (a.range_with, b.range_with) == ("n2", "n1")
    assert {a.unit, b.unit} == {unit}
    assert {a.scale, b.scale} == {D(scale)}


@pytest.mark.parametrize(
    "text",
    [
        "North fell 5.8% to ₹1.40 crore",
        "Sales rose from 834 to 985 units",
        "Sales rose ₹2 crore to ₹5 crore",
        "Margin moved from 26.9% to 28.4%",
    ],
)
def test_a_change_is_not_a_range(text: str) -> None:
    assert [f.range_end for f in find(text).figures] == ["", ""]


def test_from_and_to_share_a_unit_without_being_a_range() -> None:
    a, b = find("Sales rose from ₹3.88 to ₹4.57 crore").figures
    assert a.scale == b.scale == CRORE
    assert a.range_end == ""
    a, b = find("Users rose from 900 to 1.2 million").figures
    assert a.scale == 1


@pytest.mark.parametrize(
    ("text", "units"),
    [
        # a comma alone doesn't make a list
        ("North ended June at £52,041, 1,078.7% better than May.", ["", "percent"]),
        ("North ended June at £45, 12% better than May.", ["", "percent"]),
        ("We sold 45, 12% more than in May.", ["", "percent"]),
        ("We paid $20 and 5% interest.", ["", "percent"]),
        # a list shares its unit
        ("The shares were 18, 19 and 20%.", ["percent", "percent", "percent"]),
        ("The shares were 19 and 20%.", ["percent", "percent"]),
        ("They grew by 5 and 6%.", ["percent", "percent"]),
    ],
)
def test_a_unit_is_shared_in_a_list_only(text: str, units: list[str]) -> None:
    assert [f.unit for f in find(text).figures] == units


@pytest.mark.parametrize(
    ("text", "unit"),
    [
        ("25 bps", "bps"), ("25 basis points", "bps"), ("1.5 pp", "points"),
        ("1.5 percentage points", "points"), ("1.5 % points", "points"), ("5 per cent", "percent"),
        ("five percent", "percent"), ("2.5x", "multiple"), ("2.5 times", "multiple"),
    ],
)  # fmt: skip
def test_units(text: str, unit: str) -> None:
    assert only(text).unit == unit


@pytest.mark.parametrize(
    ("text", "value", "kind", "claim"),
    [
        ("9/10", "0.9", "fraction", ""),
        ("½", "0.5", "claim", "share"),
        ("two", "2", "words", ""),
        ("twenty-five", "25", "words", ""),
        ("one hundred and ten", "110", "words", ""),
        ("sales doubled", "2", "claim", "change"),
        ("sales tripled", "3", "claim", "change"),
        ("returns halved", "0.5", "claim", "change"),
        ("half of sales", "0.5", "claim", "share"),
        ("two-thirds of sales", "0.6666666666666666666666666667", "claim", "share"),
        ("twice the plan", "2", "claim", "times"),
        ("a dozen stores", "12", "words", ""),
    ],
)
def test_words_and_fractions(text: str, value: str, kind: str, claim: str) -> None:
    f = only(text)
    assert (f.value, f.kind, f.claim) == (D(value), kind, claim)


def test_a_third_is_one_checkable_claim() -> None:
    f = only("a third of customers")
    assert (f.kind, f.claim) == ("claim", "share")
    assert f.value is not None and abs(f.value * 3 - 1) < D("1e-20")


@pytest.mark.parametrize(
    "text",
    [
        "in 2025", "Q2", "FY27", "Q2 FY27", "H1 FY2026-27", "30 September 2026", "2026-07-03",
        "03/07/2026", "July 2026", "12–15 July", "section 4.2", "Table 3", "1st", "INV-003",
        "COVID-19", "24/7", "SKU123", "2024-25", "Q2'26", "https://example.com/2025/7", "10:30 am",
        "page 12 of 40", "version 2.1.3", "[^1]", "crore¹", "double-digit growth",
        "a10@example.com", "sales_2026.csv", "+91 98765 43210", "the 10-K filing", "No one left",
        "hundreds of customers",
    ],
)  # fmt: skip
def test_not_figures_are_listed_with_a_reason(text: str) -> None:
    found = find(text)
    assert found.figures == []
    assert found.not_figures and all(x.reason for x in found.not_figures)


def test_list_and_heading_numbers_are_numbering() -> None:
    assert find("1. Net sales").not_figures[0].reason == "numbering"
    assert find("2) Net sales").not_figures[0].reason == "numbering"


def test_a_number_with_a_comma_is_not_a_year() -> None:
    assert only("2,025 units").value == 2025
    doubtful = only("2025 units were sold")
    assert doubtful.doubts


def test_european_style_is_asked_for_not_guessed() -> None:
    f = only("1.234.567,89")
    assert f.value is None and "European" in f.problem
    assert find("1.234.567,89").notices
    assert only("1.234.567,89", "european").value == D("1234567.89")
    assert only("4,57 %", "european").value == D("4.57")


@pytest.mark.parametrize(
    ("text", "hedge"),
    [
        ("about ₹42 lakh", "about"), ("roughly 5%", "about"), ("~45%", "about"),
        ("nearly ₹5 crore", "under"), ("almost doubled", "under"), ("less than 5%", "under"),
        ("up to ₹5 crore", "at_most"), ("over ₹5 crore", "over"), ("more than doubled", "over"),
        ("at least 5%", "at_least"), ("500+ customers", "at_least"),
        ("sales went up to ₹5 crore", ""), ("up 17.7%", ""), ("₹5 crore", ""),
        ("less than a third", "under"), ("fewer than 480 orders", "under"),
        ("more orders than the 480 of Q4", ""), ("more than the 480 of Q4", ""),
        ("far above the ₹5 crore of Q4", ""),
    ],
)  # fmt: skip
def test_words_that_soften_a_number(text: str, hedge: str) -> None:
    assert only(text).hedge == hedge


def test_a_month_at_the_end_of_a_sentence_does_not_take_the_next_number() -> None:
    assert [f.text for f in find("It fell in August. 22 bookings were large.").figures] == ["22"]
    assert [f.text for f in find("It fell in May. 12 did not.").figures] == ["12"]
    for text in ("We met on Aug. 22.", "We met on August 22.", "Since Sept. 2025 it is open."):
        assert find(text).figures == []


@pytest.mark.parametrize(
    "text",
    ["We sold 546 units, 16.2% more than the 470 of Q1.", "We sold 546, 16.2% more than 470.",
     "Costs were ₹2 crore above ₹5 crore.", "It took 12 days less than 30 days.",
     "The rate is 2 percentage points higher than 5%.", "That is 1.5 times more than 480."],
)  # fmt: skip
def test_a_comparison_does_not_soften_what_it_compares_with(text: str) -> None:
    assert [f.hedge for f in find(text).figures][1:] in ([""], ["", ""])


def test_unknown_digits_are_named_not_dropped() -> None:
    assert [x.text for x in find("Phase Ⅳ and ①").unread] == ["Ⅳ", "①"]


# Round trips --------------------------------------------------------------------------------


def indian(n: int) -> str:
    s = str(n)
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    parts: list[str] = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    return ",".join([head, *parts, tail])


def european(n: int) -> str:
    return f"{n:,}".replace(",", ".")


GROUPINGS: dict[str, Callable[[int], str]] = {
    "plain": str,
    "western": lambda n: f"{n:,}",
    "indian": indian,
    "european": european,
}
SCALES = {"": 1, " crore": 10**7, "-crore": 10**7, " cr": 10**7, " lakh": 10**5, " million": 10**6,
          "M": 10**6, "k": 10**3, "bn": 10**9}  # fmt: skip
UNITS = {
    "%": "percent",
    " per cent": "percent",
    " percentage points": "points",
    " bps": "bps",
    "x": "multiple",
}


@settings(max_examples=400, deadline=None)
@given(
    whole=st.integers(0, 10**11),
    fraction=st.text("0123456789", max_size=3),
    grouping=st.sampled_from(sorted(GROUPINGS)),
    currency=st.sampled_from(["", "₹", "Rs. ", "$", "€", "USD ", "INR "]),
    scale=st.sampled_from(sorted(SCALES)),
    unit=st.sampled_from(["", *sorted(UNITS)]),
    negative=st.booleans(),
    before=st.sampled_from(["", "Sales were ", "(note) ", "| ", "Total: "]),
    after=st.sampled_from(["", ".", ", up", " in all", ")", " |"]),
)
def test_any_supported_style_is_found_and_read_back(
    whole: int, fraction: str, grouping: str, currency: str, scale: str, unit: str, negative: bool,
    before: str, after: str,
) -> None:  # fmt: skip
    if currency or scale:
        unit = ""
    if not currency and not unit and not scale and 1900 <= whole <= 2099 and not fraction:
        whole += 1000  # a bare 2025 is a year, which has its own test
    digits = GROUPINGS[grouping](whole)
    style: NumberStyle = "european" if grouping == "european" else "western"
    if fraction:
        digits += ("," if style == "european" else ".") + fraction
    text = ("-" if negative else "") + currency + digits + (scale or unit)
    found = find(before + text + after, style)
    assert len(found.figures) == 1
    f = found.figures[0]
    expected = D(f"{whole}.{fraction or 0}") * SCALES[scale] * (-1 if negative else 1)
    assert f.text == text
    assert f.number == expected
    assert f.decimals == len(fraction)
    assert f.unit == UNITS.get(unit, "")


@settings(max_examples=400, deadline=None)
@given(
    st.text(
        st.sampled_from("0123456789.,%₹$()-–/ xkmcrQHF*_'’½²Ⅳabor\n|") | st.characters(),
        max_size=60,
    )
)
def test_cutting_and_joining_gives_the_original(text: str) -> None:
    source = report(text)
    found = find_numbers(source)
    assert "".join(pieces(source, found)) == source.text
    covered = [
        (x.start, x.end) for g in (found.figures, found.not_figures, found.unread) for x in g
    ]
    for i, ch in enumerate(source.text):
        if ch.isdecimal():
            assert any(a <= i < b for a, b in covered), (text, i)


def test_table_cells_take_the_unit_of_their_header() -> None:
    from numbercheck.document import Report, ReportBuilder

    b = ReportBuilder()
    b.block("paragraph", "All figures in ₹ crore unless stated.")
    b.table([["Region", "Sales", "Growth (%)", "Units"], ["North", "1.40", "(5.8)", "300"]])
    b.table([["Net sales (₹ lakh)", "Q1"], ["Invoices", "11"], ["North", "148.50"]])
    source = Report(name="t", kind="docx", text=b.text, blocks=b.blocks)
    f = find_numbers(source).figures
    assert (f[0].scale, f[0].currency, f[0].unit_from) == (CRORE, "INR", "table")
    assert (f[1].value, f[1].unit, f[1].unit_from) == (D("-5.8"), "percent", "column")
    assert (f[2].scale, f[2].currency) == (D(1), "")
    assert (f[3].scale, f[3].currency) == (D(1), "")
    assert (f[4].scale, f[4].row_label, f[4].column_header) == (LAKH, "North", "Q1")
