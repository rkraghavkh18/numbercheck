"""Where a calculation's values come from: ordinary sentences with an honest calculation stay
Correct, and a calculation that the report doesn't ask for is a doubt. All content is made up."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest

from numbercheck import run
from numbercheck.prices import tokens
from numbercheck.recipe import Recipe
from numbercheck.setup_file import read_setup
from numbercheck.when import Reader

from .golden import down, part, recipe, up
from .helpers import INR, opened

ZONES = ["North Zone", "South Zone", "East Zone", "West Zone"]
STATES = ["Paid", "Paid", "Paid", "Returned", "Paid", "Cancelled", "Paid"]
CHANNELS = ["Web", "App", "Shop", "Phone"]
Row = tuple[dt.date, str, str, str, int, int]
ROWS: list[Row] = [
    (dt.date(2025, 7, 1) + dt.timedelta(days=5 * i), ZONES[i % 4], STATES[i % 7],
     CHANNELS[i // 4 % 4], i % 9 + 1, 1000 + 37 * (i * i % 101))
    for i in range(92)
]  # fmt: skip
DATA = "day,region,status,channel,units,amount\n" + "".join(
    ",".join(map(str, row)) + "\n" for row in ROWS
)
TITLE = "# Business review, Q2 FY27\n\n"


def keep(column: str, op: str, *values: Any, role: str = "slice") -> dict[str, Any]:
    return {"column": column, "op": op, "values": list(values), "role": role}


def when(*periods: str) -> dict[str, Any]:
    return keep("day", "=" if len(periods) == 1 else "in", *periods)


NOW, BEFORE, LAST_YEAR = when("FY2027-Q2"), when("FY2027-Q1"), when("FY2026-Q2")
KEPT = keep("status", "!=", "Cancelled", role="definition")
IN_Q2 = (dt.date(2026, 7, 1), dt.date(2026, 9, 30))
IN_Q1 = (dt.date(2026, 4, 1), dt.date(2026, 6, 30))
LAST_Q2 = (dt.date(2025, 7, 1), dt.date(2025, 9, 30))


def total(dates: tuple[dt.date, dt.date], such: Callable[[Row], bool] = lambda r: True) -> int:
    return sum(r[5] for r in ROWS if dates[0] <= r[0] <= dates[1] and such(r))


def count(dates: tuple[dt.date, dt.date], such: Callable[[Row], bool] = lambda r: True) -> int:
    return sum(dates[0] <= r[0] <= dates[1] and such(r) for r in ROWS)


def results(
    text: str, *given: Recipe, data: str | dict[str, str] = DATA, setup: str = INR
) -> list[tuple[str, list[str]]]:
    prepared = run.Prepared(opened(text, data, setup))
    answers = run.Answers(
        source="Claude API", blindness="blind", recipes=list(given),
        fingerprint=prepared.request.fingerprint(),
    )  # fmt: skip
    assert len(prepared.check.figures) == len(given), list(prepared.check.figures.values())
    return [(f.verdict, f.reasons) for f in run.finish(prepared, answers).figures]


def sales(*filters: dict[str, Any], **more: Any) -> dict[str, Any]:
    return part("sum", "amount", *filters, term="sales", **more)


def rows(*filters: dict[str, Any], **more: Any) -> dict[str, Any]:
    return part("count_rows", None, *filters, term="orders", **more)


def percent(now: int, then: int) -> str:
    return f"{abs(Decimal(now - then) / then * 100):.1f}%"


def value(*filters: dict[str, Any], id: str = "n1") -> Recipe:
    return recipe(id, "value", sales(*filters))


def is_zone(name: str) -> Callable[[Row], bool]:
    return lambda r: r[1] == name


RETURNED = keep("status", "=", "Returned")
NORTH, SOUTH = keep("region", "=", "North Zone"), keep("region", "=", "South Zone")
UPWARDS = {"n1": up("up"), "n2": down("down")}
Q2_SALES, Q1_SALES, LAST_SALES = total(IN_Q2), total(IN_Q1), total(LAST_Q2)
AUGUST = (dt.date(2026, 8, 1), dt.date(2026, 8, 31))
HALF = (IN_Q1[0], IN_Q2[1])
YEAR = (dt.date(2025, 10, 1), IN_Q2[1])
WEEK = (dt.date(2026, 7, 6), dt.date(2026, 7, 12))
LAST_WEEK = (dt.date(2026, 8, 25), dt.date(2026, 8, 31))
moved = up if Q2_SALES > Q1_SALES else down
WORD = "rose" if Q2_SALES > Q1_SALES else "fell"
WORD_YEAR = "rose" if Q2_SALES > LAST_SALES else "fell"

ORDINARY: dict[str, tuple[str, list[Recipe]]] = {
    "the period only in the title": (f"Sales came to ₹{Q2_SALES:,}.", [value(NOW)]),
    "beside the figure": (f"Sales came to ₹{Q2_SALES:,} in Q2 FY27.", [value(NOW)]),
    "in words": (f"In the second quarter, sales were ₹{Q2_SALES:,}.", [value(NOW)]),
    "in dates": (
        f"Between 1 July and 30 September 2026 we sold goods for ₹{Q2_SALES:,}.", [value(NOW)],
    ),
    "the months of the quarter": (
        f"Sales from July to September came to ₹{Q2_SALES:,}.",
        [value(when("2026-07", "2026-08", "2026-09"))],
    ),
    "the quarter ended": (
        f"Sales for the quarter ended 30 September 2026 were ₹{Q2_SALES:,}.", [value(NOW)],
    ),
    "three months to": (
        f"Sales for the 3 months to 30 September 2026 were ₹{Q2_SALES:,}.",
        [recipe("n1", None, status="not_a_figure"), value(NOW, id="n2")],
    ),
    "from Q1": (
        f"Sales {WORD} to ₹{Q2_SALES:,} from ₹{Q1_SALES:,} in Q1.",
        [value(NOW), value(BEFORE, id="n2")],
    ),
    "up on Q1": (
        f"Sales {WORD} {percent(Q2_SALES, Q1_SALES)} on Q1, to ₹{Q2_SALES:,}.",
        [recipe("n1", "change", sales(NOW), sales(BEFORE), **moved(WORD)), value(NOW, id="n2")],
    ),
    "on last year": (
        f"Sales {WORD_YEAR} {percent(Q2_SALES, LAST_SALES)} on last year.",
        [recipe("n1", "change", sales(NOW), sales(LAST_YEAR),
                **(up if Q2_SALES > LAST_SALES else down)(WORD_YEAR))],
    ),
    "a year earlier": (
        f"A year earlier, sales had been ₹{LAST_SALES:,}.", [value(LAST_YEAR)],
    ),
    "a week": (
        f"In the week of 6 July we sold goods for ₹{total(WEEK):,}.",
        [value(keep("day", ">=", "2026-07-06"), keep("day", "<=", "2026-07-12"))],
    ),
    "the last week of a month": (
        f"The last week of August brought ₹{total(LAST_WEEK):,}.",
        [value(keep("day", ">=", "2026-08-25"), keep("day", "<=", "2026-08-31"))],
    ),
    "a year at the beginning": (f"In 2026, sales in Q2 were {Q2_SALES:,}.", [value(NOW)]),
    "a half year": (
        f"For the half year, sales were ₹{total(HALF):,}.", [value(when("FY2027-Q1", "FY2027-Q2"))],
    ),
    "since": (f"Since April we have sold goods for ₹{total(HALF):,}.", [value(keep("day", ">=", "2026-04-01"))]),
    "the quarter before": (
        f"That compares with ₹{Q1_SALES:,} in the quarter before.", [value(BEFORE)],
    ),
    "a weak Q1": (f"After a weak Q1, sales came to ₹{Q2_SALES:,}.", [value(NOW)]),
    "Q1 in a clause of its own": (
        f"Sales came to ₹{Q2_SALES:,}, while Q1 had suffered from the floods.", [value(NOW)],
    ),
    "one month": (f"August alone brought in ₹{total(AUGUST):,}.", [value(when("2026-08"))]),
    "the half-year": (
        f"Sales in the first half were ₹{total(HALF):,}.", [value(when("FY2027-H1"))],
    ),
    "the year so far": (
        f"That takes sales to ₹{total(HALF):,} for the year to date.",
        [value(when("2026-04", "2026-05", "2026-06", "2026-07", "2026-08", "2026-09"))],
    ),
    "since April": (
        f"Since April we have sold goods for ₹{total(HALF):,}.", [value(keep("day", ">=", "2026-04"))],
    ),
    "everything": (
        f"In total we have taken {len(ROWS)} orders so far.", [recipe("n1", "value", rows())],
    ),
    "the North": (
        f"The North brought in ₹{total(IN_Q2, is_zone('North Zone')):,}.", [value(NORTH, NOW)],
    ),
    "northern": (
        f"Our northern shops brought in ₹{total(IN_Q2, is_zone('North Zone')):,}.",
        [value(NORTH, NOW)],
    ),
    "returned goods": (
        f"Customers sent back goods worth ₹{total(IN_Q2, lambda r: r[2] == 'Returned'):,}.",
        [value(RETURNED, NOW)],
    ),
    "a definition elsewhere": (
        f"Sales were ₹{total(IN_Q2, lambda r: r[2] == 'Paid'):,}.\n\n"
        "Cancelled orders are left out of every figure. So are returns.",
        [value(NOW, keep("status", "!=", "Cancelled", "Returned", role="definition"))],
    ),
    "the rest of a list": (
        f"Without cancelled orders, sales were ₹{total(IN_Q2, lambda r: r[2] != 'Cancelled'):,}.",
        [value(NOW, keep("status", "in", "Paid", "Returned", role="definition"))],
    ),
    "a group that the report explains": (
        f"Online sales were ₹{total(IN_Q2, lambda r: r[3] in ('Web', 'App')):,}.\n\n"
        "Orders by web and by app count as online.",
        [value(NOW, keep("channel", "in", "Web", "App"))],
    ),
    "two regions": (
        f"North and South together made up {Decimal(total(IN_Q2, lambda r: r[1] in ZONES[:2])) / Q2_SALES * 100:.1f}% of sales.",
        [recipe("n1", "ratio", sales(keep("region", "in", *ZONES[:2]), NOW), sales(NOW))],
    ),
    "a month of the quarter": (
        f"August made up {Decimal(total(AUGUST)) / Q2_SALES * 100:.1f}% of the quarter's sales.",
        [recipe("n1", "ratio", sales(when("2026-08")), sales(NOW))],
    ),
    "a limit": (
        f"{count(IN_Q2, lambda r: r[5] > 3000)} orders were above ₹3,000.",
        [recipe("n1", "value", rows(NOW, keep("amount", ">", {"ref": "n2"}))),
         recipe("n2", None, status="condition")],
    ),
    "a limit without its own verb": (
        f"We had {count(IN_Q2, lambda r: r[5] >= 3000)} orders of ₹3,000 or more.",
        [recipe("n1", "value", rows(NOW, keep("amount", ">=", {"ref": "n2"}))),
         recipe("n2", None, status="condition")],
    ),
    "the rest of a limit": (
        f"{count(IN_Q2, lambda r: r[5] > 3000)} orders were worth more than ₹3,000. "
        f"The other {count(IN_Q2, lambda r: r[5] <= 3000)} were smaller.",
        [recipe("n1", "value", rows(NOW, keep("amount", ">", {"ref": "n2"}))),
         recipe("n2", None, status="condition"),
         recipe("n3", "value", rows(NOW, keep("amount", "<=", {"ref": "n2"})))],
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", ORDINARY)
def test_an_ordinary_sentence_stays_correct(name: str) -> None:
    text, given = ORDINARY[name]
    got = results(TITLE + text, *given)
    clean = {"calculate": "correct", "condition": "limit", "not_a_figure": "not_a_figure"}
    assert got == [(clean[r.status], []) for r in given]


# What the report doesn't ask for ------------------------------------------------------------------

DAYS = [r[0] for r in ROWS if IN_Q2[0] <= r[0] <= IN_Q2[1]][1:6:2]
ON_DAYS = sum(r[5] for r in ROWS if r[0] in DAYS)
FIRST_WEEKS = (dt.date(2026, 7, 1), dt.date(2026, 7, 23))

ASKED_FOR_BY_NOBODY: dict[str, tuple[str, Recipe, str]] = {
    "single days": (
        f"Sales came to ₹{ON_DAYS:,}.", value(when(*map(str, DAYS))), "doesn't name",
    ),
    "a stretch of days": (
        f"Sales came to ₹{total(FIRST_WEEKS):,}.",
        value(keep("day", ">=", "2026-07-01"), keep("day", "<=", "2026-07-23")), "doesn't name",
    ),
    "a quarter that is not named": (
        f"Sales came to ₹{total((dt.date(2025, 10, 1), dt.date(2025, 12, 31))):,}.",
        value(when("FY2026-Q3")), "doesn't name",
    ),
    "another quarter than the sentence says": (
        f"Sales were ₹{Q1_SALES:,} in Q2, after a slow Q1.", value(BEFORE), "says “Q2” here",
    ),
    "the year where the sentence says a quarter": (
        f"In 2026, sales in Q2 were ₹{total((dt.date(2026, 1, 1), dt.date(2026, 12, 31))):,}.",
        value(when("CY2026")), "says “2026 and Q2” here",
    ),
    "another week": (
        f"In the week of 6 July we sold goods for ₹{total((dt.date(2026, 7, 13), dt.date(2026, 7, 19))):,}.",
        value(keep("day", ">=", "2026-07-13"), keep("day", "<=", "2026-07-19")), "says “6 July” here",
    ),
    "the same quarter of another year": (
        f"Sales were ₹{LAST_SALES:,} in Q2.", value(LAST_YEAR), "says “Q2” here",
    ),
    "another month than the sentence says": (
        f"In August, sales were ₹{total((dt.date(2026, 7, 1), dt.date(2026, 7, 31))):,}.",
        value(when("2026-07")), "says “August” here",
    ),
    "no period where the sentence has one": (
        f"Sales in Q2 were ₹{total((ROWS[0][0], ROWS[-1][0])):,}.", value(), "uses all dates",
    ),
    "no period where the title has one": (
        f"Sales came to ₹{total((ROWS[0][0], ROWS[-1][0])):,}.", value(), "is about “Q2 FY27”",
    ),
    "a share of another period": (
        f"The North made up {Decimal(total(IN_Q2, is_zone('North Zone'))) / total((dt.date(2025, 10, 1), dt.date(2026, 3, 31))) * 100:.1f}% of sales.",
        recipe("n1", "ratio", sales(NORTH, NOW), sales(when("FY2026-H2"))), "doesn't name",
    ),
    "days to compare with": (
        f"Sales rose {percent(Q2_SALES, ON_DAYS)}.",
        recipe("n1", "change", sales(NOW), sales(when(*map(str, DAYS))), **up("rose")),
        "doesn't name",
    ),
    "another region than the sentence says": (
        f"The South brought in ₹{total(IN_Q2, is_zone('North Zone')):,}.", value(NORTH, NOW),
        "says “South Zone” here",
    ),
    "a selection of regions": (
        f"Sales came to ₹{total(IN_Q2, lambda r: r[1] in ZONES[::2]):,}.",
        value(NOW, keep("region", "in", *ZONES[::2])), "doesn't say",
    ),
    "a selection by leaving out": (
        f"Sales came to ₹{total(IN_Q2, lambda r: r[1] in ZONES[::2]):,}.",
        value(NOW, *(keep("region", "!=", z, role="definition") for z in ZONES[1::2])),
        "leaves out",
    ),
    "one name in each of two columns": (
        f"Sales came to ₹{total(IN_Q2, lambda r: r[1] == ZONES[0] and r[3] == 'Web'):,}.",
        value(NOW, NORTH, keep("channel", "=", "Web")), "doesn't say",
    ),
}  # fmt: skip


@pytest.mark.parametrize("name", ASKED_FOR_BY_NOBODY)
def test_what_the_report_does_not_ask_for_is_a_doubt(name: str) -> None:
    text, given, reason = ASKED_FOR_BY_NOBODY[name]
    ((verdict, reasons),) = results(TITLE + text, given)
    assert verdict == "check"
    assert any(reason in r for r in reasons), reasons


@pytest.mark.parametrize(
    ("other", "row"), [("| Web | Total |", "{0} | {1} |"), ("| Total | Web |", "{1} | {0} |")]
)
def test_a_choice_from_the_names_in_a_table_is_a_doubt(other: str, row: str) -> None:
    """The table names every region, so any choice of them is "in the report"."""
    table = "| Region | Sales |\n|---|---|\n" + "".join(
        f"| {z} | {total(IN_Q2, is_zone(z)):,} |\n" for z in ZONES
    )
    picked = keep("region", "in", *ZONES[::2])
    amount = total(IN_Q2, lambda r: r[1] in ZONES[::2])
    given = [value(NOW, keep("region", "=", z), id=f"n{i + 2}") for i, z in enumerate(ZONES)]
    got = results(f"{TITLE}Sales came to ₹{amount:,}.\n\n{table}", value(NOW, picked), *given)
    assert [v for v, _ in got] == ["check", *["correct"] * 4]


# Tables, and columns that hold periods in other forms -------------------------------------------------


def test_the_cells_of_a_table_have_the_period_of_their_row_and_column() -> None:
    quarters = {"Q1": (IN_Q1, BEFORE), "Q2": (IN_Q2, NOW)}
    text = "| Sales (₹) | Q1 | Q2 | Change |\n|---|---|---|---|\n"
    for z in ZONES:
        one, two = (total(d, is_zone(z)) for d, _ in quarters.values())
        text += f"| {z} | {one:,} | {two:,} | {'+' if two > one else '-'}{percent(two, one)} |\n"
    given, swapped = [], []
    for i, z in enumerate(ZONES):
        only = keep("region", "=", z)
        given += [
            value(only, BEFORE, id=f"n{3 * i + 1}"), value(only, NOW, id=f"n{3 * i + 2}"),
            recipe(f"n{3 * i + 3}", "change", sales(only, NOW), sales(only, BEFORE)),
        ]  # fmt: skip
        swapped += [r.model_copy(update={"id": x.id}) for r, x in zip(
            [given[-2], given[-3], given[-1]], given[-3:], strict=True)]  # fmt: skip
    assert {v for v, _ in results(TITLE + text, *given)} == {"correct"}
    got = results(TITLE + text, *swapped)
    assert all(any("here, but the calculation uses" in r for r in reasons)
               for i, (_, reasons) in enumerate(got) if i % 3 < 2)  # fmt: skip


@pytest.mark.parametrize("title", [TITLE, "# Second quarter by region\n\n"])
@pytest.mark.parametrize(
    ("now", "then", "moved", "all_year"),
    [
        ("Q2 FY27", "Q2 FY26", "Change", "YTD"),
        ("This year", "Last year", "Growth", "Year to date"),
        ("Actual", "PY", "vs PY", "YTD"),
        ("2026", "2025", "Growth", "April to September"),
        ("FY27", "FY26", "Growth", "H1"),
        ("Jul–Sep 2026", "Jul–Sep 2025", "YoY", "Apr–Sep 2026"),
    ],
)
def test_the_headers_of_a_table_can_name_a_period_in_many_ways(
    title: str, now: str, then: str, moved: str, all_year: str
) -> None:
    if "Second" in title and now in ("This year", "Actual"):
        title = title.replace("quarter", "quarter FY27")
    text = (
        f"| Region | {now} | {then} | {moved} | {all_year} | Share |\n|---|---|---|---|---|---|\n"
    )
    given: list[Recipe] = []
    for z in ZONES:
        only = keep("region", "=", z)
        new, old, year = (total(d, is_zone(z)) for d in (IN_Q2, LAST_Q2, HALF))
        text += f"| {z.split()[0]} | {new:,} | {old:,} | {'+' if new > old else '-'}{percent(new, old)} "
        text += f"| {year:,} | {Decimal(new) / Q2_SALES * 100:.1f}% |\n"
        given += [
            value(only, NOW), value(only, LAST_YEAR),
            recipe("n1", "change", sales(only, NOW), sales(only, LAST_YEAR)),
            value(only, keep("day", ">=", "2026-04-01")),
            recipe("n1", "ratio", sales(only, NOW), sales(NOW)),
        ]  # fmt: skip
    given = [g.model_copy(update={"id": f"n{i + 1}"}) for i, g in enumerate(given)]
    got = results(title + text, *given)
    assert [x for x in got if x != ("correct", [])] == []


@pytest.mark.parametrize("title", [TITLE, "# Sales by month\n\n"])
def test_the_total_of_some_months_is_all_of_them(title: str) -> None:
    text = "| Month | Sales |\n|---|---|\n"
    given = []
    for i, month in enumerate(("July", "August", "September")):
        code = when(f"2026-0{7 + i}")
        given.append(value(code, id=f"n{i + 1}"))
        days = (dt.date(2026, 7 + i, 1), dt.date(2026, 7 + i, 30 if i == 2 else 31))
        text += f"| {month} | {total(days):,} |\n"
    two_months = total((dt.date(2026, 7, 1), dt.date(2026, 8, 31)))
    good = results(f"{title}{text}| Total | {Q2_SALES:,} |", *given, value(NOW, id="n4"))
    assert good == [("correct", [])] * 4
    edges = keep("day", ">=", "2026-07-01"), keep("day", "<=", "2026-08-31")
    for short in (when("2026-07", "2026-08"),), edges:
        last = value(*short, id="n4")
        assert results(f"{title}{text}| Total | {two_months:,} |", *given, last)[3][0] == "check"


def test_a_quarter_under_a_year_is_not_the_whole_year() -> None:
    text = "| Sales | FY26 | FY27 |\n|---|---|---|\n| Q2 | {} | {} |\n"
    both = [value(LAST_YEAR), value(NOW, id="n2")]
    assert {v for v, _ in results(text.format(f"{LAST_SALES:,}", f"{Q2_SALES:,}"), *both)} == {"correct"}  # fmt: skip
    whole = total((dt.date(2026, 4, 1), dt.date(2027, 3, 31)))
    got = results(text.format(f"{LAST_SALES:,}", f"{whole:,}"), both[0], value(when("FY2027"), id="n2"))  # fmt: skip
    assert got[1][0] == "check"


MONTHS = {"2026-04": 100, "2026-05": 210, "2026-06": 330, "2026-07": 440, "2026-08": 560, "2026-09": 670}  # fmt: skip
NAMES = {"2026-04": "Apr", "2026-05": "May", "2026-06": "Jun", "2026-07": "Jul", "2026-08": "Aug", "2026-09": "Sep"}  # fmt: skip


@pytest.mark.parametrize(
    ("column", "write"),
    [
        ("period", lambda m: m), ("month", lambda m: f"{NAMES[m]}-26"), ("month", lambda m: NAMES[m]),
        ("month", lambda m: str(int(m[5:]))), ("fiscal_month", lambda m: str(int(m[5:]) - 3)),
    ],
    ids=["2026-08", "Aug-26", "Aug", "8", "fiscal 5"],
)  # fmt: skip
def test_a_month_without_a_day_is_compared_too(column: str, write: Callable[[str], str]) -> None:
    data = f"{column},amount\n" + "".join(f"{write(m)},{a}\n" for m, a in MONTHS.items())

    def verdict(text: str, *months: str) -> str:
        picked = keep(column, "in", *map(write, months))
        return results(TITLE + text, value(picked), data=data)[0][0]

    quarter = ("2026-07", "2026-08", "2026-09")
    assert verdict("Sales were ₹1,670.", *quarter) == "correct"
    assert verdict("Sales were ₹1,670 in the second quarter.", *quarter) == "correct"
    assert verdict("In August, sales were ₹560.", "2026-08") == "correct"
    assert verdict("In August, sales were ₹440.", "2026-07") == "check"
    assert (
        verdict("Sales were ₹640 in Q2.", *quarter[:-3], "2026-04", "2026-05", "2026-06") == "check"
    )
    assert verdict("Sales were ₹1,000 in Q2.", "2026-07", "2026-08") == "check"
    assert verdict("Sales were ₹1,110.", "2026-07", "2026-09") == "check"
    assert verdict("Sales were ₹1,110 in July and September.", "2026-07", "2026-09") == "correct"


def test_the_first_day_of_a_month_can_stand_for_the_month() -> None:
    data = "month,target\n" + "".join(f"{m}-01,{a}\n" for m, a in MONTHS.items())
    august = value(keep("month", "=", "2026-08-01"))
    august.parts[0].column = "target"
    text = "The target for August was ₹560."
    assert results(
        TITLE + text,
        august,
        data=data,
        setup=INR.replace("units}", "units, columns: {target: {scale: units}}}"),
    ) == [("correct", [])]


def test_a_year_in_a_column_of_its_own_is_compared() -> None:
    data = "year,amount\n2024,100\n2025,200\n2026,300\n"

    def verdict(text: str, year: str) -> str:
        return results(text, value(keep("year", "=", year)), data=data)[0][0]

    assert verdict("# Review 2026\n\nSales were ₹300.", "2026") == "correct"
    assert verdict("# Review 2026\n\nLast year, sales were ₹200.", "2025") == "correct"
    assert verdict("# Review 2026\n\nSales were ₹100.", "2024") == "check"
    assert verdict("Sales were ₹100 in 2026, more than in 2024.", "2024") == "check"


@pytest.mark.parametrize(
    ("text", "first", "last"),
    [
        ("Q2 FY27", "2026-07-01", "2026-09-30"),
        ("Q2 FY2026-27", "2026-07-01", "2026-09-30"),
        ("2QFY27", "2026-07-01", "2026-09-30"),
        ("CY2026", "2026-01-01", "2026-12-31"),
        ("FY 2026/27", "2026-04-01", "2027-03-31"),
        ("H2 of FY27", "2026-10-01", "2027-03-31"),
        ("9M FY27", "2026-04-01", "2026-12-31"),
        ("first half of fiscal 2027", "2026-04-01", "2026-09-30"),
        ("September 2026", "2026-09-01", "2026-09-30"),
        ("Sept '26", "2026-09-01", "2026-09-30"),
        ("Sep-26", "2026-09-01", "2026-09-30"),
        ("2026-09", "2026-09-01", "2026-09-30"),
        ("30 September 2026", "2026-09-30", "2026-09-30"),
        ("September 30, 2026", "2026-09-30", "2026-09-30"),
        ("30-Sep-26", "2026-09-30", "2026-09-30"),
        ("1-14 May 2026", "2026-05-01", "2026-05-14"),
        ("14/05/2026", "2026-05-14", "2026-05-14"),
    ],
)
def test_a_period_is_read_however_it_is_written(text: str, first: str, last: str) -> None:
    (named,) = Reader(read_setup(INR.encode())).read(f"Sales in {text} were good.")
    assert named.known and not named.open
    assert {(str(p.first), str(p.last)) for p in named.known} == {(first, last)}


@pytest.mark.parametrize(
    "text", ["Sales may rise.", "Q5 and H3 are no periods.", "Room 2026b", "1.5"]
)
def test_what_is_no_period_is_not_read_as_one(text: str) -> None:
    assert Reader(read_setup(INR.encode())).read(text) == []


# Hidden numbers as limits -----------------------------------------------------------------------------

LARGE, SMALL = count(IN_Q2, lambda r: r[5] > 3000), count(IN_Q2, lambda r: r[5] <= 3000)
LIMIT = recipe("n2", None, status="condition")


def counted(op: str, id: str = "n1", ref: str = "n2") -> Recipe:
    return recipe(id, "value", rows(NOW, keep("amount", op, {"ref": ref})))


@pytest.mark.parametrize(
    ("text", "given", "reason"),
    [
        (f"{LARGE} orders came in, and sales were ₹3,000.", counted(">"), "no word beside it"),
        (f"{SMALL} orders came in, and sales were above ₹3,000.", counted("<="), "says the opposite"),
        (f"{count(IN_Q2)} orders came in, and sales stayed below ₹90,000.", counted("<"), "leaves nothing out"),
        (f"{LARGE} orders came in.\n\nWe have grown.\n\nOur town is large.\n\nNew shops open soon.\n\nSales were above ₹3,000.", counted(">"), "another part of the report"),
    ],
    ids=["no word", "the other way", "nothing out", "far away"],
)  # fmt: skip
def test_a_figure_that_is_no_limit_is_a_doubt_on_both_sides(
    text: str, given: Recipe, reason: str
) -> None:
    got = results(TITLE + text, given, LIMIT)
    assert [v for v, _ in got] == ["check", "check"]
    assert all(any(reason in r for r in reasons) for _, reasons in got), got


@pytest.mark.parametrize(
    "words",
    ["above ₹3,000", "over ₹3,000", "of more than ₹3,000", "worth ₹3,000 or more", "of ₹3,000 and above",
     "exceeding ₹3,000", "larger than ₹3,000", "above the ₹3,000 mark", "of at least ₹3,000",
     "of ₹3,000+", "beyond ₹3,000", "that topped ₹3,000", "of no less than ₹3,000"],
)  # fmt: skip
def test_a_limit_is_known_by_the_words_beside_it(words: str) -> None:
    got = results(f"{TITLE}We had {LARGE} orders {words}.", counted(">"), LIMIT)
    assert got == [("correct", []), ("limit", [])]


def test_a_limit_can_stand_in_a_definition_or_in_a_heading() -> None:
    far = "\n\n".join(["Orders are taken by phone.", "Shops open at noon.", "Prices are fair."])
    text = f"{TITLE}Large orders are those above ₹3,000.\n\n{far}\n\nWe had {LARGE} large orders."
    got = results(text, recipe("n1", None, status="condition"), counted(">", "n2", "n1"))
    assert [v for v, _ in got] == ["limit", "correct"]


@pytest.mark.parametrize("op", ["=", "in", "<=", ">="])
def test_an_amount_is_not_proven_by_itself(op: str) -> None:
    """The largest order was ₹4,663 or less; the figure is any other order's amount."""
    amount = sorted(r[5] for r in ROWS if IN_Q2[0] <= r[0] <= IN_Q2[1])[3]
    function = {"<=": "max", ">=": "min"}.get(op, "sum")
    own = part(function, "amount", NOW, keep("amount", op, {"ref": "n2"}))
    text = f"{TITLE}Sales were ₹{amount:,}. In short: sales of up to ₹{amount:,}."
    got = results(text, recipe("n1", "value", own), LIMIT)
    assert got[0][0] == "check" and "which the report itself prints" in got[0][1][0]


