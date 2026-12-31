"""CSV and Excel files. Every value is taken as text first; each column's type is then decided
from all of its values, in code, and what does not fit is counted instead of dropped.

Runs in the worker process. It writes a normalised copy of each table for DuckDB to load:
plain numbers, ISO dates, and nothing at all for a blank cell.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from collections import Counter
from collections.abc import Callable, Iterable
from decimal import Decimal, localcontext
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, NamedTuple, cast

import python_calamine

from . import limits
from .cell_formats import LOCAL, Shown, cell_formats
from .data_model import ROW_NUMBER, Cell, Column, DateOrder, Table
from .errors import FileRefused
from .numerals import (
    CURRENCY_FAMILIES,
    CURRENCY_SYMBOLS,
    ISO_CURRENCIES,
    HeaderUnit,
    NumberStyle,
    currency_code,
    header_unit,
    read_numeral,
    same_currency,
)
from .safety import decode_text
from .total_rows import find_totals
from .xml_parts import Package, attr, child, local

SHARE_OF_TYPE = Decimal("0.95")
FEW_VALUES = 30
MAX_WHOLE_DIGITS = 24
MAX_DECIMALS = 20  # Excel keeps 15 digits, so 1/300 has 17 decimals there
DIGITS = 38 - 7  # of a DECIMAL, with room to add up a million values
PRECISION = 60  # more digits than any value that is read
ONE = Decimal(1)
DATE_ORDERS: tuple[DateOrder, ...] = ("day_first", "month_first")
SHOWN_CURRENCY = "currency in the cell format"
Style = Literal["western", "european"]  # Indian grouping can't be mistaken for another number

_PLAIN = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?")
_LEADING_ZERO = re.compile(r"0\d+")
_EXPONENT = re.compile(r"[+-]?\d+(?:\.\d+)?[eE][+-]?\d{1,2}")
_CELL = re.compile(
    r"(?P<open>\()?\s*(?P<sign1>[-−+])?\s*(?P<cur1>[^\d\s().,+−-]{1,4}\.?)?\s*(?P<sign2>[-−])?\s*"
    r"(?P<num>\d[\d.,'’\u00a0\u202f\u2009]*|\.\d+)\s*(?P<pct>%)?\s*(?P<cur2>[^\d\s().,+−%-]{1,3})?\s*"
    r"(?P<sign3>[-−])?\s*(?P<close>\))?"
)

_MONTHS = {
    m: i
    for i, names in enumerate(
        (
            "jan january", "feb february", "mar march", "apr april", "may", "jun june",
            "jul july", "aug august", "sep sept september", "oct october", "nov november",
            "dec december",
        ),
        1,
    )
    for m in names.split()
}  # fmt: skip
_ISO = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T\s]\d{1,2}:\d{2}.*)?")
_NUMERIC_DATE = re.compile(r"(\d{1,2})([-/.])(\d{1,2})\2(\d{4}|\d{2})(?:[T\s,]+\d{1,2}:\d{2}.*)?")
_NAMED_DAY_FIRST = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?[\s-]+([A-Za-z]+)\.?,?[\s-]+(\d{4}|\d{2})")
_NAMED_MONTH_FIRST = re.compile(r"([A-Za-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})")
_COMPACT = re.compile(r"((?:19|20)\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])")

_PERSONAL_NAME = re.compile(
    r"e-?mail|phone|mobile|contact|address|passport|aadhaar|\bpan\b|ssn|birth|\bdob\b|"
    r"(?:first|last|full|middle|user|customer|client|employee|contact|person|patient|account|"
    r"supplier|vendor|holder|sales\s?(?:rep|person))[\s_-]*name|^name\d*$|"
    r"(?:^|[\s_-])(?:id|ids|uuid|guid|no|nr|number|num|code|ref|reference)$|^id[\s_-]|(?<=[a-z])Id$|"
    r"salesperson|sales\s?rep|employee|account\s?manager|\bowner\b|iban|card",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_PHONE = re.compile(r"\+?[\d\s().-]{8,20}")
_CURRENCY_NAME = re.compile(
    r"currenc|\bccy\b|\bcurr?\b|w(?:ä|ae)hrung|devise|valuta|moneda", re.IGNORECASE
)
_CODE = re.compile(r"[A-Z]{3}")
_PERIOD_NAME = re.compile(r"\d|[1-4]\d|5[0-3]|(?:19|20)\d\d(?:(?:0[1-9]|1[0-2])(?:[0-3]\d)?)?")


def one_line(text: str) -> str:
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def cell_text(cell: Cell) -> str:
    return cell if isinstance(cell, str) else f"{cell:f}"


def _filled(cell: Cell) -> bool:
    return isinstance(cell, Decimal) or bool(cell.strip())


def _any_filled(cells: Iterable[Cell]) -> bool:
    return any(isinstance(cell, Decimal) or cell.strip() for cell in cells)


def read_cell_number(text: str, style: NumberStyle) -> tuple[Decimal, str, bool] | None:
    """A cell as an exact number, with the currency written in it and whether it had a %."""
    text = text.strip()
    if _PLAIN.fullmatch(text) and (style != "european" or "." not in text):
        return Decimal(text), "", False
    if _EXPONENT.fullmatch(text):
        return Decimal(text), "", False
    m = _CELL.fullmatch(text)
    if not m or bool(m.group("open")) != bool(m.group("close")):
        return None
    currency = ""
    for name in ("cur1", "cur2"):
        if m.group(name):
            code = currency_code(m.group(name))
            if not code or currency:
                return None
            currency = code
    if m.group("num").startswith("0." if style == "european" else "0,"):
        return None  # 0.125 is not a hundred and twenty-five in any style
    read = read_numeral(m.group("num"), style)
    if read.value is None:
        return None
    signs = [s for s in (m.group("sign1"), m.group("sign2"), m.group("sign3")) if s and s != "+"]
    if len(signs) + bool(m.group("open")) > 1:
        return None
    value = -read.value if signs or m.group("open") else read.value
    percent = bool(m.group("pct"))
    return value / 100 if percent else value, currency, percent


def _full_year(text: str) -> int:
    """Two digits are read as Excel does: 49 is 2049, 50 is 1950."""
    year = int(text)
    return year if len(text) == 4 else year + (2000 if year < 50 else 1900)


def _make_date(year: int, month: int, day: int) -> str | None:
    try:
        return dt.date(year, month, day).isoformat()
    except ValueError:
        return None


def read_cell_date(text: str, order: DateOrder) -> str | None:
    text = text.strip()
    if m := _ISO.fullmatch(text):
        return _make_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    if m := _NUMERIC_DATE.fullmatch(text):
        first, second, year = int(m.group(1)), int(m.group(3)), _full_year(m.group(4))
        if order == "month_first" or first == second:
            return _make_date(year, first, second)
        return _make_date(year, second, first) if order == "day_first" else None
    if m := _NAMED_DAY_FIRST.fullmatch(text):
        month = _MONTHS.get(m.group(2).lower())
        return _make_date(_full_year(m.group(3)), month, int(m.group(1))) if month else None
    if m := _NAMED_MONTH_FIRST.fullmatch(text):
        month = _MONTHS.get(m.group(1).lower())
        return _make_date(int(m.group(3)), month, int(m.group(2))) if month else None
    return None


def date_order(values: Iterable[str]) -> DateOrder:
    """The order the values themselves prove."""
    first_big = second_big = False
    for value in values:
        if m := _NUMERIC_DATE.fullmatch(value.strip()):
            first_big = first_big or int(m.group(1)) > 12
            second_big = second_big or int(m.group(3)) > 12
    if first_big == second_big:
        return ""
    return "day_first" if first_big else "month_first"


class Options:
    def __init__(self, style: NumberStyle = "western", dates: DateOrder = "") -> None:
        self.style: Style = "european" if style == "european" else "western"
        self.dates = dates


class NoHeader(FileRefused):
    """A table without a header. Its first row would be taken for the names, and sent."""


NO_HEADER = (
    "There is no header: the first row holds values, such as a date or an e-mail address, where "
    "the names of the columns should be. Add a row with names at the top."
)


class _Decided(NamedTuple):
    column: Column
    texts: dict[Cell, str]  # what each cell was read as; a blank or unreadable one is missing
    numbers: dict[Cell, Decimal] = {}  # noqa: RUF012 - the same as numbers, never changed
    style: Style | Literal["", "either"] = ""  # the number style that the values prove
    example: str = ""  # a value that means one thing in one style and another in the other


def _decide(name: str, header: str, cells: list[Cell], style: Style, dates: DateOrder) -> _Decided:
    """Type a column from all of its values."""
    filled = {value: n for value, n in Counter(cells).items() if _filled(value)}
    if any(isinstance(v, str) and len(v) > limits.CELL_CHARS for v in filled):
        raise FileRefused(f"A cell in this file has more than {limits.CELL_CHARS:,} characters.")
    total = sum(filled.values())
    column = Column(name=name, kind="text", blanks=len(cells) - total, distinct=len(filled))
    column.personal = _PERSONAL_NAME.search(name) is not None
    if total == 0:
        return _Decided(column, {})
    # dates first: 2026-07-03 is not a number, and 20260703 is a date only if the header says so
    if (texts := _as_dates(column, filled, total, dates)) is not None:
        return _Decided(column, texts)
    if (numbers := _as_numbers(column, header_unit(header), filled, total, style)) is not None:
        return numbers
    texts = {v: cell_text(v) for v in filled}
    codes = any(_LEADING_ZERO.fullmatch(t.strip()) for t in texts.values())
    looks_personal = sum(
        n
        for v, n in filled.items()
        if _EMAIL.fullmatch(texts[v].strip()) or (_PHONE.fullmatch(texts[v].strip()) and not codes)
    )
    column.personal = column.personal or looks_personal * 2 > total
    if len(filled) <= FEW_VALUES:
        column.values = sorted(set(texts.values()))
        column.distinct = len(column.values)
    return _Decided(column, texts)


def _as_dates(
    column: Column, filled: dict[Cell, int], total: int, given: DateOrder
) -> dict[Cell, str] | None:
    """The cells as dates, or None when too few of them are dates."""
    order = date_order(v for v in filled if isinstance(v, str)) or given
    named_date = re.search(r"date|\bday\b|_dt\b|_on$|_at$", column.name, re.IGNORECASE)
    dates: dict[Cell, str] = {}
    waiting = 0
    for value, n in filled.items():
        if isinstance(value, Decimal) and not named_date:
            continue
        text = cell_text(value).strip()
        if (iso := read_cell_date(text, order)) is not None:
            dates[value] = iso
        elif named_date and (m := _COMPACT.fullmatch(text)):
            if (iso := _make_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))) is not None:
                dates[value] = iso
        elif not order and _NUMERIC_DATE.fullmatch(text):
            if read_cell_date(text, "day_first") or read_cell_date(text, "month_first"):
                waiting += n
    read = sum(filled[v] for v in dates)
    if not read + waiting or Decimal(read + waiting) < SHARE_OF_TYPE * total:
        return None
    if waiting:
        column.date_order_needed = True
        return {v: cell_text(v) for v in filled}
    column.kind = "date"
    column.unreadable = total - read
    column.smallest, column.largest = min(dates.values()), max(dates.values())
    return dates


def _style_of(values: Iterable[Cell]) -> tuple[Style | Literal["", "either"], str]:
    """The number style that text cells prove: 12.5 is Western and 1.234,50 European. 1.234 can
    be both, and is returned as the example."""
    example = ""
    for value in values:
        if isinstance(value, str) and ("." in value or "," in value):
            western, european = (read_cell_number(value, s) for s in ("western", "european"))
            if (western is None) != (european is None):
                return "european" if western is None else "western", ""
            if western != european:
                example = example or value.strip()
    return "either" if example else "", example


def _as_numbers(
    column: Column, unit: HeaderUnit, filled: dict[Cell, int], total: int, given: Style
) -> _Decided | None:
    """The cells as numbers, or None when too few of them are numbers of one kind."""
    proof, example = _style_of(filled)
    # what one value proves can still be a slip in a column that is written the other way
    styles: list[Style] = [given]
    if proof == "western" or proof == "european":
        styles = [proof, "european" if proof == "western" else "western"]
    codes = any(isinstance(v, str) and _LEADING_ZERO.fullmatch(v.strip()) for v in filled)
    for style in styles:
        numbers: dict[Cell, Decimal] = {}
        currencies: set[str] = set()
        percents = zeros = 0
        for value, n in filled.items():
            read = (
                (value, "", False) if isinstance(value, Decimal) else read_cell_number(value, style)
            )
            if read is None or read[0].adjusted() >= MAX_WHOLE_DIGITS:
                continue
            numbers[value], currency, percent = read
            if currency:
                currencies.add(currency)
            if percent:
                percents += n
            elif not read[0]:
                zeros += n
        good = total if len(numbers) == len(filled) else sum(filled[v] for v in numbers)
        if Decimal(good) < SHARE_OF_TYPE * total:
            continue
        if codes and all(v == v.to_integral_value() for v in numbers.values()):
            return None  # codes such as 007 stay text
        if 0 < percents < good - zeros or len(_different(currencies)) > 1:
            return None  # "12%" next to "12", or two currencies: not one kind of number
        column.kind = "number"
        column.unreadable = total - good
        column.percent = percents > 0
        column.header_percent = unit.unit == "percent"
        column.currency = unit.currency
        _set_currency(column, _different(currencies))
        column.scale = unit.scale if unit.scale != 1 else None
        column.letter_scale = not unit.currency and len(unit.scale_word) == 1
        texts = {v: f"{x.normalize():f}" for v, x in numbers.items()}
        room = min(MAX_DECIMALS, DIGITS - _whole_digits(numbers))
        column.decimals = _decimals(texts)
        if column.decimals > room:
            for v in [v for v, t in texts.items() if len(t.partition(".")[2]) > room]:
                numbers[v] = round(numbers[v], room)
                texts[v] = f"{numbers[v].normalize():f}"
                column.rounded += filled[v]
            column.decimals = _decimals(texts)
        column.whole_digits = _whole_digits(numbers)
        column.smallest = f"{min(numbers.values()).normalize():f}"
        column.largest = f"{max(numbers.values()).normalize():f}"
        used = style if proof in ("western", "european") else proof
        return _Decided(column, texts, numbers, used, example)
    return None


def _decimals(texts: dict[Cell, str]) -> int:
    return max(len(t.partition(".")[2]) for t in texts.values())


def _whole_digits(numbers: dict[Cell, Decimal]) -> int:
    largest = max(max(numbers.values()), -min(numbers.values()))
    return max(1, largest.adjusted() + 1) if largest else 1


def _different(currencies: set[str]) -> set[str]:
    """Without a general sign, such as $, next to a currency that it can stand for."""
    return {c for c in currencies if not CURRENCY_FAMILIES.get(c, frozenset()) & (currencies - {c})}


def _set_currency(column: Column, found: set[str]) -> None:
    """Take the currency from the cells, unless the column's name gives another one."""
    for currency in found:
        if not column.currency:
            column.currency = currency
        elif not same_currency(column.currency, currency):
            column.doubts.append(
                f"The name of “{column.name}” says {column.currency}, but its cells show {currency}."
            )


