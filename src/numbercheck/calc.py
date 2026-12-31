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
from .numerals import currency_code, same_currency
from .periods import Period, read_period
from .recipe import (
    MOST_FILTERS,
    MOST_VALUES,
    PARTS_NEEDED,
    Filter,
    Formula,
    Part,
    Reading,
    Recipe,
    Ref,
    one_line,
    parse_period,
)
from .setup_file import SCALES, Setup
from .store import ROW_NUMBER, Store, qi, ql

Dimension = Literal["money", "number", "percent"]
PRECISION = 60
MOST_ALTERNATIVES = 16

_AMOUNT_NAME = re.compile(
    r"amount|sales|revenue|turnover|cost|price|value|profit|budget|spend|expen[sd]|\bfees?\b|"
    r"\btax|\bgst\b|\bvat\b|income|earning|salar|wage|payment|\bpaid\b|balance|debit|credit|"
    r"\bgross\b|\bnet\b|\bmrr\b|\barr\b|\bgmv\b|\bcogs\b|opex|capex|billing|invoiced|"
    r"payable|receivable|\bactuals?\b|forecast|loan|deposit|charge|premium|\brent(?:al)?s?\b|"
    r"commission|takings|proceeds|tariff|funding|grant|donation|refund|bonus|payroll|spent|"
    r"royalt|subsid",
    re.IGNORECASE,
)
# "unit sales" counts units, but "unit price" and "price per unit" are amounts
_QUANTITY = (
    r"(?<!dis)(?<!ac)count|\bqty\b|quantity|\bunits\b|pct|percent|%|ratio|number|\bno\b|\bid\b|days|"
    r"hours|(?<!per )\bunit\b(?! (?:price|cost|value|charge|fee|revenue|profit))"
)
_NOT_AMOUNT_NAME = re.compile(rf"{_QUANTITY}|\brate\b", re.IGNORECASE)
# what may be added up over several currencies without a doubt
_QUANTITY_NAME = re.compile(
    rf"{_QUANTITY}|weight|distance|volume|\bkgs?\b|\bkm\b|\btonnes?\b|pieces|\bpcs\b|pallets|nights|"
    r"guests|visit|people|\bstaff\b|seats|\bstock\b|score|rating|\bage\b|customers|orders|invoices|"
    r"tickets|sessions|users|employees|shipments|transactions|bookings|rooms|items|calls|year|month|"
    r"week|priority|level|rank|grade",
    re.IGNORECASE,
)
_PER_UNIT_NAME = re.compile(r"\bunit\b", re.IGNORECASE)
_PERCENT_NAME = re.compile(r"%|\b(?:pct|percent(?:age)?)\b", re.IGNORECASE)

# Text with every run of white space as one space, without invisible characters, in small letters
_FOLDED = (
    r"lower(trim(regexp_replace(regexp_replace(nfc_normalize({}), '\p{{Cf}}', '', 'g'), "
    r"'[\s\p{{Z}}\p{{Cc}}]+', ' ', 'g')))"
)


SAY_MONEY = "If they are amounts, say so in the setup file, under amounts and columns."


class CannotCheck(NumberCheckError):
    """The figure can't be checked. The message says why."""


class Money(NamedTuple):
    currency: str  # empty when it is not known
    scale: Decimal | None  # None when it is not known


class Way(NamedTuple):
    """Something in doubt that can be taken the other way, to see whether a figure fits then."""

    kind: Literal["total", "blank", "above", "spelling", "distinct", "percent", "scale"]
    table: str
    column: str = ""
    scale: Decimal = Decimal(1)


_ROW_WAYS = ("total", "blank", "spelling")
Amount = Literal["no", "perhaps", "yes"]
_AMOUNTS = ("no", "perhaps", "yes")


class _Notes:
    """What is uncertain about a result, collected while it is worked out."""

    def __init__(self, doubts: list[str]) -> None:
        self.doubts = list(doubts)
        self.ways: dict[Way, str] = {}  # with words that complete "It matches …"

    def doubt(self, text: str) -> None:
        if text not in self.doubts:
            self.doubts.append(text)


