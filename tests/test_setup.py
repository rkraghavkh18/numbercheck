"""Phase 2: setup.yaml is read strictly, and period codes become the right dates."""

from __future__ import annotations

import datetime as dt

import pytest

from numbercheck.errors import SetupError
from numbercheck.periods import UnknownPeriod, read_period
from numbercheck.setup_file import Setup, read_setup

from .golden import FOLDER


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
        ("\xff", None),
    ],
)
def test_mistakes_are_refused_with_a_reason(text: str, message: str | None) -> None:
    content = text.encode() if message else b"\xff\xfe\x00"
    with pytest.raises(SetupError, match=message or "UTF-8"):
        read_setup(content)


def test_an_empty_file_is_an_empty_setup() -> None:
    assert read_setup(b"") == Setup()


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