def _settle_style(
    decided: list[_Decided], again: Callable[[int, Style], _Decided], given: Style, separator: str
) -> list[str]:
    """One number style for a whole file: values such as 1.234 are read as the clear ones are."""
    proven = {d.style for d in decided if d.style in ("western", "european")}
    for i, d in enumerate(decided):
        if d.style != "either":
            continue
        style, sure = given, not proven and _fits_the_file(given, d.example, separator)
        if len(proven) == 1:
            style, sure = "european" if "european" in proven else "western", True
        elif not sure and not proven and separator == (";" if given == "western" else ","):
            style = "european" if given == "western" else "western"  # as such files usually are
        if style != given:
            decided[i] = d = again(i, style)
        if not sure:
            sign = "dot" if "." in d.example else "comma"
            d.column.doubts.append(
                f"“{d.column.name}” holds numbers such as {d.example}, and nothing in the file "
                f"shows whether the {sign} stands before decimals or marks thousands."
            )
    if len(proven) > 1:
        return [
            "The numbers in this table are written in two styles, such as 1,234.50 and 1.234,50."
        ]
    return []


def _fits_the_file(style: Style, example: str, separator: str) -> bool:
    """Whether the report's number style is a safe guess for 1.234 or 1,234. Groups of thousands
    are more common than exactly three decimals, and where the comma is the decimal sign, files
    are separated by semicolons."""
    if style == "european":
        return separator != "," and ("." in example or separator == ";")
    return "," in example or separator == ","


