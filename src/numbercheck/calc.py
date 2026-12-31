"""From a recipe to an exact number.

A recipe is turned into SQL here. Column names are checked against the real columns and
quoted; values are passed as parameters. Anything that makes the result less than certain is
collected as a doubt, and a figure with a doubt can never be Correct.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, localcontext
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel

from .data_model import Column, Table
from .data_reader import read_cell_date, read_cell_number
from .errors import NumberCheckError
from .finder import Figure
from .numerals import currency_code
from .periods import Period, read_period
from .recipe import PARTS_NEEDED, Filter, Formula, Part, Reading, Recipe, Ref, parse_period
from .setup_file import SCALES, Setup
from .store import ROW_NUMBER, Store, qi, ql

Dimension = Literal["money", "number", "percent"]
PRECISION = 60

_AMOUNT_NAME = re.compile(
    r"amount|sales|revenue|turnover|cost|price|value|profit|budget|spend|expen[sd]|\bfees?\b|"
    r"\btax|\bgst\b|\bvat\b|income|earning|salar|wage|payment|\bpaid\b|balance|debit|credit|"
    r"discount|\bgross\b|\bnet\b|\bmrr\b|\barr\b|\bgmv\b|\bcogs\b|opex|capex|billing|invoiced|"
    r"payable|receivable|\bactuals?\b|forecast|loan|deposit|charge|premium|\brent(?:al)?s?\b|"
    r"commission|takings|proceeds|tariff|funding|grant|donation|refund|bonus|payroll|spent|"
    r"royalt|subsid",
    re.IGNORECASE,
)
_NOT_AMOUNT_NAME = re.compile(
    r"count|\bqty\b|quantity|units?\b|pct|percent|%|\brate\b|ratio|number|\bno\b|\bid\b|days|hours",
    re.IGNORECASE,
)


SAY_MONEY = "If they are amounts, say so in the setup file, under amounts and columns."


class CannotCheck(NumberCheckError):
    """The figure can't be checked. The message says why."""


class Money(NamedTuple):
    currency: str  # empty when it is not known
    scale: Decimal | None  # None when it is not known


class _Condition(NamedTuple):
    sql: str
    params: list[Any]
    uncertain: str  # true for rows whose place depends on a blank or a spelling
    uncertain_params: list[str]
    column: str


class PartValue(BaseModel):
    name: str
    value: Decimal  # money in single currency units, percentages as fractions
    rows: int
    dimension: Dimension
    currency: str = ""
    doubts: list[str] = []
    unknown_scale: bool = False
    sql: str  # with the values written in, for showing
    where: str  # the same condition with placeholders, for listing rows
    params: list[str | Decimal | dt.date] = []
    table: str


class Result(BaseModel):
    formula: Formula
    value: Decimal
    dimension: Literal["money", "number", "percent", "ratio"]
    currency: str = ""
    percentages: bool = False  # the difference of two percentages
    parts: list[PartValue]
    doubts: list[str]
    unknown_scale: bool = False


def amount_name(name: str) -> bool:
    words = re.sub(r"(?<=[a-z])(?=[A-Z])|_", " ", name)
    return bool(_AMOUNT_NAME.search(words)) and not _NOT_AMOUNT_NAME.search(words)