# The same on both sides ---------------------------------------------------------------------------------


def test_a_total_row_is_all_of_itself_and_nothing_else_is() -> None:
    share = "| Region | Share of sales |\n|---|---|\n| {} | 100% |"
    itself = recipe("n1", "ratio", sales(NOW), sales(when("2026-07", "2026-08", "2026-09")))
    assert results(TITLE + share.format("Total"), itself) == [("correct", [])]
    ((verdict, reasons),) = results(TITLE + share.format("West Zone"), itself)
    assert verdict == "check" and "by itself" in reasons[0]


@pytest.mark.parametrize("formula", ["difference", "change", "ratio_change"])
def test_no_change_against_itself_is_a_doubt(formula: str) -> None:
    paid, kept = keep("status", "=", "Paid"), keep("status", "in", "Paid")
    parts = [sales(NOW, paid), sales(NOW, kept)]
    if formula == "ratio_change":
        parts = [parts[0], sales(NOW), parts[1], sales(NOW)]
    unit = {"difference": "₹0", "change": "0%", "ratio_change": "0 percentage points"}[formula]
    ((verdict, reasons),) = results(f"{TITLE}The change was {unit}.", recipe("n1", formula, *parts))
    assert verdict == "check" and any("with itself" in r for r in reasons), reasons