def _read_formats(
    column: Column, cells: list[Cell], places: list[int], shown: dict[Shown, list[int]],
    title_scale: Decimal | None,
) -> list[str]:  # fmt: skip
    """What the cells look like in Excel: with a percent sign, a currency or a unit. `places` are
    the rows of the cells in the sheet, and `shown` has the rows for each way of showing."""
    total = sum(isinstance(c, Decimal) for c in cells)
    marked = {s: kept for s, rows in shown.items() if (kept := [r for r in rows if r >= places[0]])}
    name = column.name
    percent = {r for s, rows in marked.items() if s.percent for r in rows}
    if percent and 2 * len(percent) >= total:
        column.percent = True
        others = [c for r, c in zip(places, cells, strict=True) if c and r not in percent]
        if n := sum(isinstance(c, Decimal) for c in others):
            column.doubts.append(
                f"{n} of the {total} numbers in “{name}” {'are' if n > 1 else 'is'} not shown as a "
                "percentage, but the others are."
            )
        return []
    signs = sum(len(rows) for s, rows in marked.items() if s.percent_sign)
    column.header_percent = column.header_percent or (signs > 0 and 2 * signs >= total)
    found = _different({s.currency for s in marked if s.currency})
    if len(found) > 1:
        column.currencies = sorted(found)
    else:
        _set_currency(column, found - {LOCAL})
    units = sorted({s.unit for s in marked if s.unit})
    if len(units) > 1:
        column.doubts.append(
            f"The cells of “{name}” are shown with different words, such as “{one_line(units[0])}” "
            f"and “{one_line(units[1])}”."
        )
    sizes = {(s.scale, s.divided) for s in marked}
    if sum(map(len, marked.values())) < total:
        sizes.add((ONE, ONE))
    if len(sizes) > 1:
        column.doubts.append(f"The cells of “{name}” are shown in different scales.")
    elif sizes and sizes != {(ONE, ONE)}:
        word, divided = sizes.pop()
        if stated := column.scale or title_scale or (word if word != 1 else None):
            column.scale = stated / divided
        else:
            column.doubts.append(
                f"“{name}” is shown divided by {divided:,f} in Excel, but nothing says in which "
                "unit that is."
            )
    if percent:
        n = len(percent)
        return [
            f"{n} of the {total} numbers in {name!r} {'are' if n > 1 else 'is'} shown with a %."
        ]
    return []


