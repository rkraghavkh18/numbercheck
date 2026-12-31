"""Explanations and number formats, written by code from the recipe."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from decimal import Decimal

from .calc import PartValue, Result
from .data_model import Table
from .errors import NumberCheckError
from .finder import Figure
from .judge import round_to
from .numerals import CURRENCY_SIGNS, NumberStyle
from .periods import day, read_period, show
from .recipe import Filter, Formula, Part, Reading, Recipe, Ref, parse_period
from .setup_file import Setup

FUNCTIONS = {
    "sum": "Sum of",
    "avg": "Average of",
    "min": "Smallest",
    "max": "Largest",
    "median": "Median of",
    "count_distinct": "Number of different values in",
}
FORMULAS: dict[Formula, str] = {
    "value": "a",
    "difference": "a − b",
    "change": "(a − b) ÷ b",
    "ratio": "a ÷ b",
    "ratio_change": "a ÷ b − c ÷ d",
}
_OPS = {
    "=": "is",
    "!=": "is not",
    "in": "is",
    ">": "above",
    ">=": "at least",
    "<": "below",
    "<=": "at most",
}


def grouped(value: Decimal, style: NumberStyle, decimals: int | None = None) -> str:
    """A number with separators. Without `decimals`, exactly as it is, up to four places."""
    if decimals is None:
        exponent = value.normalize().as_tuple().exponent
        shown = max(0, -exponent) if isinstance(exponent, int) else 0
        decimals = min(4, shown)
    text = f"{abs(round_to(value, decimals)):f}"
    whole, _, fraction = text.partition(".")
    if style == "indian" and len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        whole = re.sub(r"(?<=\d)(?=(?:\d{2})+$)", ",", head) + "," + tail
    else:
        whole = re.sub(r"(?<=\d)(?=(?:\d{3})+$)", ",", whole)
    if style == "european":
        whole = whole.replace(",", ".")
    point = "," if style == "european" else "."
    sign = "−" if round_to(value, decimals) < 0 else ""
    return sign + whole + (point + fraction if fraction else "")


def amount(value: Decimal, currency: str, style: NumberStyle, decimals: int | None = None) -> str:
    text = grouped(value, style, decimals)
    if not currency:
        return text
    sign = CURRENCY_SIGNS.get(currency, currency + " ")
    return f"−{sign}{text[1:]}" if text.startswith("−") else sign + text


def plain_value(part: PartValue, style: NumberStyle) -> str:
    if part.dimension == "percent":
        return grouped(part.value * 100, style) + "%"
    return amount(part.value, part.currency, style)


def corrected(f: Figure, x: Decimal, style: NumberStyle, stated: bool) -> str:
    """The right figure written the way the report writes this one. `stated` means a word such
    as "fell" already gives the direction, so no minus sign is needed."""
    if stated:
        x = abs(x)
    if f.kind == "claim":
        if f.claim == "share":
            return grouped(x * 100, style, 1) + "%"
        return grouped(x, style, 2) + "x"
    if f.kind == "fraction":
        return grouped(x * f.denominator, style, 1) + f"/{f.denominator}"
    digits = grouped(abs(x), style, f.decimals)
    if "," not in f.text and abs(f.value or Decimal(0)) >= 1000 and style != "european":
        digits = digits.replace(",", "")
    core = f.plain or (re.sub(r"[-−–‐‑()]|\bminus\s", "", f.text) if f.kind == "number" else f.text)
    pattern = r"\d[\d.,'’\u00a0\u202f\u2009]*\d|\d|\.\d+"
    if f.kind == "words":
        pattern = r"[A-Za-z]+(?:[\s-]+(?:and\s+)?[A-Za-z]+)*?(?=\s+(?:thousand|lakh|million|crore|billion|trillion|per\s?cent|percent)\b|$)"
    text = re.sub(pattern, lambda _: digits, core, count=1)
    text = re.sub(r"[*_`]", "", text).strip()
    if x < 0 and round_to(x, f.decimals) != 0:
        text = "−" + text.lstrip("+")
    return text


def with_unit(f: Figure, text: str) -> str:
    """Add the unit a table header gives, for showing a figure away from its table."""
    if f.unit_from == "own":
        return text
    sign = ""
    if text.startswith("−"):
        sign, text = "−", text[1:]
    if f.currency and not re.search(r"[^\d.,\s]", text):
        text = CURRENCY_SIGNS.get(f.currency, f.currency + " ") + text
    if f.scale_word:
        text += f" {f.scale_word}"
    if f.unit == "percent":
        text += "%"
    elif f.unit == "points":
        text += " percentage points"
    elif f.unit == "bps":
        text += " bps"
    return sign + text


def precise(f: Figure, x: Decimal, result: Result, style: NumberStyle) -> str:
    """The recalculated figure with more digits than the report prints."""
    if f.unit == "percent" and result.percentages:
        return grouped(x, style, 4) + " percentage points"
    if f.unit == "percent":
        return grouped(x, style, 4) + "%"
    if f.unit in ("points", "bps") and result.formula == "change":
        return grouped(result.value * 100, style, 4) + "%"
    if f.unit == "points":
        return grouped(x, style, 4) + " percentage points"
    if f.unit == "bps":
        return grouped(x, style, 2) + " bps"
    if f.unit == "multiple" or f.claim in ("change", "times"):
        return grouped(x, style, 4) + "x"
    if result.dimension == "money":
        return amount(
            result.value,
            result.currency or f.currency,
            style,
            None if result.value == round_to(result.value, 2) else 2,
        )
    if result.dimension in ("ratio", "percent"):
        return grouped(result.value * 100, style, 4) + "%"
    return grouped(result.value, style, None)


def _rows(n: int) -> str:
    return f"{n:,} row{'s' if n != 1 else ''}"


# Filters and parts ---------------------------------------------------------------------------


def filter_text(f: Filter, setup: Setup, ref: Callable[[str], str]) -> str:
    periods = [
        read_period(v, setup) for v in f.values if isinstance(v, str) and parse_period(v)
    ] if all(isinstance(v, str) and parse_period(v) for v in f.values) else []  # fmt: skip
    if periods:
        joined = " or ".join(show(p) for p in periods)
        if f.op in ("=", "in"):
            return joined
        if f.op == "!=":
            return f"not {joined}"
        words: dict[str, tuple[str, int]] = {
            ">=": ("from", 0),
            ">": ("after", 1),
            "<": ("before", 0),
            "<=": ("up to", 1),
        }
        word, end = words[f.op]
        return f"{f.column} {word} {day(periods[0].last if end else periods[0].first)}"
    values = [ref(v.ref) if isinstance(v, Ref) else v for v in f.values]
    if len(values) > 1:
        joined = ", ".join(values[:-1]) + (" and " if f.op == "!=" else " or ") + values[-1]
    else:
        joined = values[0] if values else "?"
    return f"{f.column} {_OPS[f.op]} {joined}"


Tables = Mapping[str, Table]


def _in_table(part: Part, tables: Tables, brief: bool) -> str:
    """The table, where the check has more than one. `brief` leaves out one that the name of the
    measured column already tells."""
    others = [t for name, t in tables.items() if name != part.table]
    if brief:
        others = [t for t in others if t.column(part.column or "")]
    return f" in {part.table}" if others else ""


def part_text(
    part: Part,
    setup: Setup,
    ref: Callable[[str], str],
    tables: Tables | None = None,
    brief: bool = False,
) -> str:
    table = (tables or {}).get(part.table)
    if part.function == "count_rows":
        what = "Number of rows" + (f" in {part.table}" if part.table else "")
    else:
        column = part.column or "?"
        if part.combine != "none":
            sign = "minus" if part.combine == "minus" else "times"
            column = f"({column} {sign} {part.other_column})"
        what = f"{FUNCTIONS[part.function]} {column}{_in_table(part, tables or {}, brief)}"
    try:
        conditions = [_condition(f, setup, ref, table) for f in part.filters]
    except NumberCheckError:
        conditions = [
            f"{f.column} {_OPS[f.op]} {', '.join(str(v) for v in f.values)}" for f in part.filters
        ]
    periods = [_is_period(f) and not _named(f, table) for f in part.filters]
    dates = [c for c, period in zip(conditions, periods, strict=True) if period]
    others = [c for c, period in zip(conditions, periods, strict=True) if not period]
    if others:
        what += " where " + ", ".join(others)
    if dates:
        what += ", " + ", ".join(dates)
    return what


def _is_period(f: Filter) -> bool:
    return bool(f.values) and all(isinstance(v, str) and parse_period(v) for v in f.values)


def _named(f: Filter, table: Table | None) -> bool:
    """Whether dates need the name of their column, because the table has several, or because the
    column holds text such as "2026-08"."""
    column = table.column(f.column) if table else None
    if table is None or column is None:
        return False
    return column.kind != "date" or sum(c.kind == "date" for c in table.columns) > 1


def _condition(f: Filter, setup: Setup, ref: Callable[[str], str], table: Table | None) -> str:
    if not _is_period(f) or not _named(f, table):
        return filter_text(f, setup, ref)
    column = table.column(f.column) if table else None
    if column and column.kind == "date":
        text = filter_text(f, setup, ref)
        return f"{f.column} is {text}" if f.op in ("=", "in", "!=") else text
    joined = " or ".join(str(v) for v in f.values)
    return f"{f.column} {_OPS[f.op]} {joined}"


def reading_text(
    reading: Reading | Recipe,
    setup: Setup,
    ref: Callable[[str], str],
    tables: Tables | None = None,
    brief: bool = False,
) -> str:
    """How the figure is worked out, without any result."""
    if reading.formula is None:
        return ""
    if reading.formula == "value" and reading.parts:
        return part_text(reading.parts[0], setup, ref, tables, brief) + "."
    texts = [f"{p.name} = {part_text(p, setup, ref, tables, brief)}" for p in reading.parts]
    return f"{FORMULAS[reading.formula]}, where " + "; ".join(texts) + "."


def result_text(
    reading: Reading | Recipe,
    result: Result,
    f: Figure,
    x: Decimal,
    setup: Setup,
    ref: Callable[[str], str],
    tables: Tables | None = None,
) -> str:
    """The full explanation: the calculation, each part's value and the rows it used."""
    style = setup.style
    final = precise(f, x, result, style)
    if result.formula == "value":
        text = f"{part_text(reading.parts[0], setup, ref, tables)}: {final}"
        if result.dimension == "money" and f.scale != 1:
            text += f" = {with_unit(f, corrected(f, x, style, False))}"
        return f"{text}. {_rows(result.parts[0].rows)}."
    parts = "; ".join(
        f"{p.name} = {part_text(p, setup, ref, tables)}: {plain_value(v, style)} ({_rows(v.rows)})"
        for p, v in zip(reading.parts, result.parts, strict=True)
    )
    return f"{FORMULAS[result.formula]} = {final}, where {parts}."