class Calculator:
    def __init__(
        self, store: Store, tables: dict[str, Table], figures: dict[str, Figure], setup: Setup
    ) -> None:
        self.store = store
        self.tables = tables
        self.figures = figures
        self.setup = setup
        self._cache: dict[str, PartValue | CannotCheck] = {}

    # what a column holds

    def money(self, table: Table, column: Column) -> Money | None:
        """The currency and scale of an amount column, or None when it is not an amount."""
        amounts = self.setup.amounts
        own = amounts.columns.get(column.name)
        default_scale = SCALES[amounts.scale] if amounts.scale else None
        if own is not None:
            return Money(
                own.currency or column.currency or amounts.currency or "",
                SCALES[own.scale] if own.scale else column.scale or default_scale,
            )
        if column.currency or column.scale is not None or amount_name(column.name):
            if column.percent or column.header_percent:
                return None
            return Money(
                column.currency or ("" if table.currency_column else amounts.currency or ""),
                column.scale if column.scale is not None else default_scale,
            )
        return None

    # filters

    def _column(self, table: Table, name: str) -> Column:
        column = table.column(name)
        if column is None:
            raise CannotCheck(f"The calculation uses a column the data does not have: “{name}”.")
        return column

    def _ref(self, ref: Ref, table: Table, column: Column) -> Decimal:
        figure = self.figures.get(ref.ref)
        if figure is None or figure.value is None or figure.number is None:
            raise CannotCheck("The calculation points at a number that is not in the report.")
        if figure.unit in ("percent", "points"):
            return figure.value / 100 if column.percent else figure.value
        money = self.money(table, column)
        scale = (money.scale if money else None) or Decimal(1)
        return figure.number / scale

    def _condition(self, table: Table, f: Filter, doubts: list[str]) -> _Condition:
        """SQL for one filter, and SQL for the rows whose place in it is uncertain."""
        column = self._column(table, f.column)
        name = qi(column.name)
        if not f.values or (f.op not in ("in", "=", "!=") and len(f.values) != 1):
            raise CannotCheck(f"The calculation gives no usable value for “{f.column}”.")
        if column.date_order_needed:
            raise CannotCheck(
                f"The dates in “{column.name}” could be day-first or month-first. "
                "Say which, and this can be checked."
            )
        if column.unreadable:
            doubts.append(
                f"{column.unreadable} value{'s' if column.unreadable > 1 else ''} in "
                f"“{column.name}” could not be read."
            )
        uncertain = f"{name} IS NULL"

        if column.kind == "date":
            clauses: list[str] = []
            params: list[Any] = []
            for value in f.values:
                if isinstance(value, Ref):
                    raise CannotCheck("The calculation compares a date with a number.")
                period = self._period(value)
                if f.op in ("=", "in"):
                    clauses.append(f"{name} BETWEEN ? AND ?")
                    params += [period.first, period.last]
                elif f.op == "!=":
                    clauses.append(f"({name} IS NULL OR {name} NOT BETWEEN ? AND ?)")
                    params += [period.first, period.last]
                else:
                    clauses.append(f"{name} {f.op} ?")
                    params.append(period.first if f.op in (">=", "<") else period.last)
            joiner = " AND " if f.op == "!=" else " OR "
            return _Condition(f"({joiner.join(clauses)})", params, uncertain, [], column.name)

        if column.kind == "number":
            numbers: list[Decimal] = []
            for value in f.values:
                if isinstance(value, Ref):
                    numbers.append(self._ref(value, table, column))
                    continue
                read = read_cell_number(value, "western")
                if read is None:
                    raise CannotCheck(
                        f"“{value}” is not a number, but “{column.name}” holds numbers."
                    )
                numbers.append(read[0])
            if f.op in ("=", "in"):
                sql = f"{name} IN ({', '.join('?' * len(numbers))})"
            elif f.op == "!=":
                sql = "(" + " AND ".join([f"{name} IS DISTINCT FROM ?"] * len(numbers)) + ")"
            else:
                sql = f"{name} {f.op} ?"
            return _Condition(sql, list(numbers), uncertain, [], column.name)

        if f.op not in ("=", "!=", "in"):
            raise CannotCheck(f"“{column.name}” holds text, so “{f.op}” does not work on it.")
        texts: list[str] = []
        for value in f.values:
            if isinstance(value, Ref):
                raise CannotCheck("The calculation compares text with a number.")
            texts.append(value)
        found = {
            row[0]
            for row in self.store.rows(
                f"SELECT DISTINCT {name} FROM {qi(table.name)} "  # noqa: S608 - quoted names
                f"WHERE {name} IN ({', '.join('?' * len(texts))})",
                texts,
            )
        }
        for text in texts:
            if text not in found:
                doubts.append(f"“{text}” does not occur in “{column.name}”.")
        lowered = ", ".join(["lower(trim(?))"] * len(texts))
        exact = ", ".join("?" * len(texts))
        uncertain = (
            f"{name} IS NULL OR ({name} NOT IN ({exact}) AND lower(trim({name})) IN ({lowered}))"
        )
        # IS DISTINCT FROM keeps blank rows, which a plain <> would drop without a word
        sql = (
            "(" + " AND ".join([f"{name} IS DISTINCT FROM ?"] * len(texts)) + ")"
            if f.op == "!="
            else f"{name} IN ({exact})"
        )
        return _Condition(sql, list(texts), uncertain, [*texts, *texts], column.name)

    def _period(self, value: str) -> Period:
        if parse_period(value):
            return read_period(value, self.setup)
        if iso := read_cell_date(value, ""):
            date = dt.date.fromisoformat(iso)
            return Period(date, date, 0)
        return read_period(value, self.setup)

    # parts

    def part(self, part: Part) -> PartValue:
        with localcontext() as context:
            context.prec = PRECISION
            return self._part(part)

    def _part(self, part: Part) -> PartValue:
        key = part.model_dump_json(exclude={"name", "term"})
        if key not in self._cache:
            try:
                self._cache[key] = self._run(part)
            except CannotCheck as exc:
                self._cache[key] = exc
            except NumberCheckError as exc:
                self._cache[key] = CannotCheck(str(exc))
        out = self._cache[key]
        if isinstance(out, CannotCheck):
            raise out
        return out.model_copy(update={"name": part.name})

    def _run(self, part: Part) -> PartValue:
        table = self.tables.get(part.table)
        if table is None:
            raise CannotCheck(f"The calculation uses a table that does not exist: “{part.table}”.")
        doubts = list(table.doubts)
        source = qi(table.name)

        # which rows
        conditions = [self._condition(table, f, doubts) for f in part.filters]
        where = " AND ".join(c.sql for c in conditions) or "true"
        params = [x for c in conditions for x in c.params]
        for i, c in enumerate(conditions):
            others = [other for j, other in enumerate(conditions) if j != i]
            rest = " AND ".join([f"({c.uncertain})", *[other.sql for other in others]])
            values = [*c.uncertain_params, *[x for other in others for x in other.params]]
            column_name = c.column
            blank, variant = self.store.rows(
                f"SELECT count(*) FILTER ({qi(column_name)} IS NULL), "  # noqa: S608 - quoted names
                f"count(*) FILTER ({qi(column_name)} IS NOT NULL) FROM {source} WHERE {rest}",
                values,
            )[0]
            if blank:
                doubts.append(
                    f"{blank} row{'s that matter have' if blank > 1 else ' that matters has'} "
                    f"no value in “{column_name}”."
                )
            if variant:
                doubts.append(
                    f"{variant} row{'s differ' if variant > 1 else ' differs'} from the wanted "
                    f"value in “{column_name}” only by capitals or spaces."
                )

        # what is measured
        measure, dimension, currency, scale, unknown_scale = self._measure(table, part, doubts)
        counted = f"count({measure})" if measure else "count(*)"
        rows, filled = self.store.rows(
            f"SELECT count(*), {counted} FROM {source} WHERE {where}",  # noqa: S608
            params,
        )[0]
        if rows == 0:
            raise CannotCheck("No rows in the data match this.")
        if part.function not in ("count_rows", "count_distinct") and filled == 0:
            raise CannotCheck("The matching rows have no values to calculate with.")
        if filled < rows and part.function != "count_rows":
            n = rows - filled
            doubts.append(
                f"{n} of the {rows} matching rows {'have' if n > 1 else 'has'} no readable value "
                f"in “{part.column}”."
            )
        if (
            dimension == "money"
            and table.currency_column
            and part.function not in ("count_rows", "count_distinct")
        ):
            currency = self._one_currency(table, where, params, doubts)

        shown = {
            "sum": f"sum({measure})",
            "avg": f"sum({measure}) / count({measure})",
            "min": f"min({measure})",
            "max": f"max({measure})",
            "median": f"median({measure})",
            "count_rows": "count(*)",
            "count_distinct": f"count(DISTINCT {measure})",
        }[part.function]
        value = self._aggregate(part, source, measure, where, params, filled)
        if part.function == "count_distinct" and measure:
            column = self._column(table, part.column or "")
            if column.kind == "text":
                folded = self.store.rows(
                    f"SELECT count(DISTINCT lower(trim({measure}))) FROM {source} WHERE {where}",  # noqa: S608
                    params,
                )[0][0]
                if folded != value:
                    doubts.append(
                        f"Some values in “{column.name}” differ only by capitals or spaces."
                    )
        return PartValue(
            name=part.name,
            value=value * scale,
            rows=rows,
            dimension=dimension,
            currency=currency,
            doubts=list(dict.fromkeys(doubts)),
            unknown_scale=unknown_scale,
            sql=_written_sql(shown, source, where, params),
            where=where,
            params=params,
            table=table.name,
        )

    def _measure(
        self, table: Table, part: Part, doubts: list[str]
    ) -> tuple[str, Dimension, str, Decimal, bool]:
        if part.function == "count_rows":
            if part.column is not None:
                doubts.append("The calculation counts rows but also names a column.")
            return "", "number", "", Decimal(1), False
        if part.column is None:
            raise CannotCheck("The calculation does not say which column to use.")
        column = self._column(table, part.column)
        used = [column]
        measure = qi(column.name)
        if part.combine != "none":
            if part.other_column is None or part.function == "count_distinct":
                raise CannotCheck("The calculation is incomplete.")
            used.append(self._column(table, part.other_column))
            measure += f" {'-' if part.combine == 'minus' else '*'} {qi(used[1].name)}"
        elif part.other_column is not None:
            doubts.append("The calculation names a second column but does not use it.")
        for c in used:
            if c.unreadable:
                doubts.append(
                    f"{c.unreadable} value{'s' if c.unreadable > 1 else ''} in “{c.name}” "
                    "could not be read."
                )
        if part.function == "count_distinct":
            return measure, "number", "", Decimal(1), False
        for c in used:
            if c.kind != "number":
                raise CannotCheck(f"“{c.name}” does not hold numbers.")
        if part.combine == "times":
            width = sum(c.whole_digits + c.decimals for c in used)
            if width > 38:
                raise CannotCheck("The numbers are too long to multiply exactly.")
        kinds = [self._kind(table, c, doubts) for c in used]
        money = [k for k in kinds if k[0] == "money"]
        if part.combine == "minus" and (kinds[0][0] != kinds[1][0] or kinds[0][2] != kinds[1][2]):
            raise CannotCheck(
                f"The calculation takes “{used[1].name}” from “{used[0].name}”, and only one of them "
                f"is known to hold money. {SAY_MONEY}"
                if len({kinds[0][0], kinds[1][0]} & {"money"}) == 1 and kinds[0][0] != kinds[1][0]
                else "The calculation subtracts two different kinds of value."
            )
        if part.combine == "times" and len(money) == 2:
            raise CannotCheck("The calculation multiplies two amounts of money.")
        if len(money) == 2 and money[0][1] != money[1][1]:
            raise CannotCheck("The calculation subtracts amounts in different currencies.")
        if part.combine == "times":
            scale = kinds[0][2] * kinds[1][2]
            dimension: Dimension = "money" if money else "number"
        else:
            scale, dimension = kinds[0][2], kinds[0][0]
        currency = money[0][1] if money else ""
        return (
            f"({measure})" if part.combine != "none" else measure,
            dimension,
            currency,
            scale,
            any(k[3] for k in kinds),
        )

    def _kind(
        self, table: Table, column: Column, doubts: list[str]
    ) -> tuple[Dimension, str, Decimal, bool]:
        """What a column holds, its currency, its scale and whether the scale is a guess."""
        if column.percent:
            return "percent", "", Decimal(1), False
        if column.header_percent:
            if abs(Decimal(column.largest or 0)) <= 1 and abs(Decimal(column.smallest or 0)) <= 1:
                doubts.append(f"“{column.name}” could hold percentages or fractions.")
                return "percent", "", Decimal(1), False
            return "percent", "", Decimal("0.01"), False
        money = self.money(table, column)
        if money is None:
            return "number", "", Decimal(1), False
        return "money", money.currency, money.scale or Decimal(1), money.scale is None

    def _one_currency(self, table: Table, where: str, params: list[Any], doubts: list[str]) -> str:
        column = qi(table.currency_column)
        found = [
            row[0]
            for row in self.store.rows(
                f"SELECT DISTINCT {column} FROM {qi(table.name)} WHERE {where} LIMIT 5",  # noqa: S608
                params,
            )
        ]
        codes = {currency_code(x) for x in found if x is not None}
        if len(codes) > 1:
            raise CannotCheck(
                "The matching rows hold more than one currency, so they are not added together."
            )
        if None in found:
            doubts.append("Some matching rows do not say their currency.")
        return next(iter(codes), "")

    def _aggregate(
        self, part: Part, source: str, measure: str, where: str, params: list[Any], filled: int
    ) -> Decimal:
        base = f"FROM {source} WHERE {where}"
        if part.function == "count_rows":
            return Decimal(self.store.rows(f"SELECT count(*) {base}", params)[0][0])
        if part.function == "count_distinct":
            return Decimal(
                self.store.rows(f"SELECT count(DISTINCT {measure}) {base}", params)[0][0]
            )
        if part.function == "median":
            # DuckDB's median of 1.00 and 1.01 is 1.00, so the middle values are fetched
            middle = self.store.rows(
                f"SELECT {measure} AS m {base} AND {measure} IS NOT NULL "
                f"ORDER BY m LIMIT {2 - filled % 2} OFFSET {(filled - 1) // 2}",
                params,
            )
            return exact(sum((exact(row[0]) for row in middle), Decimal(0)) / len(middle))
        function = "sum" if part.function == "avg" else part.function
        total = exact(self.store.rows(f"SELECT {function}({measure}) {base}", params)[0][0])
        if part.function == "avg":  # DuckDB's avg() of exact numbers is a float
            return total / filled
        return total

    # formulas

    def compute(self, reading: Reading | Recipe) -> Result:
        formula = reading.formula
        if formula is None:
            raise CannotCheck("The calculation has no formula.")
        needed = PARTS_NEEDED[formula]
        if [p.name for p in reading.parts] != list("abcd"[:needed]):
            raise CannotCheck("The calculation does not have the parts its formula needs.")
        parts = [self.part(p) for p in reading.parts]
        doubts = [d for p in parts for d in p.doubts]
        unknown = any(p.unknown_scale for p in parts)
        with localcontext() as context:
            context.prec = PRECISION
            values = [p.value for p in parts]
            if formula == "value":
                value: Decimal = values[0]
                dimension: Literal["money", "number", "percent", "ratio"] = parts[0].dimension
                currency = parts[0].currency
            elif formula in ("difference", "change"):
                a, b = parts
                if a.dimension != b.dimension:
                    raise CannotCheck("The calculation compares two different kinds of value.")
                _same_currency(a, b)
                currency = a.currency or b.currency
                if formula == "difference":
                    value, dimension = values[0] - values[1], a.dimension
                else:
                    if values[1] <= 0:
                        raise CannotCheck(
                            "The starting value is zero or negative, so a change in percent has no "
                            "meaning."
                        )
                    value, dimension, currency = (values[0] - values[1]) / values[1], "ratio", ""
                    unknown = False
            elif formula == "ratio":
                value, dimension, currency = _ratio(parts[0], parts[1], doubts)
                unknown = unknown and dimension == "money"
            else:
                first, kind, _ = _ratio(parts[0], parts[1], doubts)
                second, other, _ = _ratio(parts[2], parts[3], doubts)
                if kind != "ratio" or other != "ratio":
                    raise CannotCheck("The calculation compares two different kinds of value.")
                value, dimension, currency, unknown = first - second, "ratio", "", False
        return Result(
            formula=formula,
            value=value,
            dimension=dimension,
            currency=currency,
            percentages=formula == "ratio_change"
            or (formula == "difference" and dimension == "percent"),
            parts=parts,
            doubts=list(dict.fromkeys(doubts)),
            unknown_scale=unknown,
        )

    def example_rows(self, part: PartValue, limit: int = 50) -> tuple[list[str], list[list[str]]]:
        """Some of the rows behind a result, for the user's own screen. Never sent anywhere."""
        table = self.tables[part.table]
        names = [ROW_NUMBER, *[c.name for c in table.columns]]
        rows = self.store.rows(
            f"SELECT {', '.join(qi(n) for n in names)} FROM {qi(table.name)} "  # noqa: S608
            f"WHERE {part.where} ORDER BY {qi(ROW_NUMBER)} LIMIT {int(limit)}",
            list(part.params),
        )
        return names, [["" if v is None else str(v) for v in row] for row in rows]