# The header ---------------------------------------------------------------------------------------


def _header_row(rows: list[list[Cell]]) -> int:
    """The first row that is about as wide as the table: titles above it are narrower."""
    widths = [sum(1 for c in row if _filled(c)) for row in rows[:50]]
    if not any(widths):
        return 0
    usual = Counter(w for w in widths if w).most_common(1)[0][0]
    for i, width in enumerate(widths):
        if width and Decimal(width) >= Decimal("0.6") * usual:
            return i
    return 0


def _with_groups(above: list[Cell], header: list[str]) -> list[str]:
    """ "Q1 Sales" and "Q2 Sales", where the row above the names says Q1 and Q2 over groups with
    the same names. Anything less clear leaves the names as they are."""
    starts = [i for i, c in enumerate(above[: len(header)]) if _filled(c)]
    groups = [header[a:b] for a, b in pairwise([*starts, len(header)])]
    if len(groups) < 2 or any(g != groups[0] for g in groups):
        return header
    first = header[: starts[0]]
    if set(first) & set(groups[0]):
        return header
    labels = [cell_text(above[i]).strip() for i in starts for _ in groups[0]]
    return first + [
        f"{label} {name}" for label, name in zip(labels, header[starts[0] :], strict=True)
    ]


def _unit_above(rows: list[list[Cell]]) -> HeaderUnit:
    """The unit in a line above the names, such as "All amounts in ₹ lakhs" or "(USD)"."""
    for text in (one_line(cell_text(c)[:200]) for row in rows for c in row):
        unit = header_unit(text)
        if unit.scale != 1 and (unit.currency or len(unit.scale_word) > 1):
            return unit
        # a currency alone has to be the point of the line: "Swiss Re" is only a name
        if m := re.search(r"(?:\bin|\bcurrency|\()\W*?([^\s():]+)\W*$", text, re.IGNORECASE):
            if (unit := header_unit(m.group(1))).currency:
                return unit
    return HeaderUnit()