class _Condition(NamedTuple):
    sql: str
    params: list[Any]
    column: str
    leaves_out: bool = False  # "is not": a row in doubt is counted; otherwise it is left out
    variant: str = "false"  # true for rows that miss the wanted value only by their spelling
    variant_params: list[str] = []  # noqa: RUF012 - never changed
    amount: Amount = "no"  # it compares amounts of money, which works in one currency only
    currency: str = ""  # of the limit


class _Measure(NamedTuple):
    sql: str
    dimension: Dimension = "number"
    currency: str = ""
    scale: Decimal = Decimal(1)
    unknown_scale: bool = False
    perhaps_money: str = ""  # a column of which nothing says that it is money, or that it isn't
    mixed: str = ""  # a column whose cell formats show more than one currency


class PartValue(BaseModel):
    name: str
    value: Decimal  # money in single currency units, percentages as fractions
    rows: int
    dimension: Dimension
    currency: str = ""
    paid_in: str = ""  # what its rows give as their currency, also when it isn't a known one
    doubts: list[str] = []
    ways: list[tuple[Way, str]] = []
    unknown_scale: bool = False
    sql: str  # with the values written in, for showing
    where: str  # the same condition with placeholders, for listing rows
    params: list[str | Decimal | dt.date | list[int]] = []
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


def _words(name: str) -> str:
    return re.sub(r"(?<=[a-z])(?=[A-Z])|_", " ", name)


def amount_name(name: str) -> bool:
    words = _words(name)
    return bool(_AMOUNT_NAME.search(words)) and not _NOT_AMOUNT_NAME.search(words)


