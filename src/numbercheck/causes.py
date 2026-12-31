"""One simple explanation for a wrong figure, found by trying a few. A hint, never a verdict."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from decimal import Decimal

from .calc import Calculator, Result, exact
from .errors import NumberCheckError
from .explain import filter_text
from .finder import Figure
from .judge import digits_swapped, in_printed_unit, rounds_to
from .numerals import SCALE_LABELS
from .recipe import Filter, Formula, Part, Reading, Ref, parse_period
from .store import qi

MOST_SIBLINGS = 40


def _digits(f: Figure) -> int:
    return len(f"{abs(f.value or 0):.{f.decimals}f}".replace(".", "").lstrip("0"))


def _scale_slip(f: Figure, p: Decimal, x: Decimal) -> str:
    """The right digits with the wrong scale word."""
    if f.unit or f.kind == "claim" or _digits(f) < 2:
        return ""  # nearly any count is "0 thousand" or "1 thousand"
    base = x * f.scale
    for scale, label in SCALE_LABELS.items():
        if scale != f.scale and rounds_to(f, abs(p), abs(base / scale)):
            if f.scale == 1:
                return f"the figure is in {label}, but the report does not say so"
            return f"{SCALE_LABELS.get(f.scale, f.scale_word)} written for {label}"
    if f.scale != 1 and rounds_to(f, abs(p), abs(base)):
        return f"“{f.scale_word}” does not belong here"
    return ""


def _shift_code(code: str, steps: int) -> str | None:
    """The period `steps` before or after, written the same way: FY2027-Q2 to FY2027-Q1."""
    m = parse_period(code)
    if not m or m.group("day"):
        return None
    if m.group("myear"):
        month = int(m.group("myear")) * 12 + int(m.group("month")) - 1 + steps
        return f"{month // 12}-{month % 12 + 1:02d}"
    kind, year = m.group("kind"), int(m.group("year"))
    for name, letter, count in (("quarter", "Q", 4), ("half", "H", 2)):
        if m.group(name):
            index = year * count + int(m.group(name)) - 1 + steps
            return f"{kind}{index // count}-{letter}{index % count + 1}"
    return f"{kind}{year + steps}"


def _per_year(code: str) -> int:
    m = parse_period(code)
    if not m or m.group("myear"):
        return 12
    return 4 if m.group("quarter") else 2 if m.group("half") else 1


def period_name(code: str) -> str:
    year, _, part = code.partition("-")
    if year[:2] in ("FY", "CY"):
        label = f"FY{year[4:]}" if year[:2] == "FY" else year[2:]
        return f"{part} {label}".strip()
    return code


def _replace(parts: list[Part], old: Filter, new: Filter | None) -> list[Part]:
    out = []
    for part in parts:
        filters = [new if f == old else f for f in part.filters]
        out.append(part.model_copy(update={"filters": [f for f in filters if f is not None]}))
    return out


_FORMULAS: dict[Formula, Callable[[list[Decimal]], Decimal]] = {
    "value": lambda v: v[0],
    "difference": lambda v: v[0] - v[1],
    "change": lambda v: (v[0] - v[1]) / v[1],
    "ratio": lambda v: v[0] / v[1],
    "ratio_change": lambda v: v[0] / v[1] - v[2] / v[3],
}


def _by_value(calc: Calculator, part: Part, x: Filter) -> dict[str, Decimal]:
    """One part for every value of the column in one of its filters, read in one go."""
    (rest,) = _replace([part], x, None)
    whole = calc.part(rest)
    measure = qi(part.column or "")
    if part.combine != "none":
        measure += f" {'-' if part.combine == 'minus' else '*'} {qi(part.other_column or '')}"
    wanted = {
        "sum": f"sum({measure}), 1",
        "avg": f"sum({measure}), count({measure})",
        "min": f"min({measure}), 1",
        "max": f"max({measure}), 1",
        "count_rows": "count(*), 1",
        "count_distinct": f"count(DISTINCT {measure}), 1",
    }.get(part.function)
    if not wanted:
        return {}  # DuckDB's median is not exact
    name = qi(x.column)
    rows = calc.store.rows(
        f"SELECT {name}, grouping({name}), {wanted} FROM {qi(whole.table)} "  # noqa: S608 - quoted names
        f"WHERE {whole.where} GROUP BY GROUPING SETS (({name}), ())",
        list(whole.params),
    )
    raw = {(value, all_rows): exact(a) / b for value, all_rows, a, b in rows if a is not None and b}
    total = raw.pop((None, 1), Decimal(0))
    if not total:
        return {}
    scale = whole.value / total  # the amounts can be in lakhs
    return {value: a * scale for (value, _), a in raw.items() if value is not None}


def _siblings(
    calc: Calculator, reading: Reading, x: Filter, fits: Callable[[Decimal], bool]
) -> list[str]:
    """The other values of the column in one filter that would give the printed figure."""
    try:
        parts = [
            _by_value(calc, p, x) if x in p.filters else calc.part(p).value for p in reading.parts
        ]
    except NumberCheckError:
        return []
    out = []
    names = {v for p in parts if isinstance(p, dict) for v in p} - set(x.values)
    for name in sorted(names):
        values = [p.get(name) if isinstance(p, dict) else p for p in parts]
        known = [v for v in values if v is not None]
        try:
            if len(known) == len(values) and fits(_FORMULAS[reading.formula](known)):
                out.append(name)
        except ArithmeticError:
            continue
    return out


def _variations(
    calc: Calculator, reading: Reading, fits: Callable[[Decimal], bool]
) -> Iterator[tuple[str, Reading]]:
    parts = reading.parts
    codes = [
        str(v)
        for p in parts
        for x in p.filters
        for v in x.values
        if isinstance(v, str) and parse_period(v)
    ]
    if codes:
        per_year = _per_year(codes[0])
        for steps in dict.fromkeys((-1, 1, -per_year)):
            moved: list[Part] = []
            usable = True
            label = ""
            for part in parts:
                filters = []
                for x in part.filters:
                    if x.values and all(isinstance(v, str) and parse_period(v) for v in x.values):
                        shifted = [_shift_code(str(v), steps) for v in x.values]
                        usable = usable and None not in shifted
                        new = [s for s in shifted if s]
                        label = label or " and ".join(period_name(s) for s in new)
                        x = x.model_copy(update={"values": new})
                    filters.append(x)
                moved.append(part.model_copy(update={"filters": filters}))
            if usable:
                yield f"the figure for {label}", reading.model_copy(update={"parts": moved})
    seen: list[Filter] = []
    for part in parts:
        table = calc.tables.get(part.table)
        for x in part.filters:
            if x in seen or table is None:
                continue
            seen.append(x)
            column = table.column(x.column)
            single = x.op == "=" or (x.op == "in" and len(x.values) == 1)
            if column and column.kind == "text" and single and isinstance(x.values[0], str):
                if column.distinct <= MOST_SIBLINGS:
                    for value in _siblings(calc, reading, x, fits):
                        new_filter = x.model_copy(update={"values": [value]})
                        yield (
                            f"the figure for {value}",
                            reading.model_copy(update={"parts": _replace(parts, x, new_filter)}),
                        )
            described = filter_text(
                x, calc.setup, lambda r: calc.figures[r].text if r in calc.figures else r
            )
            if x.op == "!=" and all(isinstance(v, str) for v in x.values):
                what = " and ".join(str(v) for v in x.values if not isinstance(v, Ref))
                name = column.name if column else x.column
                label = f"it matches if rows where {name} is {what} are included"
            else:
                label = f"it matches without the condition “{described}”"
            yield label, reading.model_copy(update={"parts": _replace(parts, x, None)})


def likely_cause(
    calc: Calculator, f: Figure, p: Decimal, x: Decimal, reading: Reading, result: Result
) -> str:
    """`p` and `x` are signed and in the printed unit."""
    if (p < 0) == (x < 0) or not p or not x:
        if digits_swapped(f, p, x):
            return "digits swapped"
        if slip := _scale_slip(f, p, x):
            return slip
    if _digits(f) < 3:
        return ""

    def matches(value: Decimal) -> bool:
        return rounds_to(f, p, in_printed_unit(f, value, result.formula, result.dimension))

    found: list[str] = []
    for label, other in _variations(calc, reading, matches):
        try:
            again = calc.compute(other)
        except NumberCheckError:
            continue
        if again.dimension == result.dimension and matches(again.value):
            found.append(label)
            if len(found) > 1:
                return ""  # two explanations fit, so neither is likely enough
    return found[0] if found else ""
