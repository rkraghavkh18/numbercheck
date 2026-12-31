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
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from pathlib import Path

import python_calamine

from . import limits
from .data_model import Column, DateOrder, Table
from .errors import FileRefused
from .numerals import (
    CURRENCY_SYMBOLS,
    ISO_CURRENCIES,
    NumberStyle,
    currency_code,
    header_unit,
    read_numeral,
)
from .safety import decode_text
from .xml_parts import Package, attr, child, local

SHARE_OF_TYPE = Decimal("0.95")
FEW_VALUES = 30
MAX_DECIMALS = 12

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
_TOTAL_ROW = re.compile(r"\s*(?:grand\s+|sub[\s-]?)?totals?\b[\s:]*.{0,30}", re.IGNORECASE)


def one_line(text: str) -> str:
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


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
    return int(text) if len(text) == 4 else 2000 + int(text)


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
        if order == "month_first":
            return _make_date(year, first, second)
        return _make_date(year, second, first) if order == "day_first" else None
    if m := _NAMED_DAY_FIRST.fullmatch(text):
        month = _MONTHS.get(m.group(2).lower())
        return _make_date(_full_year(m.group(3)), month, int(m.group(1))) if month else None
    if m := _NAMED_MONTH_FIRST.fullmatch(text):
        month = _MONTHS.get(m.group(1).lower())
        return _make_date(int(m.group(3)), month, int(m.group(2))) if month else None
    return None


def date_order(values: Iterable[str]) -> tuple[DateOrder, bool]:
    """The order the values themselves prove, and whether any of them depends on it."""
    first_big = second_big = False
    numeric = False
    for value in values:
        if m := _NUMERIC_DATE.fullmatch(value.strip()):
            a, b = int(m.group(1)), int(m.group(3))
            if a != b:
                numeric = True
            first_big = first_big or a > 12
            second_big = second_big or b > 12
    if first_big and not second_big:
        return "day_first", False
    if second_big and not first_big:
        return "month_first", False
    return "", numeric


class Options:
    def __init__(self, style: NumberStyle = "western", dates: DateOrder = "") -> None:
        self.style = style
        self.dates = dates


def _decide(
    name: str, cells: list[str], options: Options, header: str
) -> tuple[Column, dict[str, str]]:
    """Type a column. Returns it with a map from each distinct cell to its normalised text;
    a cell missing from the map is blank or unreadable."""
    counts = Counter(cells)
    blanks = sum(n for value, n in counts.items() if not value.strip())
    filled = {value: n for value, n in counts.items() if value.strip()}
    total = sum(filled.values())
    unit = header_unit(header)
    column = Column(name=name, kind="text", blanks=blanks, distinct=len(filled))
    column.personal = _PERSONAL_NAME.search(name) is not None
    if total == 0:
        return column, {}

    # dates first: 2026-07-03 is not a number, and 20260703 is a date only if the header says so
    proven, open_question = date_order(filled)
    order = proven or options.dates
    dates: dict[str, str] = {}
    waiting = 0
    named_date = re.search(r"date|\bday\b|_dt\b|_on$|_at$", name, re.IGNORECASE)
    for value, n in filled.items():
        if (iso := read_cell_date(value, order)) is not None:
            dates[value] = iso
        elif named_date and (m := _COMPACT.fullmatch(value.strip())):
            if (iso := _make_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))) is not None:
                dates[value] = iso
        elif not order and _NUMERIC_DATE.fullmatch(value.strip()):
            waiting += n
    read = sum(filled[v] for v in dates)
    if Decimal(read + waiting) >= SHARE_OF_TYPE * total and read + waiting:
        if waiting and open_question:
            column.date_order_needed = True
            column.kind = "text"
            return column, {v: v for v in filled}
        column.kind = "date"
        column.unreadable = total - read
        column.smallest, column.largest = min(dates.values()), max(dates.values())
        return column, dates

    zeros = any(_LEADING_ZERO.fullmatch(v.strip()) for v in filled)
    styles: list[NumberStyle] = [options.style]
    styles.append("western" if options.style == "european" else "european")
    for style in styles:
        numbers: dict[str, Decimal] = {}
        currencies: set[str] = set()
        percents = 0
        for value, n in filled.items():
            if (cell := read_cell_number(value, style)) is None:
                continue
            number, currency, percent = cell
            exponent = number.normalize().as_tuple().exponent
            if (
                not isinstance(exponent, int)
                or -exponent > MAX_DECIMALS
                or number.adjusted() + 1 + MAX_DECIMALS > 36
            ):
                continue
            numbers[value] = number
            if currency:
                currencies.add(currency)
            percents += n if percent else 0
        good = sum(filled[v] for v in numbers)
        if Decimal(good) < SHARE_OF_TYPE * total:
            continue
        whole_only = all(v == v.to_integral_value() for v in numbers.values())
        if zeros and whole_only:
            break  # codes such as 007 stay text
        if 0 < percents < good or len(currencies) > 1:
            break  # "12%" next to "12", or two currencies in one column: not one kind of number
        column.kind = "number"
        column.unreadable = total - good
        column.percent = percents > 0
        column.header_percent = unit.unit == "percent"
        column.currency = unit.currency or next(iter(currencies), "")
        column.scale = unit.scale if unit.scale != 1 or unit.currency else None
        plain = {v: f"{x.normalize():f}" for v, x in numbers.items()}
        column.decimals = max(len(p.partition(".")[2]) for p in plain.values())
        column.whole_digits = max(
            1, max(len(p.partition(".")[0].lstrip("-")) for p in plain.values())
        )
        column.smallest = f"{min(numbers.values()).normalize():f}"
        column.largest = f"{max(numbers.values()).normalize():f}"
        return column, plain

    looks_personal = sum(
        n
        for v, n in filled.items()
        if _EMAIL.fullmatch(v.strip()) or (_PHONE.fullmatch(v.strip()) and not zeros)
    )
    column.personal = column.personal or looks_personal * 2 > total
    if len(filled) <= FEW_VALUES:
        column.values = sorted(filled)
    return column, {v: v for v in filled}