class Calculator:
    def __init__(
        self,
        store: Store,
        tables: dict[str, Table],
        figures: dict[str, Figure],
        setup: Setup,
        ways: frozenset[Way] = frozenset(),
    ) -> None:
        self.store = store
        self.tables = tables
        self.figures = figures
        self.setup = setup
        self.ways = ways  # what is taken the other way here
        self._cache: dict[str, PartValue | CannotCheck] = {}
        self._asked: dict[str, list[tuple[Any, ...]]] = {}
        self._others: dict[frozenset[Way], Calculator] = {}

    def alternatives(self, reading: Reading | Recipe) -> list[tuple[Result, str]]:
        """The results if what is in doubt is taken the other way, each with words that complete
        "It matches …", such as "without the row that looks like a total"."""
        try:
            main = self.compute(reading)
        except CannotCheck:
            return []
        ways = {way: words for part in main.parts for way, words in part.ways}
        tries = [(frozenset([way]), words) for way, words in ways.items()]
        rows = frozenset(way for way in ways if way.kind in _ROW_WAYS)
        if len(rows) > 1:
            tries.insert(0, (rows, "if all the rows in doubt are treated the other way"))
        out = []
        for chosen, words in tries[:MOST_ALTERNATIVES]:
            try:
                result = self._other(chosen).compute(reading)
            except CannotCheck:
                continue
            if (result.value, result.dimension) != (main.value, main.dimension):
                out.append((result, words))
        return out

    def _other(self, ways: frozenset[Way]) -> Calculator:
        if ways not in self._others:
            other = Calculator(self.store, self.tables, self.figures, self.setup, ways)
            other._asked = self._asked
            self._others[ways] = other
        return self._others[ways]

    def _ask(self, sql: str, params: list[Any]) -> list[tuple[Any, ...]]:
        """The rows of a query. The same question is asked only once."""
        if any(isinstance(x, list) for x in params):  # row numbers, perhaps very many
            return self.store.rows(sql, params)
        key = f"{sql}\n{params!r}"
        if key not in self._asked:
            self._asked[key] = self.store.rows(sql, params)
        return self._asked[key]

    # what a column holds

    def money(self, table: Table, column: Column) -> Money | None:
        """The currency and scale of an amount column, or None when it is not an amount."""
        amounts = self.setup.amounts
        own = amounts.of(column.name)
        default = table.currency or amounts.currency or ""
        default_scale = table.scale or (SCALES[amounts.scale] if amounts.scale else None)
        mixed = len(column.currencies) > 1
        named = amount_name(column.name)
        # "(m)" means million behind an amount and metres behind a length
        letter = column.letter_scale and not (named or column.currency or column.currencies)
        scale = None if letter else column.scale
        if own is not None:
            return Money(
                own.currency or ("" if mixed else column.currency or default),
                SCALES[own.scale] if own.scale else scale or default_scale,
            )
        if named and default_scale not in (None, 1) and _PER_UNIT_NAME.search(_words(column.name)):
            named = False  # a price per unit is hardly in lakhs because the sales are
        if named or column.currency or column.currencies or scale is not None:
            if column.percent or column.header_percent:
                return None
            if table.currency_column:
                default = ""
            return Money(
                "" if mixed else column.currency or default,
                scale if scale is not None else default_scale,
            )
        return None

    def _says_percent(self, column: Column) -> bool:
        if column.percent or column.header_percent:
            return True
        known = self.setup.amounts.of(column.name) or column.currency or column.scale
        return not known and bool(_PERCENT_NAME.search(_words(column.name)))

    def _scale(self, table: Table, column: Column, money: Money, notes: _Notes) -> Decimal:
        """The scale of an amount column. When it is not known, the others are worth a try."""
        if money.scale is not None:
            return money.scale
        out = Decimal(1)
        for name, scale in SCALES.items():
            if scale != 1:
                way = Way("scale", table.name, scale=scale)
                notes.ways.setdefault(way, f"if the amounts in “{column.name}” are in {name}")
                if way in self.ways:
                    out = scale
        return out

    def _percent_unit(
        self, table: Table, column: Column, notes: _Notes, share: Decimal | None = None
    ) -> Decimal:
        """What 1 in a column of percentages means: 1 where 0.15 stands for 15%, and 0.01 where
        15 does. Only cells written with a % sign say it for certain. `share` is a value the
        column is compared with: it belongs among the column's own values."""
        if column.percent:
            return Decimal(1)
        low, high = Decimal(column.smallest or 0), Decimal(column.largest or 0)
        fractions = low >= -1 and high <= 1
        unclear = fractions
        if share is not None and high <= 3:  # 1.1 can be 110%, but 30 is hardly 3,000%
            fits, fits_as_percent = low <= share <= high, low <= share * 100 <= high
            if fits != fits_as_percent:
                fractions = fits
                unclear = unclear or fits
        if unclear:
            notes.doubt(f"“{column.name}” could hold percentages or fractions.")
        elif not self._says_percent(column):
            notes.doubt(f"The data does not say that “{column.name}” holds percentages.")
        else:
            return Decimal("0.01")
        way = Way("percent", table.name, column.name)
        one, other = "fractions", "percentages"
        notes.ways[way] = f"if “{column.name}” holds " + (
            f"{other}, not {one}" if fractions else f"{one}, not {other}"
        )
        return Decimal(1) if fractions != (way in self.ways) else Decimal("0.01")

    # filters

    def _column(self, table: Table, name: str) -> Column:
        column = table.column(name)
        if column is None:
            raise CannotCheck(f"The calculation uses a column the data does not have: “{name}”.")
        return column

    def _limit(
        self, value: str | Ref, table: Table, column: Column, notes: _Notes
    ) -> tuple[Decimal, Amount, str]:
        """A value to compare a column of numbers with, in the column's own unit. Also whether
        it is an amount of money, and in which currency."""
        if isinstance(value, Ref):
            figure = self.figures.get(value.ref)
            if figure is None:
                raise CannotCheck("The calculation points at a number that is not in the report.")
            if figure.number is None or figure.value is None:
                raise CannotCheck(figure.problem or f"The limit {figure.text} could not be read.")
            if figure.claim in ("change", "times"):
                raise CannotCheck(f"The calculation uses “{figure.text}” as a limit.")
            for doubt in figure.doubts:
                notes.doubt(doubt)
            if figure.hedge == "about":
                notes.doubt(f"The limit {figure.text} is not exact: “{figure.hedge_word}”.")
            shown, number, currency = figure.text, figure.number, figure.currency
            part = {"percent": 100, "points": 100, "bps": 10_000}.get(figure.unit)
            share = part is not None or figure.kind == "fraction" or figure.claim == "share"
            if part:
                number = figure.value / part
        else:
            read = read_cell_number(value, "western")
            if read is None:
                raise CannotCheck(f"“{value}” is not a number, but “{column.name}” holds numbers.")
            (number, currency, share), shown = read, value
        if number == 0:  # nothing is above or below zero only in one unit
            return number, "no", ""
        if share or self._says_percent(column):
            if currency:
                raise CannotCheck(f"“{column.name}” holds percentages, and {shown} is an amount.")
            if not share:
                notes.doubt(f"“{column.name}” holds percentages, but the limit {shown} has no %.")
                number /= 100
            return number / self._percent_unit(table, column, notes, number), "no", ""
        money = self.money(table, column)
        if money is None:
            if currency:
                notes.doubt(f"The data does not show that “{column.name}” is money. {SAY_MONEY}")
            if currency:
                return number, "yes", currency
            return number, _perhaps_money(column) if isinstance(value, Ref) else "no", ""
        if isinstance(value, str) and not currency:
            return number, "yes", ""  # written as the column writes it, for example in setup.yaml
        if money.scale is None:
            notes.doubt(
                f"The data does not say whether “{column.name}” is in single units or thousands or "
                f"more, so the limit {shown} may not fit."
            )
        if len(column.currencies) > 1 and not money.currency and not table.currency_column:
            raise CannotCheck(
                f"“{column.name}” holds more than one currency, so the limit {shown} does not fit "
                "all of it."
            )
        if not table.currency_column:
            self._same_as_limit(money.currency, currency, notes)
        return number / self._scale(table, column, money, notes), "yes", currency

    def _same_as_limit(self, currency: str, limit: str, notes: _Notes) -> None:
        if limit and not currency:
            notes.doubt("The data does not say its currency.")
        elif limit and not same_currency(currency, limit):
            raise CannotCheck(f"The amounts are in {currency}, but the limit is in {limit}.")

    def _condition(self, table: Table, f: Filter, notes: _Notes) -> _Condition:
        """SQL for one filter, and SQL for the rows whose place in it is uncertain."""
        column = self._column(table, f.column)
        name = qi(column.name)
        if not f.values or (f.op not in ("in", "=", "!=") and len(f.values) != 1):
            raise CannotCheck(f"The calculation gives no usable value for “{f.column}”.")
        if len(f.values) > MOST_VALUES:
            raise CannotCheck(
                f"The condition on “{column.name}” has {len(f.values)} values. The limit is "
                f"{MOST_VALUES}."
            )
        if column.date_order_needed:
            raise CannotCheck(
                f"The dates in “{column.name}” could be day-first or month-first. "
                "Say which, and this can be checked."
            )
        _column_doubts(column, notes)
        leaves_out = f.op == "!="

        if column.kind == "date":
            clauses: list[str] = []
            params: list[Any] = []
            for value in f.values:
                if isinstance(value, Ref):
                    raise CannotCheck("The calculation compares a date with a number.")
                period = self._period(value)
                if f.op in ("=", "in", "!="):
                    clauses.append(f"{name} BETWEEN ? AND ?")
                    params += [period.first, period.last]
                else:
                    clauses.append(f"{name} {f.op} ?")
                    params.append(period.first if f.op in (">=", "<") else period.last)
            sql = f"({' OR '.join(clauses)})"
            if leaves_out:  # an empty cell is not in the period
                sql = f"({name} IS NULL OR NOT {sql})"
            return _Condition(sql, params, column.name, leaves_out)

        if column.kind == "number":
            limits = [self._limit(value, table, column, notes) for value in f.values]
            numbers = [number for number, _, _ in limits]
            if f.op in ("=", "in"):
                sql = f"{name} IN ({', '.join('?' * len(numbers))})"
            elif f.op == "!=":
                sql = _is_not(name, len(numbers))
            else:
                sql = f"{name} {f.op} ?"
            return _Condition(
                sql, list(numbers), column.name, leaves_out,
                amount=max((amount for _, amount, _ in limits), key=_AMOUNTS.index),
                currency=next((currency for _, _, currency in limits if currency), ""),
            )  # fmt: skip

        if f.op not in ("=", "!=", "in"):
            raise CannotCheck(f"“{column.name}” holds text, so “{f.op}” does not work on it.")
        texts: list[str] = []
        for value in f.values:
            if isinstance(value, Ref):
                raise CannotCheck("The calculation compares text with a number.")
            texts.append(value)
        found = {
            row[0]
            for row in self._ask(
                f"SELECT DISTINCT {name} FROM {qi(table.name)} "  # noqa: S608 - quoted names
                f"WHERE {name} IN ({', '.join('?' * len(texts))})",
                texts,
            )
        }
        for text in texts:
            if text not in found:
                notes.doubt(f"“{text}” does not occur in “{column.name}”.")
        exact = ", ".join("?" * len(texts))
        folded = self._ask(
            f"SELECT {_FOLDED.format('x')} FROM unnest(?::VARCHAR[]) AS t(x)",  # noqa: S608
            [texts],
        )
        variant = f"({name} NOT IN ({exact}) AND {_FOLDED.format(name)} IN ({exact}))"
        sql = _is_not(name, len(texts)) if leaves_out else f"{name} IN ({exact})"
        spellings = [*texts, *(x for (x,) in folded)]
        return _Condition(sql, list(texts), column.name, leaves_out, variant, spellings)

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
        if len(part.filters) > MOST_FILTERS:
            raise CannotCheck(
                f"The calculation has {len(part.filters)} conditions. The limit is {MOST_FILTERS}."
            )
        notes = _Notes(table.doubts)

        # which rows
        conditions = [self._condition(table, f, notes) for f in part.filters]
        self._rows_in_doubt(table, conditions, notes)
        source = self._source(table)
        turned = [self._turned(table, c) for c in conditions]
        if table.total_rows:
            n = len(table.total_rows)
            way = Way("total", table.name)
            notes.ways[way] = (
                f"without the {n} rows that look like totals"
                if n > 1
                else "without the row that looks like a total"
            )
            if way in self.ways:
                kept = f"{qi(ROW_NUMBER)} NOT IN (SELECT unnest(?::BIGINT[]))"
                turned.append((kept, [table.total_rows]))
        where = " AND ".join(sql for sql, _ in turned) or "true"
        params = [x for _, given in turned for x in given]

        # what is measured
        what = self._measure(table, part, notes)
        measure, dimension, currency = what.sql, what.dimension, what.currency
        counted = f"count({measure})" if measure else "count(*)"
        rows, filled = self._ask(
            f"SELECT count(*), {counted} FROM {source} WHERE {where}",  # noqa: S608
            params,
        )[0]
        if rows == 0:
            raise CannotCheck("No rows in the data match this.")
        if part.function not in ("count_rows", "count_distinct") and filled == 0:
            raise CannotCheck("The matching rows have no values to calculate with.")
        if filled < rows and part.function != "count_rows":
            n = rows - filled
            notes.doubt(
                f"{n} of the {rows} matching rows {'have' if n > 1 else 'has'} no readable value "
                f"in “{part.column}”."
            )
        self._limits_in_one_currency(table, conditions, notes)
        paid_in = ""
        if table.currency_column and (dimension == "money" or what.perhaps_money):
            paid_in = self._one_currency(table, what, where, params, notes)
            if dimension == "money":
                currency = currency_code(paid_in)
        elif what.mixed and rows > 1:
            raise CannotCheck(
                f"The cells of “{what.mixed}” show more than one currency, so they are not added "
                "together."
            )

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
                folded = self._ask(
                    f"SELECT count(DISTINCT {_FOLDED.format(measure)}) FROM {source} WHERE {where}",  # noqa: S608
                    params,
                )[0][0]
                if folded != value:
                    notes.doubt(
                        f"Some values in “{column.name}” differ only by capitals or spaces."
                    )
                    way = Way("distinct", table.name, column.name)
                    notes.ways[way] = (
                        f"if values in “{column.name}” that differ only by capitals or spaces "
                        "count as one"
                    )
                    if way in self.ways:
                        value = Decimal(folded)
        return PartValue(
            name=part.name,
            value=value * what.scale,
            rows=rows,
            dimension=dimension,
            currency=currency,
            paid_in=paid_in,
            doubts=notes.doubts,
            ways=list(notes.ways.items()),
            unknown_scale=what.unknown_scale,
            sql=_written_sql(shown, source, where, params),
            where=where,
            params=params,
            table=table.name,
        )

    def _rows_in_doubt(self, table: Table, conditions: list[_Condition], notes: _Notes) -> None:
        """Doubts for the rows that an empty cell or another spelling puts in or out. A row
        matters unless some condition leaves it out for certain."""
        if not conditions:
            return
        counts, possible = [], []
        counted: list[Any] = []
        params: list[Any] = []
        for c in conditions:
            blank = f"{qi(c.column)} IS NULL"
            counts += [f"count(*) FILTER ({blank})", f"count(*) FILTER ({c.variant})"]
            counted += c.variant_params
            possible.append(f"({c.sql} OR {blank} OR {c.variant})")
            params += [*c.params, *c.variant_params]
        found = self._ask(
            f"SELECT {', '.join(counts)} FROM {qi(table.name)} WHERE {' AND '.join(possible)}",  # noqa: S608 - quoted names
            [*counted, *params],
        )[0]
        for c, blank, variant in zip(conditions, found[::2], found[1::2], strict=True):
            treated = "are left out" if c.leaves_out else "are counted"
            if blank:
                notes.doubt(
                    f"{blank} row{'s that matter have' if blank > 1 else ' that matters has'} "
                    f"no value in “{c.column}”."
                )
                way = Way("blank", table.name, c.column)
                notes.ways[way] = f"if rows with no value in “{c.column}” {treated}"
                if self._column(table, c.column).kind != "number":  # merged cells, for example
                    way = Way("above", table.name, c.column)
                    notes.ways[way] = f"if an empty cell in “{c.column}” means the value above it"
            if variant:
                other = f"from the wanted value in “{c.column}” only by capitals or spaces"
                notes.doubt(f"{variant} row{'s differ' if variant > 1 else ' differs'} {other}.")
                way = Way("spelling", table.name, c.column)
                notes.ways[way] = f"if rows that differ {other} {treated}"

    def _turned(self, table: Table, c: _Condition) -> tuple[str, list[Any]]:
        """A condition, with the rows in doubt treated the other way where that is asked for."""
        sql, params = c.sql, list(c.params)
        doubtful: tuple[tuple[Way, str, list[Any]], ...] = (
            (Way("blank", table.name, c.column), f"{qi(c.column)} IS NULL", []),
            (Way("spelling", table.name, c.column), c.variant, c.variant_params),
        )
        for way, rows, more in doubtful:
            if way in self.ways:
                sql = f"({sql} {'AND NOT' if c.leaves_out else 'OR'} coalesce({rows}, false))"
                params += more
        return sql, params

    def _source(self, table: Table) -> str:
        """The table, with empty cells filled from above where that is asked for."""
        filled = [
            f"last_value({qi(w.column)} IGNORE NULLS) OVER (ORDER BY {qi(ROW_NUMBER)}) "
            f"AS {qi(w.column)}"
            for w in sorted(self.ways)
            if w.kind == "above" and w.table == table.name
        ]
        name = qi(table.name)
        return f"(SELECT * REPLACE ({', '.join(filled)}) FROM {name})" if filled else name  # noqa: S608

    def _measure(self, table: Table, part: Part, notes: _Notes) -> _Measure:
        if part.function == "count_rows":
            if part.column is not None:
                notes.doubt("The calculation counts rows but also names a column.")
            return _Measure("")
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
            notes.doubt("The calculation names a second column but does not use it.")
        for c in used:
            _column_doubts(c, notes)
        if part.function == "count_distinct":
            return _Measure(measure)
        for c in used:
            if c.kind != "number":
                raise CannotCheck(f"“{c.name}” does not hold numbers.")
        if part.combine == "times":
            width = sum(c.whole_digits + c.decimals for c in used)
            if width > 38:
                raise CannotCheck("The numbers are too long to multiply exactly.")
        kinds = [self._kind(table, c, notes) for c in used]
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
        if len(money) == 2 and not same_currency(money[0][1], money[1][1]):
            raise CannotCheck("The calculation subtracts amounts in different currencies.")
        if part.combine == "times":
            scale = kinds[0][2] * kinds[1][2]
            dimension: Dimension = "money" if money else "number"
        else:
            scale, dimension = kinds[0][2], kinds[0][0]
        currency = money[0][1] if money else ""
        return _Measure(
            sql=f"({measure})" if part.combine != "none" else measure,
            dimension=dimension,
            currency=currency,
            scale=scale,
            unknown_scale=any(k[3] for k in kinds),
            perhaps_money=next(
                (
                    c.name
                    for k, c in zip(kinds, used, strict=True)
                    if k[0] == "number" and _perhaps_money(c) == "perhaps"
                ),
                "",
            ),
            mixed=next((c.name for c in used if len(c.currencies) > 1 and not currency), ""),
        )

    def _kind(
        self, table: Table, column: Column, notes: _Notes
    ) -> tuple[Dimension, str, Decimal, bool]:
        """What a column holds, its currency, its scale and whether the scale is a guess."""
        if self._says_percent(column):
            return "percent", "", self._percent_unit(table, column, notes), False
        money = self.money(table, column)
        if money is not None:
            scale = self._scale(table, column, money, notes)
            return "money", money.currency, scale, money.scale is None
        if column.decimals and Decimal(column.smallest) >= -1 and Decimal(column.largest) <= 1:
            way = Way("percent", table.name, column.name)
            notes.ways[way] = f"if “{column.name}” holds fractions, so that 0.15 means 15%"
            if way in self.ways:
                return "percent", "", Decimal(1), False
        return "number", "", Decimal(1), False

    def _currencies(self, table: Table, where: str, params: list[Any]) -> list[str]:
        """What the matching rows give as their currency. A code that is not known, and an empty
        cell, each count as a currency of their own."""
        folded = _FOLDED.format(qi(table.currency_column))
        found = self._ask(
            f"SELECT DISTINCT {folded} AS c FROM {self._source(table)} WHERE {where} "  # noqa: S608
            "ORDER BY c NULLS LAST LIMIT 100",
            params,
        )
        names = [
            "none given" if x is None else currency_code(x) or f"“{one_line(x, 20)}”"
            for (x,) in found
        ]
        return list(dict.fromkeys(names))

    def _one_currency(
        self, table: Table, what: _Measure, where: str, params: list[Any], notes: _Notes
    ) -> str:
        found = self._currencies(table, where, params)
        if len(found) > 1:
            listed = ", ".join(found[:5])
            if what.dimension == "money":
                raise CannotCheck(
                    f"The matching rows hold more than one currency ({listed}), so they are not "
                    "added together."
                )
            notes.doubt(
                f"The matching rows hold more than one currency ({listed}), and the data does not "
                f"say whether “{what.perhaps_money}” is money."
            )
            return ""
        if found == ["none given"]:
            notes.doubt("The matching rows do not say their currency.")
        return found[0] if found else ""

    def _limits_in_one_currency(
        self, table: Table, conditions: list[_Condition], notes: _Notes
    ) -> None:
        """A limit such as "below ₹1 lakh" means something only for rows in that currency."""
        limits = [c for c in conditions if c.amount != "no"]
        if not limits or not table.currency_column:
            return
        others = [self._turned(table, c) for c in conditions if c not in limits]
        found = self._currencies(
            table,
            " AND ".join(sql for sql, _ in others) or "true",
            [x for _, given in others for x in given],
        )
        if len(found) > 1:
            text = (
                f"The rows hold more than one currency ({', '.join(found[:5])}), so one limit in "
                "money does not fit them all."
            )
            if all(c.amount == "perhaps" for c in limits):
                notes.doubt(text)
                return
            raise CannotCheck(text)
        for c in limits:
            self._same_as_limit(currency_code(found[0]) if found else "", c.currency, notes)

    def _aggregate(
        self, part: Part, source: str, measure: str, where: str, params: list[Any], filled: int
    ) -> Decimal:
        base = f"FROM {source} WHERE {where}"
        if part.function == "count_rows":
            return Decimal(self._ask(f"SELECT count(*) {base}", params)[0][0])
        if part.function == "count_distinct":
            return Decimal(self._ask(f"SELECT count(DISTINCT {measure}) {base}", params)[0][0])
        if part.function == "median":
            # DuckDB's median of 1.00 and 1.01 is 1.00, so the middle values are fetched
            middle = self._ask(
                f"SELECT {measure} AS m {base} AND {measure} IS NOT NULL "
                f"ORDER BY m LIMIT {2 - filled % 2} OFFSET {(filled - 1) // 2}",
                params,
            )
            return exact(sum((exact(row[0]) for row in middle), Decimal(0)) / len(middle))
        function = "sum" if part.function == "avg" else part.function
        total = exact(self._ask(f"SELECT {function}({measure}) {base}", params)[0][0])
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
                _same_currency(a, b, doubts)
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
                    _same_scale(a, b, doubts)
            elif formula == "ratio":
                value, dimension, currency = _ratio(parts[0], parts[1], doubts)
                if dimension == "ratio":  # a wrong scale of a makes the share as much too small
                    unknown = not _same_scale(parts[0], parts[1], doubts) and parts[0].unknown_scale
            else:
                first, kind, _ = _ratio(parts[0], parts[1], doubts)
                second, other, _ = _ratio(parts[2], parts[3], doubts)
                for a, b in (parts[:2], parts[2:]):
                    _same_scale(a, b, doubts)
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