def _is_a_record(header: str, d: _Decided) -> bool:
    """Whether a column's name is surely one of its values, so that the file has no header."""
    text = header.strip()
    if _EMAIL.fullmatch(text):
        return True
    if d.column.kind == "date":
        return any(read_cell_date(text, order) for order in DATE_ORDERS)
    if d.column.kind == "number":
        read = read_cell_number(text, "western") or read_cell_number(text, "european")
        return read is not None and not read[2] and (bool(read[1]) or read[0] % 1 != 0)
    if sum(ch.isdigit() for ch in text) < 3:
        return False
    alike = sum(_shape(t) == _shape(text) for t in d.texts.values())
    return alike * 2 > len(d.texts)  # INV-001 above INV-002


def _shape(text: str) -> str:
    return re.sub(r"\d+", "9", re.sub(r"[^\W\d_]+", "A", text.strip()))


def _may_be_a_record(header: str, d: _Decided) -> bool:
    """The same with less certainty: "North" above North and South, or 100 above numbers. Years,
    months and weeks are ordinary names for a column of numbers."""
    text = header.strip()
    if d.column.kind == "number":
        return read_cell_number(text, "western") is not None and not _PERIOD_NAME.fullmatch(text)
    return text in d.texts and len(d.texts) > 1


# Tables -------------------------------------------------------------------------------------------


def _currency_columns(decided: list[_Decided], cells: list[list[Cell]]) -> list[int]:
    """The columns that say which currency a row is in, also when some of their values are not
    known. The one with the most different values comes first."""
    out: list[int] = []
    for i, d in enumerate(decided):
        if d.column.kind != "text" or not d.texts:
            continue
        codes = {
            v
            for v, t in d.texts.items()
            if t.strip().upper() in ISO_CURRENCIES or t.strip() in CURRENCY_SYMBOLS
        }
        named = _CURRENCY_NAME.search(d.column.name.replace("_", " "))
        words = any(currency_code(t) or _CODE.fullmatch(t.strip()) for t in d.texts.values())
        rows = sum(c in codes for c in cells[i]) if codes else 0
        most = 2 * len(codes) > len(d.texts) and 2 * rows > len(cells[i]) - d.column.blanks
        if (named and words) or most:
            out.append(i)
    out.sort(key=lambda i: -len(decided[i].texts))
    if any(cells[i] != cells[out[0]] for i in out):
        both = " and ".join(f"“{decided[i].column.name}”" for i in out[:2])
        for column in (d.column for d in decided):
            if column.kind == "number" and not column.currency:
                column.doubts.append(
                    f"Both {both} hold currencies, so it is not clear which one belongs to "
                    f"“{column.name}”."
                )
    return out