def _header_row(rows: list[list[str]]) -> int:
    """The first row that is about as wide as the table: titles above it are narrower."""
    widths = [sum(1 for c in row if c.strip()) for row in rows[:50]]
    if not any(widths):
        return 0
    usual = Counter(w for w in widths if w).most_common(1)[0][0]
    for i, width in enumerate(widths):
        if width and Decimal(width) >= Decimal("0.6") * usual:
            return i
    return 0


def build_table(
    name: str, file: str, sheet: str, rows: list[list[str]], options: Options, folder: Path,
    index: int, strict_width: bool, first_row: int = 1,
) -> Table | None:  # fmt: skip
    top = _header_row(rows)
    if not rows or not any(c.strip() for c in rows[top]):
        return None
    header = rows[top]
    while header and not header[-1].strip():
        header = header[:-1]
    width = len(header)
    notices: list[str] = []
    doubts: list[str] = []
    if top:
        notices.append(f"The column names were taken from row {first_row + top}.")
    if width > limits.COLUMNS:
        raise FileRefused(f"A table has {width} columns. The limit is {limits.COLUMNS}.")
    numbers = [i for i in range(top + 1, len(rows)) if any(c.strip() for c in rows[i])]
    body = [rows[i] for i in numbers]
    if len(body) > limits.ROWS:
        raise FileRefused(f"A table has {len(body):,} rows. The limit is {limits.ROWS:,}.")
    uneven = sum(
        1
        for row in body
        if any(c.strip() for c in row[width:]) or (strict_width and len(row) != len(rows[top]))
    )
    if uneven:
        doubts.append(
            f"{uneven} row{'s have' if uneven > 1 else ' has'} more or fewer cells than the "
            "header, so some values may be in the wrong column."
        )
    names: list[str] = []
    seen: set[str] = set()
    for i, raw in enumerate(header):
        base = one_line(raw)[:200] or f"column_{i + 1}"
        unique, n = base, 1
        while unique.casefold() in seen:
            n += 1
            unique = f"{base}_{n}"
        if n > 1:
            notices.append(f"Two columns are called {base!r}. The later one is {unique!r} here.")
        seen.add(unique.casefold())
        names.append(unique)
    totals = [
        i
        for i, row in enumerate(body)
        if (label := next((c for c in row if c.strip()), "")) and _TOTAL_ROW.fullmatch(label)
    ]
    if totals:
        doubts.append(
            f"{len(totals)} row{'s look' if len(totals) > 1 else ' looks'} like a total, not a "
            "record, so sums may count values twice. Remove such rows from the data."
        )
    columns: list[Column] = []
    maps: list[dict[str, str]] = []
    for i, column_name in enumerate(names):
        cells = [row[i] if i < len(row) else "" for row in body]
        if any(len(c) > limits.CELL_CHARS for c in cells):
            raise FileRefused(
                f"A cell in this file has more than {limits.CELL_CHARS:,} characters."
            )
        column, mapping = _decide(column_name, cells, options, header[i])
        columns.append(column)
        maps.append(mapping)
        if column.unreadable:
            what = "numbers" if column.kind == "number" else "dates"
            notices.append(
                f"{column.unreadable} of {len(body) - column.blanks} values in "
                f"{column_name!r} could not be read as {what}."
            )
    path = folder / f"table{index}.csv"
    with path.open("w", encoding="utf-8", newline="") as out:
        for number, row in zip(numbers, body, strict=True):
            line = []
            for i in range(width):
                value = maps[i].get(row[i]) if i < len(row) else None
                line.append("" if value is None else '"' + value.replace('"', '""') + '"')
            # the row number keeps a row of blanks from being an empty line, and names the row
            out.write(",".join([*line, str(first_row + number)]) + "\n")
    table = Table(
        name=name, file=file, sheet=sheet, rows=len(body), columns=columns, notices=notices,
        doubts=doubts, path=str(path),
    )  # fmt: skip
    for column in columns:
        if column.kind == "text" and column.values and len(column.values) <= FEW_VALUES:
            known = {v.strip().upper() in ISO_CURRENCIES or v.strip() in CURRENCY_SYMBOLS
                     for v in column.values}  # fmt: skip
            if known == {True}:
                table.currency_column = column.name
                break
    return table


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
        rows = []
        for row in csv.reader(io.StringIO(text, newline=""), delimiter=best, strict=True):
            rows.append(row)
            if len(rows) > limits.ROWS + 50:
                raise FileRefused(f"This file has more than {limits.ROWS:,} rows, the limit.")
    except csv.Error as exc:
        if "field larger" in str(exc):
            raise FileRefused(
                f"A cell in this file has more than {limits.CELL_CHARS:,} characters, or a "
                "quotation mark is never closed."
            ) from exc
        raise FileRefused("This CSV file is damaged: a quotation mark is out of place.") from exc
    table = build_table(Path(name).stem, name, "", rows, options, folder, 0, strict_width=True)
    if table is None or not table.rows:
        raise FileRefused("This data file has no rows under its header.")
    if notice:
        table.notices.append(notice)
    return [table], []