def _is_not(name: str, values: int) -> str:
    """Keeps blank rows, which a plain <> or NOT IN would drop without a word."""
    if values == 1:
        return f"({name} IS DISTINCT FROM ?)"
    return f"({name} IS NULL OR {name} NOT IN ({', '.join('?' * values)}))"


def _perhaps_money(column: Column) -> Amount:
    return "no" if _QUANTITY_NAME.search(_words(column.name)) else "perhaps"


def _column_doubts(column: Column, notes: _Notes) -> None:
    if column.unreadable:
        notes.doubt(
            f"{column.unreadable} value{'s' if column.unreadable > 1 else ''} in "
            f"“{column.name}” could not be read."
        )
    for doubt in column.doubts:
        notes.doubt(doubt)


def _same_currency(a: PartValue, b: PartValue, doubts: list[str]) -> None:
    one, other = a.paid_in or a.currency, b.paid_in or b.currency
    if one and other and not same_currency(one, other):
        if a.dimension == b.dimension == "money":
            raise CannotCheck("The calculation mixes two currencies.")
        doubts.append(f"The two values may be in different currencies ({one} and {other}).")
    elif bool(one) != bool(other) and a.dimension == b.dimension == "money":
        doubts.append("Only one of the two amounts says its currency.")


def _same_scale(a: PartValue, b: PartValue, doubts: list[str]) -> bool:
    """Whether a missing scale cancels out. It does when both amounts come from one table that
    says nothing about either."""
    if a.unknown_scale == b.unknown_scale and (not a.unknown_scale or a.table == b.table):
        return True
    doubts.append("The data does not say that both amounts are in the same scale, such as lakhs.")
    return False


def _ratio(
    a: PartValue, b: PartValue, doubts: list[str]
) -> tuple[Decimal, Literal["money", "ratio"], str]:
    if b.value == 0:
        raise CannotCheck("The calculation divides by zero.")
    if a.dimension == "money" and b.dimension == "number":
        return a.value / b.value, "money", a.currency  # an average, such as revenue per unit
    if a.dimension != b.dimension:
        raise CannotCheck("The calculation divides two values that do not belong together.")
    _same_currency(a, b, doubts)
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