def _shown_currencies(places: list[int], shown: list[dict[Shown, list[int]]]) -> list[Cell]:
    """The currency that the cells of each row show."""
    rows: dict[int, set[str]] = {}
    for column in shown:
        for how, found in column.items():
            for row in found if how.currency else ():
                rows.setdefault(row, set()).add(how.currency)
    return [", ".join(sorted(rows.get(place, ()))) for place in places]


def _name_columns(header: list[str], cells: list[list[Cell]]) -> tuple[list[str], list[int]]:
    """A name of its own for each column, and the columns that share a name but not the values."""
    names: list[str] = []
    seen = {ROW_NUMBER}
    first: dict[str, int] = {}
    same: set[int] = set()
    for i, raw in enumerate(header):
        base = one_line(raw)[:200] or f"column_{i + 1}"
        unique, n = base, 1
        while unique.casefold() in seen:
            n += 1
            unique = f"{base}_{n}"
        seen.add(unique.casefold())
        names.append(unique)
        other = first.setdefault(base.casefold(), i)
        if cells[other] != cells[i]:
            same |= {other, i}
    return names, sorted(same)


def _not_as_written(column: Column, rows: int) -> list[str]:
    """Values that could not be read, or not completely."""
    out = []
    if n := column.unreadable:
        what = "numbers" if column.kind == "number" else "dates"
        out.append(
            f"{n} of {rows - column.blanks} values in {column.name!r} could not be read as {what}."
        )
    if n := column.rounded:
        out.append(
            f"{n} value{'s' if n > 1 else ''} in {column.name!r} {'have' if n > 1 else 'has'} "
            f"more decimals than can be kept and {'were' if n > 1 else 'was'} rounded."
        )
    return out


def _write_copy(
    path: Path, texts: list[dict[Cell, str]], cells: list[list[Cell]], places: list[int]
) -> None:
    """The normalised copy for DuckDB, column by column, because most values occur often."""
    quoted = [
        {cell: '"' + text.replace('"', '""') + '"' for cell, text in known.items()}
        for known in texts
    ]
    columns = [[q.get(c, "") for c in column] for q, column in zip(quoted, cells, strict=True)]
    with path.open("w", encoding="utf-8", newline="") as out:
        # the row number keeps a row of blanks from being an empty line, and names the row
        for line in zip(*columns, map(str, places), strict=True):
            out.write(",".join(line) + "\n")


def build_table(
    name: str, file: str, sheet: str, rows: list[list[Cell]], options: Options, folder: Path,
    index: int, strict_width: bool, first_row: int = 1, separator: str = "",
    shown: dict[int, dict[Shown, list[int]]] | None = None,
) -> Table | None:  # fmt: skip
    """`separator` is what stands between the values of a CSV file. `shown` says, for each column
    of an Excel sheet, in which rows a number has a special format."""
    shown = shown or {}
    top = _header_row(rows)
    if not rows or not _any_filled(rows[top]):
        return None
    header = [cell_text(c) for c in rows[top]]
    while header and not header[-1].strip():
        header.pop()
    width = len(header)
    notices: list[str] = []
    doubts: list[str] = []
    title = _unit_above(rows[:top])
    if top:
        header = _with_groups(rows[top - 1], header)
        said = one_line(" ".join(cell_text(c) for row in rows[:top] for c in row))[:200]
        notices.append(
            f"The column names were taken from row {first_row + top}."
            + (f" Above them stands: “{said}”." if said else "")
        )
    if width > limits.COLUMNS:
        raise FileRefused(f"A table has {width} columns. The limit is {limits.COLUMNS}.")
    numbers = [i for i in range(top + 1, len(rows)) if _any_filled(rows[i])]
    body = [rows[i] for i in numbers]
    places = [first_row + i for i in numbers]
    if len(body) > limits.ROWS:
        raise FileRefused(f"A table has {len(body):,} rows. The limit is {limits.ROWS:,}.")
    uneven = sum(
        1
        for row in body
        if (len(row) > width and _any_filled(row[width:]))
        or (strict_width and len(row) != len(rows[top]))
    )
    if uneven:
        doubts.append(
            f"{uneven} row{'s have' if uneven > 1 else ' has'} more or fewer cells than the "
            "header, so some values may be in the wrong column."
        )
    cells = [[row[i] if i < len(row) else "" for row in body] for i in range(width)]
    names, same = _name_columns(header, cells)
    notices += [
        f"Two columns are called {one_line(raw)!r}. The later one is {name!r} here."
        for raw, name in zip(header, names, strict=True)
        if raw.strip() and name != one_line(raw)[:200]
    ]

    def decide(i: int, style: Style) -> _Decided:
        return _decide(names[i], header[i], cells[i], style, options.dates)

    with localcontext(prec=PRECISION):
        decided = [decide(i, options.style) for i in range(width)]
        notices += _settle_style(decided, decide, options.style, separator)
        for i, how in shown.items():
            if i < width and decided[i].column.kind == "number":
                title_scale = title.scale if title.scale != 1 else None
                notices += _read_formats(decided[i].column, cells[i], places, how, title_scale)
        if body and any(map(_is_a_record, header, decided)):
            raise NoHeader(NO_HEADER)
        totals = find_totals(
            [d.column for d in decided],
            cells,
            [d.texts for d in decided],
            [d.numbers for d in decided],
        )
    if odd := [h for h, d in zip(header, decided, strict=True) if _may_be_a_record(h, d)]:
        doubts.append(
            f"“{one_line(odd[0])[:60]}” is used as the name of a column, but it looks like one of "
            "its values. If the first row is a record, add a row with names above it. If it is a "
            "name, write it in words."
        )
    if totals:
        doubts.append(
            f"{len(totals)} row{'s look' if len(totals) > 1 else ' looks'} like a total, not a "
            "record, so sums may count values twice. Remove such rows from the data."
        )
    for i in same:
        decided[i].column.doubts.append(
            f"Two columns are called “{one_line(header[i])}”, so the calculation may use the wrong "
            "one."
        )
    for d in decided:
        notices += _not_as_written(d.column, len(body))
    if title.currency or title.scale != 1:
        notices.append("The line above the column names was used for the unit of the amounts.")
    found = _currency_columns(decided, cells)
    if not found and any(d.column.currencies for d in decided):
        # as a column of its own, a calculation can pick one currency with a filter
        mixed = [shown[i] for i, d in enumerate(decided) if d.column.currencies]
        cells.append(_shown_currencies(places, mixed))
        extra = SHOWN_CURRENCY + " " * (SHOWN_CURRENCY in names)
        found = [len(decided)]
        decided.append(_decide(extra, "", cells[-1], options.style, options.dates))
        notices.append(
            "Only the cell format shows which currency an amount is in. NumberCheck added it as "
            f"the column {extra!r}."
        )
    path = folder / f"table{index}.csv"
    _write_copy(path, [d.texts for d in decided], cells, places)
    return Table(
        name=name, file=file, sheet=sheet, rows=len(body), columns=[d.column for d in decided],
        notices=notices, doubts=doubts, currency=title.currency,
        scale=title.scale if title.scale != 1 else None,
        currency_column=decided[found[0]].column.name if found else "",
        total_rows=[places[i] for i in totals], path=str(path),
    )  # fmt: skip


