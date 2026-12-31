"""The engine: one place where files, recipes and rules come together.

`open_check` reads the files and finds the numbers. `evaluate` takes the recipes and decides
every verdict. The command line, the web app and the MCP server only call these.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from decimal import Decimal, localcontext
from pathlib import PurePath
from typing import Literal

from pydantic import BaseModel

from . import limits
from .calc import PRECISION, SAY_MONEY, Calculator, CannotCheck, Result
from .causes import likely_cause
from .data_model import DataFile, Table
from .document import Report
from .errors import FileRefused, NumberCheckError
from .explain import amount, corrected, grouped, precise, reading_text, result_text, with_unit
from .finder import Figure, Findings
from .inside import check_totals, contradictions
from .judge import (
    ALL_ARROWS,
    POSITIVE_LOSS,
    Outcome,
    Place,
    Way,
    below_zero,
    beside,
    compare,
    compare_range,
    denied,
    holds_losses,
    in_printed_unit,
    is_loss_word,
    mentions,
    names_loss,
    which_way,
)
from .numerals import SCALE_LABELS, same_currency
from .recipe import Direction, Reading, Recipe, Ref, one_line
from .setup_file import Setup
from .store import Store
from .worker import read_data, read_figures

Verdict = Literal["correct", "wrong", "check", "unchecked", "limit", "not_a_figure"]
SecondRead = Literal["same", "different", "unsure", "missing"]
LABELS: dict[Verdict, str] = {
    "correct": "Correct",
    "wrong": "Wrong",
    "check": "Check the meaning",
    "unchecked": "Can't be checked",
    "limit": "Used as a limit",
    "not_a_figure": "Not a figure",
}
NO_ANSWER = "Claude didn't answer for this number."


class Question(BaseModel):
    """A fact that has to be known and is not in the files."""

    id: Literal["fiscal_year_starts", "currency", "scale", "dates"]
    text: str
    option: str  # how to answer on the command line


class OtherReading(BaseModel):
    why: str
    explanation: str
    recalculated: str
    matches: bool


class FigureResult(BaseModel):
    id: str
    verdict: Verdict
    text: str  # as printed, with the unit its table gives
    sentence: str = ""  # where it stands: the sentence, or the row and the column of its table
    headline: str
    reasons: list[str] = []  # why it is not Correct
    recalculated: str = ""
    corrected: str = ""  # the recalculated figure with the printed digits and unit
    right: str = ""  # the right figure with its unit, for reading it on its own
    fix: str = ""  # what belongs in this place of the report, ready to copy
    explanation: str = ""
    cause: str = ""
    notes: list[str] = []
    value: Decimal | None = None  # recalculated, in single units; shares as fractions
    rows: int = 0
    sql: list[str] = []
    calculation: str = ""  # the explanation without results
    reading_key: str = ""
    other_readings: list[OtherReading] = []
    no_answer: bool = False
    changed_after_result: bool = False


class Summary(BaseModel):
    total: int
    correct: int = 0
    wrong: int = 0
    check: int = 0
    unchecked: int = 0
    limit: int = 0
    not_a_figure: int = 0
    changed_after_result: int = 0

    def sentence(self) -> str:
        names = {
            "correct": "correct",
            "wrong": "wrong",
            "check": "to check",
            "unchecked": "can't be checked",
            "limit": "used as a limit",
            "not_a_figure": "not a figure",
        }
        parts = [f"{getattr(self, k)} {name}" for k, name in names.items() if getattr(self, k)]
        if self.changed_after_result:
            parts.append(f"{self.changed_after_result} changed after the result was shown")
        return f"{self.total} number{'s' if self.total != 1 else ''}: " + ", ".join(
            parts or ["none"]
        )


class Check:
    """One report with its data, ready to be calculated."""

    def __init__(
        self, report: Report, findings: Findings, files: list[DataFile], setup: Setup, store: Store
    ) -> None:
        self.report = report
        self.findings = findings
        self.files = files
        self.setup = setup
        self.store = store
        self.tables: dict[str, Table] = {t.name: t for f in files for t in f.tables}
        self.figures = findings.by_id()
        self.calculator = Calculator(store, self.tables, self.figures, setup)

    def sentence(self, f: Figure) -> str:
        return self.report.text[f.sentence.start : f.sentence.end]

    def said(self, f: Figure) -> str:
        """The words that say what a figure is. In a table these are its row, its column and the
        table's first cell."""
        if f.row < 0:
            return self.sentence(f)
        corner = "".join(self.report.part(x) for x in self.report.blocks[f.block].rows[0][:1])
        return " · ".join(x for x in (f.row_label, f.column_header, corner) if x)

    def with_setup(self, setup: Setup) -> Check:
        """The same files under other agreed facts. The data is not read again, so this works
        only for facts that do not change how the files are read."""
        return Check(self.report, self.findings, self.files, setup, self.store)

    @property
    def not_read(self) -> list[str]:
        out = list(self.report.not_read)
        for f in self.files:
            out += [f"{x} ({f.name})" for x in f.not_read]
        if self.findings.unread:
            n = len(self.findings.unread)
            shown = ", ".join(x.text for x in self.findings.unread[:5])
            out.append(f"{n} piece{'s' if n > 1 else ''} of text that may be a number: {shown}")
        return out

    @property
    def notices(self) -> list[str]:
        out = [*self.report.notices, *self.findings.notices]
        for f in self.files:
            for t in f.tables:
                doubts = [*t.doubts, *(d for c in t.columns for d in c.doubts)]
                out += [f"{t.name}: {n}" for n in dict.fromkeys([*t.notices, *doubts])]
        return out

    def questions(self) -> list[Question]:
        out = []
        if self.setup.fiscal_year_starts is None and any(
            re.search(
                r"FY|fiscal|financial\s+year|\b[1-4]?Q[1-4]?\b|Q[1-4]|H[12]|[12]H", x.text, re.I
            )
            for x in self.findings.not_figures
            if x.reason in ("a period", "a year")
        ):
            out.append(
                Question(
                    id="fiscal_year_starts",
                    text="In which month does the fiscal year start?",
                    option="--fiscal-year-starts april",
                )
            )
        money = [
            (c, m)
            for t in self.tables.values()
            for c in t.columns
            if c.kind == "number" and (m := self.calculator.money(t, c)) is not None
        ]
        priced = any(f.currency for f in self.findings.figures)
        if (
            priced
            and any(not m.currency and not c.currencies for c, m in money)
            and not any(t.currency_column for t in self.tables.values())
        ):
            out.append(
                Question(
                    id="currency",
                    text="Which currency are the amounts in the data in?",
                    option="--currency INR",
                )
            )
        if any(m.scale is None for _, m in money):
            out.append(
                Question(
                    id="scale",
                    text="Are the amounts in the data in single units, thousands, lakhs, millions or crores?",
                    option="--amounts-in units",
                )
            )
        if any(c.date_order_needed for t in self.tables.values() for c in t.columns):
            names = [c.name for t in self.tables.values() for c in t.columns if c.date_order_needed]
            out.append(
                Question(
                    id="dates",
                    text=f"Are the dates in “{names[0]}” day first (31/12) or month first (12/31)?",
                    option="--dates day_first",
                )
            )
        return out

    def close(self) -> None:
        self.store.close()