def test_all_of_something_can_honestly_be_100_percent() -> None:
    data = "day,status,amount\n2026-07-01,Paid,10\n2026-07-02,Paid,20\n"
    paid = recipe("n1", "ratio", rows(keep("status", "=", "Paid")), rows())
    assert results("Of all orders, 100% were paid.", paid, data=data) == [("correct", [])]


ONE, TWO, THEN = f"₹{Q1_SALES:,}", f"₹{Q2_SALES:,}", f"₹{LAST_SALES:,}"


@pytest.mark.parametrize(
    ("text", "first", "second"),
    [
        (f"In Q2, sales were {TWO} (Q1: {ONE}).", NOW, BEFORE),
        (f"In Q2, sales were {TWO}, and in Q1 they were {ONE}.", NOW, BEFORE),
        (f"Sales were {TWO} in Q2 and {ONE} in Q1.", NOW, BEFORE),
        (f"Sales went from {ONE} in Q1 to {TWO} in Q2.", BEFORE, NOW),
        (f"Sales went to {TWO} in Q2 from {ONE}.", NOW, BEFORE),
        (f"Q2 sales were {TWO}, against {ONE} in Q1.", NOW, BEFORE),
        (f"In Q1 and Q2 sales were {ONE} and {TWO}.", BEFORE, NOW),
        (f"Q1 and Q2 brought {ONE} and {TWO} respectively.", BEFORE, NOW),
        (f"Sales were {TWO} in Q2; a year earlier they were {THEN}.", NOW, LAST_YEAR),
        (f"Sales in Q2 were {TWO}, while Q2 of last year had {THEN}.", NOW, LAST_YEAR),
        (f"Sales in Q2 FY27 were {TWO} against {THEN} in Q2 FY26.", NOW, LAST_YEAR),
        (f"Last year's Q2 had {THEN} and this year's {TWO}.", LAST_YEAR, NOW),
        (f"With {TWO}, Q2 beat Q1 ({ONE}).", NOW, BEFORE),
        (f"{TWO} in Q2 vs. {ONE} in Q1 vs. a plan nobody wrote down", NOW, BEFORE),
        (f"In July, August and September sales were {TWO}, after {ONE} in Q1.", NOW, BEFORE),
    ],
)
def test_two_periods_in_one_sentence(
    text: str, first: dict[str, Any], second: dict[str, Any]
) -> None:
    """Each figure has its own period, however the sentence is built, and neither is Correct with
    the other one's where the words are clear."""
    got = results(TITLE + text, value(first), value(second, id="n2"))
    assert got == [("correct", []), ("correct", [])]


