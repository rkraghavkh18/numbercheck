"""Turning a period code into dates. Claude names the period; the dates are worked out here."""

from __future__ import annotations

import calendar
import datetime as dt
from typing import NamedTuple

from .errors import NumberCheckError
from .recipe import parse_period
from .setup_file import Setup


class UnknownPeriod(NumberCheckError):
    """The code is not one NumberCheck knows, or a fact is missing to turn it into dates."""


class Period(NamedTuple):
    first: dt.date
    last: dt.date
    months: int  # 0 for a single day


def _months(year: int, month: int, count: int) -> Period:
    end = month - 1 + count - 1
    last_year, last_month = year + end // 12, end % 12 + 1
    last = dt.date(last_year, last_month, calendar.monthrange(last_year, last_month)[1])
    return Period(dt.date(year, month, 1), last, count)


def read_period(code: str, setup: Setup) -> Period:
    m = parse_period(code)
    if not m:
        raise UnknownPeriod(f"“{code}” is not a period NumberCheck knows.")
    try:
        if m.group("myear"):
            year, month = int(m.group("myear")), int(m.group("month"))
            if m.group("day"):
                day = dt.date(year, month, int(m.group("day")))
                return Period(day, day, 0)
            return _months(year, month, 1)
        year, start = int(m.group("year")), 1
        if m.group("kind") == "FY":
            if setup.fiscal_year_starts is None:
                raise UnknownPeriod(
                    "This needs the month in which the fiscal year starts, which is not known yet."
                )
            start = setup.fiscal_year_starts
            if start != 1 and setup.fiscal_year_named_after == "end":
                year -= 1
        offset, count = 0, 12
        if m.group("quarter"):
            offset, count = 3 * (int(m.group("quarter")) - 1), 3
        elif m.group("half"):
            offset, count = 6 * (int(m.group("half")) - 1), 6
        month = start - 1 + offset
        return _months(year + month // 12, month % 12 + 1, count)
    except ValueError as exc:
        raise UnknownPeriod(f"“{code}” is not a real date.") from exc


def shift(period: Period, months: int) -> Period:
    month = period.first.year * 12 + period.first.month - 1 + months
    return _months(month // 12, month % 12 + 1, period.months)


_SHORT = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


def day(date: dt.date, year: bool = True) -> str:
    return f"{date.day} {_SHORT[date.month - 1]}" + (f" {date.year}" if year else "")


def show(period: Period) -> str:
    if period.first == period.last:
        return day(period.first)
    return f"{day(period.first, period.first.year != period.last.year)} to {day(period.last)}"