def open_check(
    report: tuple[str, bytes], data: list[tuple[str, bytes]], setup: Setup | None = None
) -> Check:
    setup = setup or Setup()
    if not data:
        raise NumberCheckError("Give at least one data file, .csv or .xlsx.")
    if sum(len(content) for _, content in data) > limits.DATA_BYTES:
        raise FileRefused(f"The data files together are over {limits.DATA_BYTES // limits.MB} MB.")
    try:
        source, findings = read_figures(PurePath(report[0]).name, report[1], setup.style)
    except FileRefused as exc:
        raise FileRefused(f"{PurePath(report[0]).name}: {exc}") from exc
    if len(findings.figures) > limits.NUMBERS:
        raise NumberCheckError(
            f"This report has {len(findings.figures):,} numbers. The limit is {limits.NUMBERS:,}. "
            "Split it into parts."
        )
    store = Store()
    try:
        files = _load(store, data, setup)
        store.lock()
    except BaseException:
        store.close()
        raise
    return Check(source, findings, files, setup, store)


def _load(store: Store, data: list[tuple[str, bytes]], setup: Setup) -> list[DataFile]:
    files: list[DataFile] = []
    taken: set[str] = set()
    rows = 0
    for name, content in data:
        name = PurePath(name).name
        try:
            with read_data(name, content, setup.style, setup.dates) as file:
                for table in file.tables:
                    rows += table.rows
                    if rows > limits.ROWS:
                        raise FileRefused(
                            f"the data has more than {limits.ROWS:,} rows, the limit."
                        )
                    base = table.name
                    if base.casefold() in taken:
                        base = f"{PurePath(name).stem} {table.sheet}".strip()
                    unique, n = base, 1
                    while unique.casefold() in taken:
                        n += 1
                        unique = f"{base} {n}"
                    taken.add(unique.casefold())
                    table.name = unique
                    store.load(table)
                    table.path = ""
                files.append(file)
        except FileRefused as exc:
            raise FileRefused(f"{name}: {exc}") from exc
    return files