@pytest.mark.parametrize(
    "text",
    [
        "Sales were {} in Q2, after a slow Q1.",
        "Sales went to {} in Q2 from less in Q1.",
        "In Q2, unlike in Q1, sales were {}.",
        "Q2 sales were {}, better than in Q1.",
        "After Q1, sales were {} in Q2.",
    ],
)
def test_the_period_of_something_else_in_the_sentence_is_a_doubt(text: str) -> None:
    ((verdict, reasons),) = results(TITLE + text.format(ONE), value(BEFORE))
    assert verdict == "check" and "The report says “Q2” here" in reasons[0]


def test_without_the_start_of_the_fiscal_year_a_quarter_is_not_just_any_quarter() -> None:
    known = {"setup": INR.split("\n", 1)[1]}
    other = value(when("CY2026-Q3"))
    ((verdict, reasons),) = results(f"Sales were {TWO} in Q2 2026.", other, **known)
    assert verdict == "check" and "not known in which month the fiscal year starts" in reasons[0]
    calendar = value(when("CY2026-Q2"))
    assert results(f"Sales were {ONE} in Q2 2026.", calendar, **known) == [("correct", [])]


# Agreed meanings, whatever Claude calls them ----------------------------------------------------------

AGREED = (
    INR
    + """definitions:
  - name: net sales
    synonyms: [net revenue]
    function: sum
    column: amount
    filters:
      - {column: status, op: "!=", values: [Cancelled]}
"""
)
NET = total(IN_Q2, lambda r: r[2] != "Cancelled")
SOUTH_NET = total(IN_Q2, lambda r: r[2] != "Cancelled" and r[1] == "South Zone")


