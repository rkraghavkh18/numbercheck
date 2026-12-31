"""Phase 2: setup.yaml is read strictly, and period codes become the right dates."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from numbercheck.errors import SetupError
from numbercheck.periods import UnknownPeriod, read_period
from numbercheck.setup_file import Setup, read_setup, write_setup

from .golden import FOLDER

TWICE = """
definitions:
  - {name: net sales, function: sum, column: a}
  - {name: revenue, synonyms: [Net Sales], function: sum, column: b}
"""
YES_NO = """
definitions:
  - name: members
    function: count_rows
    filters: [{column: active, op: "=", values: [Yes]}]
"""


def test_the_golden_setup() -> None:
    setup = read_setup((FOLDER / "setup.yaml").read_bytes())
    assert (setup.fiscal_year_starts, setup.style) == (4, "indian")
    assert (setup.amounts.currency, setup.amounts.scale) == ("INR", "units")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("fiscal_year_start: April", "fiscal_year_start: this name is not known"),
        ("fiscal_year_starts: Smarch", "write a month"),
        ("fiscal_year_starts: 13", "write a month"),
        ("fiscal_year_starts: ma", "write a month"),
        ("fiscal_year_starts: true", "write a month"),
        ("amounts: {currency: RUPEES}", "currency code"),
        ("amounts: {scale: dozens}", "amounts.scale"),
        ("number_style: roman", "number_style"),
        ("company: a\ncompany: b", "twice"),
        ("a: &x [1]\nb: *x", "aliases"),
        ("company: !!python/object/apply:os.system ['true']", "not valid YAML"),
        ("- a\n- b", "names and values"),
        ("company: [", "not valid YAML"),
        ("company: 5", "company"),
        ("1: x", "must be text"),
        ("withhold: customer", "withhold"),
        ("about_within_percent: 0", "above 0 and up to 20"),
        ("about_within_percent: 50", "above 0 and up to 20"),
        ("about_within_percent: true", "above 0 and up to 20"),
        ("definitions: [{name: x, function: exec, column: a}]", "definitions.0.function"),
        ("definitions: [{name: x, function: sum, column: a, sql: DROP}]", "this name is not known"),
        ("definitions: [{name: x, function: sum}]", "name a column"),
        ("definitions: [{name: ' ', function: count_rows}]", "a name in words"),
        (TWICE, "defined twice"),
        (YES_NO, "in quotes"),
        ("\xff", None),
    ],
)
def test_mistakes_are_refused_with_a_reason(text: str, message: str | None) -> None:
    content = text.encode() if message else b"\xff\xfe\x00"
    with pytest.raises(SetupError, match=message or "UTF-8"):
        read_setup(content)


def test_an_empty_file_is_an_empty_setup() -> None:
    assert read_setup(b"") == Setup()


def test_plain_yaml_is_read_as_it_was_meant() -> None:
    """Dates, numbers and a bare = mean something else in YAML. None of them becomes a float."""
    text = """
about_within_percent: 2.5
definitions:
  - name: sales
    function: sum
    column: amount
    filters: [{column: year, op: =, values: [2026, 1.10]}]
    confirmed_on: 2026-10-05
"""
    setup = read_setup(text.encode())
    assert setup.about == Decimal("0.025")
    assert setup.definitions[0].filters[0].model_dump() == {
        "column": "year", "op": "=", "values": ["2026", "1.10"]
    }  # fmt: skip
    assert setup.definitions[0].confirmed_on == "2026-10-05"


words = st.text(min_size=1, max_size=20)


@example(company="0", names=["aaa"], column="a\x85b", values=["\u2028", "\x85"], about=Decimal(1))
@given(
    company=words,
    names=st.lists(st.from_regex(r"[a-z]{3,8}( [a-z]{3,8})?", fullmatch=True), min_size=1, max_size=4, unique=True),
    column=words,
    values=st.lists(words | st.sampled_from(["No", "on", "null", "=", "1.10", "2026-10-05", "*a", "&a", "!!x", "- a", "a: b", "#"]), min_size=1, max_size=3),
    about=st.decimals(min_value="0.1", max_value=20, places=1),
)  # fmt: skip
def test_what_is_written_reads_back_the_same(
    company: str, names: list[str], column: str, values: list[str], about: Decimal
) -> None:
    raw = {
        "company": company, "fiscal_year_starts": 7, "about_within_percent": about,
        "withhold": [column], "definitions": [
            {"name": n, "function": "sum", "column": column, "synonyms": [n + " all"],
             "filters": [{"column": column, "op": "!=", "values": values}]} for n in names
        ],
    }  # fmt: skip
    setup = Setup.model_validate(raw)
    assert read_setup(write_setup(setup)) == setup


@pytest.mark.parametrize(
    ("code", "start", "named", "first", "last"),
    [
        ("FY2027-Q2", 4, "end", "2026-07-01", "2026-09-30"),
        ("FY2027-Q4", 4, "end", "2027-01-01", "2027-03-31"),
        ("FY2027-H1", 4, "end", "2026-04-01", "2026-09-30"),
        ("FY2027", 4, "end", "2026-04-01", "2027-03-31"),
        ("FY2026-Q1", 4, "start", "2026-04-01", "2026-06-30"),
        ("FY2026-Q1", 1, "end", "2026-01-01", "2026-03-31"),
        ("FY2026-H2", 10, "end", "2026-04-01", "2026-09-30"),
        ("CY2026-Q3", 4, "end", "2026-07-01", "2026-09-30"),
        ("CY2026", 4, "end", "2026-01-01", "2026-12-31"),
        ("2028-02", 4, "end", "2028-02-01", "2028-02-29"),
        ("2026-08-15", 4, "end", "2026-08-15", "2026-08-15"),
    ],
)
def test_period_codes(code: str, start: int, named: str, first: str, last: str) -> None:
    setup = Setup.model_validate({"fiscal_year_starts": start, "fiscal_year_named_after": named})
    period = read_period(code, setup)
    assert (period.first, period.last) == (
        dt.date.fromisoformat(first),
        dt.date.fromisoformat(last),
    )


@pytest.mark.parametrize("code", ["Q2", "2026-13", "FY2027-Q5", "2026-02-30", "last month", ""])
def test_other_codes_are_refused(code: str) -> None:
    with pytest.raises(UnknownPeriod):
        read_period(code, Setup(fiscal_year_starts=4))