def reading_key(reading: Reading | Recipe) -> str:
    """The same for two calculations that are the same, whatever they are called."""
    parts = []
    for p in reading.parts:
        filters = sorted(
            json.dumps([f.column, f.op, sorted(str(v) for v in f.values)]) for f in p.filters
        )
        parts.append([p.name, p.table, p.function, p.column, p.combine, p.other_column, filters])
    content = json.dumps([reading.formula, parts])
    return hashlib.sha256(content.encode()).hexdigest()[:16]


def refs(recipe: Recipe | Reading) -> set[str]:
    return {v.ref for p in recipe.parts for f in p.filters for v in f.values if isinstance(v, Ref)}


# Deciding ---------------------------------------------------------------------------------------


class _Judged(BaseModel):
    outcome: Outcome
    result: Result
    x: Decimal
    p: Decimal
    explanation: str
    doubts: list[str]
    stated: Direction  # which way the report says it went, in words or with an arrow
    turned: bool  # x is the change of a loss, so its sign is not the one of the result


_SIGNED = ("change", "difference", "ratio_change")
MOST_DECIMALS = 30  # results are worked out with twice as many digits


def _counts_losses(reading: Reading | Recipe) -> bool:
    """Whether a loss is a positive number in this calculation: a count, or a column of losses."""
    names = [
        str(name)
        for p in reading.parts
        for name in (p.column, p.other_column, *(v for x in p.filters for v in x.values))
        if name
    ]
    return any(p.function.startswith("count") for p in reading.parts) or any(
        holds_losses(name) for name in names
    )