def read_csv(
    name: str, content: bytes, options: Options, folder: Path
) -> tuple[list[Table], list[str]]:
    text, notice = decode_text(content)
    sample = [line for line in text[:200_000].splitlines() if line.strip()][:30]
    if not sample:
        raise FileRefused("This data file is empty.")
    best, best_score = ",", (-1, 0)
    for delimiter in ",;\t|":
        widths = [len(row) for row in csv.reader(sample, delimiter=delimiter)]
        usual, times = Counter(widths).most_common(1)[0]
        score = (times if usual > 1 else -1, usual)
        if score > best_score:
            best, best_score = delimiter, score
    csv.field_size_limit(limits.CELL_CHARS)
    try:
        rows: list[list[Cell]] = []
        for row in csv.reader(io.StringIO(text, newline=""), delimiter=best, strict=True):
            rows.append(cast(list[Cell], row))
            if len(rows) > limits.ROWS + 50:
                raise FileRefused(f"This file has more than {limits.ROWS:,} rows, the limit.")
    except csv.Error as exc:
        if "field larger" in str(exc):
            raise FileRefused(
                f"A cell in this file has more than {limits.CELL_CHARS:,} characters, or a "
                "quotation mark is never closed."
            ) from exc
        raise FileRefused("This CSV file is damaged: a quotation mark is out of place.") from exc
    table = build_table(
        Path(name).stem, name, "", rows, options, folder, 0, strict_width=True, separator=best
    )
    if table is None or not table.rows:
        raise FileRefused("This data file has no rows under its header.")
    if notice:
        table.notices.append(notice)
    return [table], []


def _excel_cell(value: object) -> Cell:
    """Excel keeps numbers as binary floating point; 15 significant digits is what it shows."""
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float | int):
        number = Decimal(value) if isinstance(value, int) else Decimal(format(value, ".15g"))
        return number if number.is_finite() else str(value)
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


class _SheetFacts:
    """What the usual library does not say about a sheet."""

    def __init__(self) -> None:
        self.rows = 0  # hidden ones
        self.columns = 0
        self.formulas = 0  # without a saved value
        self.errors = 0
        self.shown: dict[int, dict[Shown, list[int]]] = {}  # the rows, for each column from 0


