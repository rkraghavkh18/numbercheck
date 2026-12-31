"""The true answers, in plain Python over the CSV files.

Nothing here comes from NumberCheck, on purpose: a mistake shared by the program and its test would
not show. `Calc` says what a sentence means; `answer` adds up the rows one by one.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, replace
from fractions import Fraction
from typing import Literal

Row = dict[str, str]
Tables = dict[str, list[Row]]
Month = tuple[int, int]


@dataclass(frozen=True)
class Rows:
    """Which rows of a table count."""

    table: str
    date: str = ""  # the date column
    months: tuple[Month, ...] = ()
    where: tuple[tuple[str, str], ...] = ()
    leave_out: tuple[tuple[str, str], ...] = ()
    above: tuple[str, Fraction] | None = None


@dataclass(frozen=True)
class Amount:
    how: Literal["sum", "average", "largest", "rows", "different"]
    rows: Rows
    column: str = ""
    minus: str = ""


@dataclass(frozen=True)
class Calc:
    """value: a. gap: a - b. change: (a - b) / b. share: a / b. moved: a / b - c / d."""

    formula: Literal["value", "gap", "change", "share", "moved"]
    parts: tuple[Amount, ...]


def read(files: dict[str, bytes]) -> Tables:
    return {
        name: list(csv.DictReader(io.StringIO(content.decode("utf-8"))))
        for name, content in files.items()
    }


def pick(tables: Tables, rows: Rows) -> list[Row]:
    out = []
    for row in tables[rows.table]:
        if rows.months:
            year, month, _ = row[rows.date].split("-")
            if (int(year), int(month)) not in rows.months:
                continue
        if any(row[column] != value for column, value in rows.where):
            continue
        if any(row[column] == value for column, value in rows.leave_out):
            continue
        if rows.above is not None and not Fraction(row[rows.above[0]]) > rows.above[1]:
            continue
        out.append(row)
    return out


def measure(tables: Tables, amount: Amount) -> Fraction:
    chosen = pick(tables, amount.rows)
    if amount.how == "rows":
        return Fraction(len(chosen))
    if amount.how == "different":
        return Fraction(len({row[amount.column] for row in chosen}))
    numbers = []
    for row in chosen:
        number = Fraction(row[amount.column])
        if amount.minus:
            number -= Fraction(row[amount.minus])
        numbers.append(number)
    if amount.how == "largest":
        return max(numbers)
    total = Fraction(0)
    for number in numbers:
        total += number
    return total / len(numbers) if amount.how == "average" else total


def answer(tables: Tables, calc: Calc) -> Fraction:
    """In single units; shares and changes as fractions of one."""
    values = [measure(tables, part) for part in calc.parts]
    if calc.formula == "value":
        return values[0]
    if calc.formula == "gap":
        return values[0] - values[1]
    if calc.formula == "change":
        return (values[0] - values[1]) / values[1]
    if calc.formula == "share":
        return values[0] / values[1]
    return values[0] / values[1] - values[2] / values[3]


# The usual slips, as other calculations -------------------------------------------------------


def with_rows(calc: Calc, **change: object) -> Calc:
    """The same calculation over other rows, in its first part."""
    first = calc.parts[0]
    rows = replace(first.rows, **change)  # type: ignore[arg-type]
    return replace(calc, parts=(replace(first, rows=rows), *calc.parts[1:]))


def with_everything(calc: Calc) -> Calc:
    """Nothing left out, such as cancelled orders, in any part."""
    return replace(
        calc, parts=tuple(replace(p, rows=replace(p.rows, leave_out=())) for p in calc.parts)
    )