class _Evaluator:
    def __init__(
        self,
        check: Check,
        recipes: list[Recipe],
        second: dict[str, tuple[SecondRead, str]] | None,
        doubts: dict[str, list[str]] | None,
    ) -> None:
        self.check = check
        self.calc = check.calculator
        self.second = second or {}
        self.doubts = doubts or {}
        counts = Counter(r.id for r in recipes)
        self.recipes = {r.id: r for r in recipes if counts[r.id] == 1}
        self.twice = {i for i, n in counts.items() if n > 1}
        self.limits: set[str] = set()

    def printed(self, f: Figure) -> str:
        return with_unit(f, re.sub(r"[*_`]", "", f.text))

    def place(self, f: Figure) -> str:
        if f.row < 0:
            return one_line(self.check.sentence(f), 400)
        return one_line(" · ".join(x for x in (f.row_label, f.column_header) if x), 400)

    def start(self, f: Figure) -> FigureResult:
        return FigureResult(
            id=f.id, verdict="unchecked", text=self.printed(f), sentence=self.place(f), headline=""
        )

    def ref_text(self, ref: str) -> str:
        f = self.check.figures.get(ref)
        return self.printed(f) if f else ref

    # one reading of one number

    def judge(
        self, f: Figure, reading: Reading | Recipe, direction: Direction, word: str
    ) -> _Judged:
        if f.decimals > MOST_DECIMALS:
            raise CannotCheck("It has more decimals than can be compared.")
        result = self.calc.compute(reading)
        doubts = [*f.doubts, *result.doubts]
        self._fits(f, result, doubts)
        at = self._spot(f)
        signed = (
            result.formula in _SIGNED
            and f.claim not in ("change", "times")
            and f.unit != "multiple"
        )
        turned = False
        if signed:
            way, turned = self._way(f, at, reading, result, direction, word)
        else:
            way = self._sign(f, at, reading, result, direction, word)
        doubts += way.doubts
        down = way.direction == "down"
        # "0-5%" is one figure, so its sign is the one of both ends
        p = f.value or (f.range_with and self.check.figures[f.range_with].value) or Decimal(0)
        if way.direction != "none":
            p = -abs(p) if down else abs(p)

        def seen(other: Result) -> Decimal:
            """A result the way the report would write it."""
            value = in_printed_unit(f, other.value, other.formula, other.dimension)
            if not way.clear and not signed and 0 < value < 1 < p:
                return 1 / value  # "fell threefold"
            return -value if turned else value

        x = seen(result)
        sizes = not way.clear  # compare only the sizes
        right_size = self._outcome(f, result, abs(p), abs(x)).level != "fail"

        if way.clear and right_size and p and x and (p < 0) != (x < 0):
            table = at.labels is not None
            if not signed:
                sizes = True
                doubts.append("The size is right, but the sign is not.")
            elif not way.own_sign and (
                result.formula == "difference" if table else way.direction == "none"
            ):
                # in a table, what is taken from what is Claude's choice
                sizes = True
                doubts.append("The size is right, but the report does not say which way it went.")
        if sizes and right_size and signed and x:
            doubts.append(f"In the data it went {'down' if x < 0 else 'up'}.")
        if sizes and right_size:
            x = abs(x) if p >= 0 else -abs(x)

        def against(other: Result) -> Outcome:
            if sizes:
                return self._outcome(f, other, abs(p), abs(seen(other)))
            return self._outcome(f, other, p, seen(other), down)

        outcome = against(result)
        if result.unknown_scale:
            doubts.append(
                "The data does not say whether amounts are in single units or thousands or more."
            )
        if outcome.level == "fail":
            outcome = self._in_doubt(f, reading, result, against) or outcome
        if f.currency and result.dimension == "money" and not result.currency:
            doubts.append("The data does not say its currency.")
        if no := denied(at, f.hedge_word):
            doubts.append(f"“{no}” stands before this number, so the sentence may deny it.")
        explanation = result_text(
            reading, result, f, x, self.check.setup, self.ref_text, self.check.tables
        )
        return _Judged(
            outcome=outcome, result=result, x=x, p=p, explanation=explanation,
            doubts=list(dict.fromkeys(doubts)), stated="none" if way.own_sign else way.direction,
            turned=turned,
        )  # fmt: skip

    def _spot(self, f: Figure) -> Place:
        """The sentence or the table cell of a figure. Both ends of a range are one spot."""
        report = self.check.report
        ends = [f, self.check.figures[f.range_with]] if f.range_with else [f]
        span, labels = f.sentence, None
        if f.row >= 0:
            span = report.blocks[f.block].rows[f.row][f.column]
            labels = (f.row_label, f.column_header) if f.row else ()
        return Place(
            report.part(span),
            min(e.start for e in ends) - span.start,
            max(e.end for e in ends) - span.start,
            labels,
        )

    def _way(
        self,
        f: Figure,
        at: Place,
        reading: Reading | Recipe,
        result: Result,
        direction: Direction,
        word: str,
    ) -> tuple[Way, bool]:
        """Which way the report says a change went, and whether the result has to be turned round
        because it is the change of a loss."""
        way = which_way(f, at, direction, word)
        values = [p.value for p in result.parts]
        if result.formula == "ratio_change":
            values = [values[0] / values[1], values[2] / values[3]]
        if is_loss_word(word):  # "a loss of 5": the word gives the direction
            if result.value <= 0 or _counts_losses(reading):
                return way, False
            return way._replace(doubts=(*way.doubts, POSITIVE_LOSS), clear=False), False
        turned, why = below_zero(at, values[0], values[1])
        if why and not _counts_losses(reading):
            unclear = why != POSITIVE_LOSS
            way = way._replace(doubts=(*way.doubts, why), clear=way.clear and not unclear)
        return way, turned

    def _sign(
        self,
        f: Figure,
        at: Place,
        reading: Reading | Recipe,
        result: Result,
        direction: Direction,
        word: str,
    ) -> Way:
        """The same for a figure that is not a change: a loss is negative, and anything else has the
        sign that is printed."""
        doubts: list[str] = []
        clear = True
        if direction != "none" and not mentions(at, word):
            doubts.append("The word that gives the direction is not in the sentence.")
        near = beside(at, f.hedge_word)
        if near and (f.unit == "multiple" or f.claim in ("change", "times")):
            if near.direction == "down":
                clear = False  # "fell threefold" can be written for a third of it
                doubts.append(f"The report says “{near.word}” beside a multiple.")
        elif near:
            doubts.append(
                f"The sentence says “{near.word}” right beside this number, but the calculation is "
                "not a change."
            )
        if names_loss(at) and not _counts_losses(reading) and (f.value or 0) > 0:
            if result.value > 0:
                doubts.append(POSITIVE_LOSS)
            elif all(p.combine == "none" for p in reading.parts):
                return Way("down", tuple(doubts), clear)
        return Way(doubts=tuple(doubts), clear=clear)

    def _outcome(
        self, f: Figure, result: Result, p: Decimal, x: Decimal, down: bool = False
    ) -> Outcome:
        """The printed figure, or the range it belongs to, against one result."""
        if f.range_with:
            other = self.check.figures[f.range_with]
            low, high = (f, other) if f.range_end == "low" else (other, f)
            outcome = compare_range(low, high, x, down)
        else:
            outcome = compare(f, p, x, self.check.setup.about)
        if f.unit == "percent" and result.percentages:
            cause = "percent written for percentage points" if outcome.level != "fail" else ""
            return Outcome(
                "fail",
                "The change between two percentages is in percentage points, not in percent.",
                cause,
            )
        if f.unit in ("points", "bps") and result.formula == "change":
            cause = "percentage points written for percent" if outcome.level != "fail" else ""
            return Outcome(
                "fail", "A relative change is in percent, not in percentage points.", cause
            )
        if f.currency and result.currency and not same_currency(f.currency, result.currency):
            return Outcome(
                "fail", f"The data is in {result.currency}, not {f.currency}.", "the wrong currency"
            )
        return outcome

    def _in_doubt(
        self,
        f: Figure,
        reading: Reading | Recipe,
        result: Result,
        against: Callable[[Result], Outcome],
    ) -> Outcome | None:
        """What is not known about the data can make a right figure look wrong. Then it is not
        called wrong, but the user is told what it depends on."""
        if result.unknown_scale:
            for scale, label in SCALE_LABELS.items():
                if (
                    against(result.model_copy(update={"value": result.value * scale})).level
                    == "pass"
                ):
                    return Outcome(
                        "check", f"It matches if the amounts in the data are in {label}s."
                    )
        if f.unit in ("percent", "points", "bps"):
            if result.dimension == "number":
                if against(result.model_copy(update={"dimension": "percent"})).level != "fail":
                    return Outcome(
                        "check", "It matches if the data holds shares, such as 0.13 for 13%."
                    )
            elif result.dimension == "percent" and self._small_percentages(reading):
                if against(result.model_copy(update={"dimension": "number"})).level != "fail":
                    return Outcome("check", "It matches if 0.4 in the data means 0.4%, not 40%.")
        for other, words in self.calc.alternatives(reading):
            if against(other).level != "fail":
                return Outcome("check", f"It matches {words}.")
        return None

    def _small_percentages(self, reading: Reading | Recipe) -> bool:
        """Whether a column with "%" in its header holds nothing above 1: then 0.4 can be 40%."""
        columns = [
            c for p in reading.parts if (c := self.check.tables[p.table].column(p.column or ""))
        ]
        return any(
            c.header_percent and not c.percent and abs(Decimal(c.largest or 0)) <= 1
            for c in columns
        )

    def _fits(self, f: Figure, result: Result, doubts: list[str]) -> None:
        """Whether the calculation gives the kind of value the figure is."""
        share = result.dimension in ("ratio", "percent")
        if f.kind in ("claim", "fraction") or f.unit == "multiple":
            if not share:
                raise CannotCheck("The calculation does not give a share or a multiple.")
        elif f.unit in ("percent", "points", "bps"):
            if result.dimension == "money":
                raise CannotCheck("The calculation gives an amount of money, not a percentage.")
            if not share:
                doubts.append("The data does not say that these values are percentages.")
        elif f.currency:
            if share:
                raise CannotCheck("The calculation gives a share, not an amount of money.")
            if result.dimension != "money":
                doubts.append(f"The data does not show that these values are money. {SAY_MONEY}")
        elif share:
            doubts.append("The calculation gives a share, but the figure has no unit.")

    # one number

    def figure(self, f: Figure) -> FigureResult:
        out = self.start(f)
        if f.value is None:
            return self._unchecked(out, f.problem or "The number could not be read.")
        recipe = self.recipes.get(f.id)
        if f.id in self.twice:
            return self._unchecked(out, "Claude gave two answers for this number.", no_answer=True)
        if recipe is None:
            return self._unchecked(out, NO_ANSWER, no_answer=True)
        doubts = list(self.doubts.get(f.id, []))
        if f.range_with:
            other = self.recipes.get(f.range_with)
            if (
                other is None
                or other.status != recipe.status
                or (recipe.status == "calculate" and reading_key(other) != reading_key(recipe))
            ):
                doubts.append("The two ends of this range were read in different ways.")
            if f.range_end == "high" and other is not None:
                recipe = other
        if recipe.status == "condition":
            if f.id in self.limits and doubts:
                out.verdict = "check"
                out.headline = "Check the meaning: it was read as a limit, but it may be a figure of its own."  # fmt: skip
                out.reasons = doubts
                return out
            if f.id in self.limits:
                out.verdict = "limit"
                out.headline = "Used as a limit by another figure."
                return out
            return self._unchecked(out, "It was read as a limit, but no other figure uses it.")
        if recipe.status == "not_a_figure":
            if (
                f.unit or f.currency or f.scale != 1 or f.decimals or f.kind == "claim" or f.hedge
                or re.search(r"\d\D\d", f.text)
            ):  # fmt: skip
                out.verdict = "check"
                out.headline = "Claude read this as not a figure, but it is written like one."
                out.reasons = [recipe.reason] if recipe.reason else []
                return out
            out.verdict = "not_a_figure"
            # a result has this place too, so it always says whose words these are
            out.headline = "Not a figure, according to Claude" + (
                f": {recipe.reason}" if recipe.reason else "."
            )
            return out
        if recipe.status in ("not_in_data", "not_supported"):
            fallback = {
                "not_in_data": "The data does not hold this.",
                "not_supported": "NumberCheck can't do this kind of calculation yet.",
            }[recipe.status]
            return self._unchecked(out, recipe.reason or fallback)

        out.reading_key = reading_key(recipe)
        out.calculation = reading_text(recipe, self.check.setup, self.ref_text, self.check.tables)
        try:
            main = self.judge(f, recipe, recipe.direction, recipe.direction_word)
        except CannotCheck as exc:
            out.explanation = out.calculation
            return self._unchecked(out, str(exc))
        doubts += main.doubts
        style = self.check.setup.style
        out.value = main.result.value
        out.rows = max(p.rows for p in main.result.parts)
        out.sql = [p.sql for p in main.result.parts]
        out.explanation = main.explanation
        out.recalculated = precise(f, main.x, main.result, style)
        stated = main.stated != "none" and (main.p < 0) == (main.x < 0)
        out.corrected = corrected(f, main.x, style, stated)

        others: list[OtherReading] = []
        for reading in recipe.other_readings:
            if reading_key(reading) == out.reading_key:
                continue
            try:
                second = self.judge(f, reading, recipe.direction, recipe.direction_word)
            except CannotCheck as exc:
                others.append(
                    OtherReading(why=reading.why, explanation=reading_text(reading, self.check.setup, self.ref_text, self.check.tables),
                                 recalculated=str(exc), matches=False)
                )  # fmt: skip
                continue
            others.append(
                OtherReading(
                    why=reading.why,
                    explanation=second.explanation,
                    recalculated=precise(f, second.x, second.result, style),
                    matches=second.outcome.level != "fail",
                )
            )
        out.other_readings = others

        level, reason, cause = main.outcome
        opinion, why = self.second.get(f.id, ("same", ""))
        if opinion != "same":
            told = {
                "different": "A second read says the calculation is not what the sentence says",
                "unsure": "A second read was not sure that the calculation is what the sentence says",
                "missing": "The second read did not answer",
            }[opinion]
            told += f": {why}" if why else "."
            if level == "pass" and not doubts:
                doubts.append(told)
                out.no_answer = opinion == "missing"
            else:
                out.notes.append(told)
        out.reasons = [r for r in (reason, *doubts) if r]
        shown_right = right = with_unit(f, out.corrected)
        if level == "pass" and not doubts:
            out.verdict = "correct"
            out.headline = f"Correct: the data gives {out.recalculated}."
        elif level != "fail":
            out.verdict = "check"
            out.headline = "Check the meaning: the figure matches, with a reservation."
        elif denied(self._spot(f), f.hedge_word):
            out.verdict = "check"
            out.headline = (
                f"Check the meaning: the data gives {out.recalculated}, and the sentence says that "
                "it is not this figure."
            )
        elif any(o.matches for o in others):
            out.verdict = "check"
            out.headline = "Check the meaning: it matches only when read another way."
        else:
            out.verdict = "wrong"
            right = shown_right = self._right(f, main, stated)
            if not cause and not f.range_with and not main.turned:
                reading = Reading(why="", formula=main.result.formula, parts=recipe.parts)
                cause = likely_cause(self.calc, f, main.p, main.x, reading, main.result)
            out.cause = cause
            for scale, label in SCALE_LABELS.items():
                if f.scale != 1 and cause.endswith(f" written for {label}"):
                    # the printed digits with the word they should have had
                    renamed = f.model_copy(
                        update={
                            "scale": scale,
                            "text": f.text.replace(f.scale_word, label),
                            "plain": f.plain.replace(f.scale_word, label),
                            "scale_word": label,
                        }
                    )
                    right = with_unit(
                        renamed, corrected(renamed, main.x * f.scale / scale, style, stated)
                    )
                    shown_right += f", which is {right}"
            if right == out.text or f.range_with:  # rounded like the report, it can look right
                right = shown_right = out.recalculated
            out.headline = f"Wrong: the data gives {shown_right}."
        out.right = right
        # where a table header gives the unit, the bare figure is what belongs in the cell
        out.fix = out.corrected if right == with_unit(f, out.corrected) else right
        return out

    def _right(self, f: Figure, main: _Judged, stated: bool) -> str:
        """The right figure for a wrong one, with the unit, the currency and the direction that it
        should have had."""
        style, result = self.check.setup.style, main.result
        turned = main.stated != "none" and (main.p < 0) != (main.x < 0)
        x = abs(main.x) if turned or stated else main.x
        if f.unit == "percent" and result.percentages:
            text = f"{grouped(x, style, f.decimals)} percentage points"
        elif f.unit in ("points", "bps") and result.formula == "change":
            text = grouped(x / 100 if f.unit == "bps" else x, style, max(f.decimals, 1)) + "%"
        elif f.currency and result.currency and not same_currency(f.currency, result.currency):
            text = f"{amount(x, result.currency, style, f.decimals)} {f.scale_word}".rstrip()
        else:
            text = with_unit(f, corrected(f, x, style, stated))
        return (
            f"{'up' if main.x > 0 else 'down'} {text.lstrip(ALL_ARROWS + ' ')}" if turned else text
        )

    def _unchecked(self, out: FigureResult, reason: str, no_answer: bool = False) -> FigureResult:
        out.verdict = "unchecked"
        out.headline = f"Can't be checked: {reason}"
        out.reasons = [reason]
        out.no_answer = no_answer
        return out

    def run(self) -> list[FigureResult]:
        cycle = _in_a_circle(self.recipes)
        for recipe in self.recipes.values():
            if recipe.status == "calculate" and recipe.id not in cycle:
                used = refs(recipe)
                if used:
                    try:  # a limit counts as used only when the calculation that uses it works
                        self.calc.compute(recipe)
                    except (CannotCheck, ArithmeticError):
                        continue
                    self.limits |= used
        results = []
        for f in self.check.findings.figures:
            if f.id in cycle:
                results.append(
                    self._unchecked(
                        self.start(f), "The calculations point at each other in a circle."
                    )
                )
                continue
            try:
                results.append(self.figure(f))
            except ArithmeticError:  # one odd figure must not take the other results away
                results.append(
                    self._unchecked(self.start(f), "The calculation can't be done exactly.")
                )
        self._inside(results)
        return results

    def _inside(self, results: list[FigureResult]) -> None:
        by_id = {r.id: r for r in results}
        figures = self.check.figures
        style = self.check.setup.style
        for check in check_totals(self.check.report, self.check.findings.figures):
            r, f = by_id[check.figure], figures[check.figure]
            total = with_unit(f, corrected(f, check.total, style, False))
            if check.agrees:
                if r.verdict == "unchecked":
                    r.notes.append(f"It equals the sum of the {check.rows} rows printed above it.")
                continue
            note = f"The printed rows add up to {total}."
            if r.verdict == "unchecked":
                r.verdict = "wrong"
                r.headline = f"Wrong: the {check.rows} rows printed above it add up to {total}."
                r.reasons.append(note)
                r.corrected = r.fix = corrected(f, check.total, style, False)
                r.right = total
                r.no_answer = False
            else:
                r.notes.append(note)
        keys = {r.id: r.reading_key for r in results if r.reading_key}
        for a, b in contradictions(self.check.findings.figures, keys):
            by_id[a].notes.append(
                f"The report also gives {by_id[b].text} for the same calculation ({b})."
            )
            by_id[b].notes.append(
                f"The report also gives {by_id[a].text} for the same calculation ({a})."
            )


def _in_a_circle(recipes: dict[str, Recipe]) -> set[str]:
    links = {i: refs(r) for i, r in recipes.items()}
    out = set()
    for start in links:
        seen: set[str] = set()
        queue = set(links[start])
        while queue:
            at = queue.pop()
            if at == start:
                out.add(start)
                break
            if at not in seen:
                seen.add(at)
                queue |= links.get(at, set())
    return out


def evaluate(
    check: Check,
    recipes: list[Recipe],
    second: dict[str, tuple[SecondRead, str]] | None = None,
    doubts: dict[str, list[str]] | None = None,
) -> list[FigureResult]:
    """Every verdict. `doubts` holds reasons from elsewhere why a figure can't be Correct."""
    with localcontext() as context:
        context.prec = PRECISION
        return _Evaluator(check, recipes, second, doubts).run()


def summarise(results: list[FigureResult]) -> Summary:
    counts = Counter(r.verdict for r in results)
    changed = sum(r.changed_after_result for r in results)
    return Summary.model_validate(
        {"total": len(results), "changed_after_result": changed, **counts}
    )