def _excel_text(value: object) -> str:
    """Excel keeps numbers as binary floating point; 15 significant digits is what it shows."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        try:
            return f"{Decimal(format(value, '.15g')).normalize():f}"
        except InvalidOperation:
            return ""
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def _sheet_facts(content: bytes) -> tuple[dict[str, dict[str, int]], list[str]]:
    """What the usual library does not say: hidden rows and columns, formulas without a saved
    value and error cells, for each sheet, and the names of hidden sheets."""
    package = Package(content)
    main = package.main_part()
    targets = {rid: target for rid, _, target in package.relations(main)}
    facts: dict[str, dict[str, int]] = {}
    hidden: list[str] = []
    sheets = child(package.xml(main), "sheets")
    for sheet in sheets if sheets is not None else ():
        name = attr(sheet, "name") or ""
        if (attr(sheet, "state") or "visible") != "visible":
            hidden.append(name)
        part = targets.get(attr(sheet, "id") or "", "")
        count = {"rows": 0, "columns": 0, "formulas": 0, "errors": 0}
        if part in package.names:
            for element in package.stream(part, ("row", "c", "col")):
                kind = local(element)
                if kind == "col" and attr(element, "hidden") in ("1", "true"):
                    low, high = int(attr(element, "min") or 1), int(attr(element, "max") or 1)
                    count["columns"] += min(high - low + 1, limits.COLUMNS)
                elif kind == "row" and attr(element, "hidden") in ("1", "true"):
                    count["rows"] += 1
                elif kind == "c":
                    value = child(element, "v")
                    if attr(element, "t") == "e":
                        count["errors"] += 1
                    elif child(element, "f") is not None and (value is None or not value.text):
                        count["formulas"] += attr(element, "t") != "str"
        facts[name] = count
    return facts, hidden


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
    for index, (sheet_name, sheet) in enumerate(sheets):
        if sheet.total_height > limits.ROWS + 50:
            raise FileRefused(f"A sheet has more than {limits.ROWS:,} rows, the limit.")
        rows = [[_excel_text(v) for v in row] for row in sheet.to_python(skip_empty_area=True)]
        label = one_line(sheet_name) or f"sheet_{index + 1}"
        table = (
            build_table(
                label,
                name,
                sheet_name,
                rows,
                options,
                folder,
                index,
                False,
                (sheet.start or (0, 0))[0] + 1,
            )
            if rows
            else None
        )
        if table is None or not table.rows:
            if rows:
                not_read.append(f"the sheet {label!r}, which has no table")
            continue
        count = facts[sheet_name]
        if sheet_name in hidden:
            table.notices.append("This sheet is hidden in the file. It was read all the same.")
        if count["rows"]:
            table.notices.append(
                f"{count['rows']} hidden row{'s were' if count['rows'] > 1 else ' was'} read "
                "like the others."
            )
            table.doubts.append(
                f"The sheet has {count['rows']} hidden row{'s' if count['rows'] > 1 else ''}, "
                "which may or may not belong in the figures."
            )
        if count["columns"]:
            n = count["columns"]
            table.notices.append(f"{n} hidden column{'s were' if n > 1 else ' was'} read.")
        if count["formulas"]:
            n = count["formulas"]
            table.doubts.append(
                f"{n} formula{'s have' if n > 1 else ' has'} no saved value, so "
                f"{'their cells count' if n > 1 else 'its cell counts'} as blank. "
                "Open the file in Excel and save it."
            )
        if count["errors"]:
            n = count["errors"]
            table.doubts.append(f"{n} cell{'s show' if n > 1 else ' shows'} an Excel error.")
        tables.append(table)
    if not tables:
        raise FileRefused("This Excel file has no sheet with a table in it.")
    return tables, not_read