def called(term: str, *filters: dict[str, Any], id: str = "n1", function: str = "sum") -> Recipe:
    return recipe(id, "value", part(function, "amount", *filters, NOW, term=term))


@pytest.mark.parametrize(
    ("text", "given"),
    [
        (f"Net sales were ₹{NET:,}.", called("net sales")),
        (f"Net sales were ₹{NET:,}.", called("net sales", KEPT)),
        (f"Net sales were ₹{NET:,}.", called("Net sales in Q2 FY27")),
        (f"Net sales were ₹{NET:,}.", called("Net sales, total")),
        (f"Net sales were ₹{NET:,}.", called("total quarterly net sales")),
        (f"Net sales were ₹{NET:,}.", called("sales", KEPT)),
        (f"Net sales were ₹{NET:,}.", called("sales")),
        (f"Net sales were ₹{NET:,}.", called("", KEPT)),
        (f"Net sales were ₹{NET:,}.", called("")),
        (f"Net sales were ₹{NET:,}.", called("amount")),
        (f"Net revenue was ₹{NET:,}.", called("revenue")),
        (f"South net sales were ₹{SOUTH_NET:,}.", called("South net sales", SOUTH)),
        (f"Net sales in the South were ₹{SOUTH_NET:,}.", called("net sales", SOUTH)),
        (f"Gross sales were {TWO}.", called("gross sales")),
        (f"Gross sales were {TWO}, before anything is taken off for net sales.", called("gross sales")),
        (f"Orders for ₹{Q2_SALES - NET:,} were cancelled, which net sales leave out.",
         called("cancelled orders", keep("status", "=", "Cancelled"))),
    ],
)  # fmt: skip
def test_an_agreed_meaning_is_used_under_other_names_too(text: str, given: Recipe) -> None:
    assert results(TITLE + text, given, setup=AGREED) == [("correct", [])]