def exact(value: object) -> Decimal:
    """DuckDB returns Decimal for exact columns. A float here would be a bug, so refuse it."""
    if isinstance(value, bool) or not isinstance(value, Decimal | int):
        raise CannotCheck("The calculation did not give an exact number.")
    return Decimal(value)


def _same_currency(a: PartValue, b: PartValue) -> None:
    if (
        a.dimension == b.dimension == "money"
        and a.currency
        and b.currency
        and a.currency != b.currency
    ):
        raise CannotCheck("The calculation mixes two currencies.")


def _ratio(
    a: PartValue, b: PartValue, doubts: list[str]
) -> tuple[Decimal, Literal["money", "ratio"], str]:
    if b.value == 0:
        raise CannotCheck("The calculation divides by zero.")
    if a.dimension == "money" and b.dimension == "number":
        return a.value / b.value, "money", a.currency  # an average, such as revenue per unit
    if a.dimension != b.dimension:
        raise CannotCheck("The calculation divides two values that do not belong together.")
    _same_currency(a, b)
    if a.unknown_scale and a.table != b.table:
        doubts.append("The two tables may not use the same scale for amounts.")
    return a.value / b.value, "ratio", ""


def _written_sql(shown: str, source: str, where: str, params: list[Any]) -> str:
    """The query with its values written in, to show it. Quoted names may contain a "?", so
    only the placeholders outside quotes are replaced."""
    out: list[str] = []
    values = iter(params)
    quoted = False
    for ch in where:
        if ch == '"':
            quoted = not quoted
        out.append(ql(next(values)) if ch == "?" and not quoted else ch)
    condition = "".join(out)
    tail = "" if condition == "true" else f"\nWHERE {condition}"
    return f"SELECT {shown}\nFROM {source}{tail}"