def _column_number(letters: str) -> int:
    """A is 0, Z is 25 and AA is 26."""
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def _sheet_facts(content: bytes) -> tuple[dict[str, _SheetFacts], list[str]]:
    """Hidden rows and columns, formulas without a saved value, error cells and what the cell
    formats show, for each sheet, and the names of hidden sheets."""
    package = Package(content)
    main = package.main_part()
    targets = {rid: target for rid, _, target in package.relations(main)}
    formats = cell_formats(package, main)
    facts: dict[str, _SheetFacts] = {}
    hidden: list[str] = []
    sheets = child(package.xml(main), "sheets")
    for sheet in sheets if sheets is not None else ():
        name = attr(sheet, "name") or ""
        if (attr(sheet, "state") or "visible") != "visible":
            hidden.append(name)
        part = targets.get(attr(sheet, "id") or "", "")
        facts[name] = _SheetFacts()
        if part in package.names:
            _read_sheet(facts[name], package, part, formats)
    return facts, hidden


def _formula_without_value(cell: Any) -> bool:
    value = child(cell, "v")
    return child(cell, "f") is not None and (value is None or not value.text)


def _read_sheet(facts: _SheetFacts, package: Package, part: str, formats: dict[str, Shown]) -> None:
    columns: dict[str, int] = {}
    found: dict[tuple[int, str], list[int]] = {}
    number = 0
    formulas = False  # in the row that is being read
    for element in package.stream(part, ("row", "col", "f")):
        kind = local(element)
        if kind == "f":
            formulas = True
            continue
        if kind == "col":
            if attr(element, "hidden") in ("1", "true"):
                low, high = int(attr(element, "min") or 1), int(attr(element, "max") or 1)
                facts.columns += min(high - low + 1, limits.COLUMNS)
            continue
        if element.get("hidden") in ("1", "true"):
            facts.rows += 1
        number = int(element.get("r") or number + 1)
        for i, cell in enumerate(element):  # this runs for every cell, so it does little
            kind, style = cell.get("t"), cell.get("s")
            if kind == "e":
                facts.errors += 1
            elif formulas and _formula_without_value(cell):
                facts.formulas += kind != "str"
            elif style in formats and kind in (None, "n") and len(cell):
                letters = (cell.get("r") or "").rstrip("0123456789")
                if letters not in columns:
                    columns[letters] = _column_number(letters)
                found.setdefault((columns[letters] if letters else i, style), []).append(number)
        formulas = False
    for (column, style), rows in found.items():
        facts.shown.setdefault(column, {}).setdefault(formats[style], []).extend(rows)


def read_xlsx(
    name: str, content: bytes, options: Options, folder: Path
) -> tuple[list[Table], list[str]]:
    facts, hidden = _sheet_facts(content)
    try:
        book = python_calamine.CalamineWorkbook.from_filelike(io.BytesIO(content))
        sheets = [(s, book.get_sheet_by_name(s)) for s in facts if s in book.sheet_names]
    except Exception as exc:
        raise FileRefused("This Excel file is damaged and cannot be read.") from exc
    tables: list[Table] = []
    not_read: list[str] = []
    no_header = 0
    for index, (sheet_name, sheet) in enumerate(sheets):
        if sheet.total_height > limits.ROWS + 50:
            raise FileRefused(f"A sheet has more than {limits.ROWS:,} rows, the limit.")
        rows = [[_excel_cell(v) for v in row] for row in sheet.to_python(skip_empty_area=True)]
        label = one_line(sheet_name) or f"sheet_{index + 1}"
        if not rows:
            continue
        count = facts[sheet_name]
        first_row, first_column = sheet.start or (0, 0)
        shown = {i - first_column: how for i, how in count.shown.items()}
        try:
            table = build_table(
                label, name, sheet_name, rows, options, folder, index, strict_width=False,
                first_row=first_row + 1, shown=shown,
            )  # fmt: skip
        except NoHeader:
            not_read.append(f"the sheet {label!r}, whose first row holds values and not names")
            no_header += 1
            continue
        if table is None or not table.rows:
            not_read.append(f"the sheet {label!r}, which has no table")
            continue
        if sheet_name in hidden:
            table.notices.append("This sheet is hidden in the file. It was read all the same.")
        if n := count.rows:
            table.notices.append(
                f"{n} hidden row{'s were' if n > 1 else ' was'} read like the others."
            )
            table.doubts.append(
                f"The sheet has {n} hidden row{'s' if n > 1 else ''}, which may or may not belong "
                "in the figures."
            )
        if n := count.columns:
            table.notices.append(f"{n} hidden column{'s were' if n > 1 else ' was'} read.")
        if n := count.formulas:
            table.doubts.append(
                f"{n} formula{'s have' if n > 1 else ' has'} no saved value, so "
                f"{'their cells count' if n > 1 else 'its cell counts'} as blank. "
                "Open the file in Excel and save it."
            )
        if n := count.errors:
            table.doubts.append(f"{n} cell{'s show' if n > 1 else ' shows'} an Excel error.")
        tables.append(table)
    if not tables:
        raise FileRefused(
            NO_HEADER if no_header else "This Excel file has no sheet with a table in it."
        )
    return tables, not_read