@pytest.mark.parametrize(
    "term", ["net sales", "sales", "", "amount", "total net sales", "net sales in Q2"]
)
def test_a_figure_that_forgets_the_agreed_meaning_is_wrong(term: str) -> None:
    ((verdict, _),) = results(f"{TITLE}Net sales were {TWO}.", called(term), setup=AGREED)
    assert verdict == "wrong"


@pytest.mark.parametrize("term", ["invoiced amount", "gross sales", "turnover", "revenue"])
def test_another_name_than_the_agreed_one_is_a_doubt(term: str) -> None:
    ((verdict, reasons),) = results(f"{TITLE}Net sales were {TWO}.", called(term), setup=AGREED)
    assert verdict == "check" and "its agreed meaning was not used" in reasons[0]


# Columns with 0 and 1, and other numbers in the conditions -----------------------------------------------


def test_a_flag_is_no_hidden_number() -> None:
    data = "day,returned,rating,amount\n" + "".join(
        f"2026-08-{d:02},{d % 2},{d % 5},{100 + d}\n" for d in range(1, 20)
    )
    good = recipe("n1", "value", rows(keep("returned", "=", "1")))
    assert results("In August 2026, 10 orders came back.", good, data=data)[0][0] == "correct"
    stars = recipe("n1", "value", rows(keep("rating", ">=", "3")))
    ((verdict, reasons),) = results("In August 2026, 8 orders were good.", stars, data=data)
    assert verdict == "check" and "3" in reasons[0]
    named = "In August 2026, 8 orders had at least 3 stars."
    limit = recipe("n2", None, status="condition")
    given = recipe("n1", "value", rows(keep("rating", ">=", {"ref": "n2"})))
    assert [v for v, _ in results(named, given, limit, data=data)] == ["correct", "limit"]


# What the window says -------------------------------------------------------------------------------------


def test_an_amount_that_claude_calls_no_figure_is_still_looked_at() -> None:
    given = [recipe(id, None, status="not_a_figure") for id in ("n1", "n2")]
    got = results("About 40 came to our shop. Sales were ₹1,000.", *given)
    assert [v for v, _ in got] == ["check", "check"]


def test_text_in_other_scripts_costs_more_tokens() -> None:
    assert tokens("a" * 300) < tokens("ब" * 300)
    assert tokens("") == 0 or tokens("") == 1


def test_what_is_wrong_with_a_column_is_said_and_not_asked() -> None:
    check = opened("Sales were ₹1,000.", "amount\n1000\n", "fiscal_year_starts: April\n")
    assert "currency" in [q.id for q in check.questions()]
    (column,) = check.tables["sales"].columns
    column.currencies, column.doubts = ["INR", "USD"], ["“amount” holds several currencies."]
    check.tables["sales"].doubts = list(column.doubts)
    assert "currency" not in [q.id for q in check.questions()]
    assert check.notices.count("sales: “amount” holds several currencies.") == 1
