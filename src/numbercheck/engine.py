"""The engine: one place where files, recipes and rules come together.

`open_check` reads the files and finds the numbers. `evaluate` takes the recipes and decides
every verdict. The command line, the web app and the MCP server only call these.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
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
from .explain import corrected, precise, reading_text, result_text, with_unit
from .finder import Figure, Findings, find_numbers
from .inside import check_totals, contradictions
from .judge import (
    Outcome,
    compare,
    compare_range,
    direction_doubt,
    direction_words,
    in_printed_unit,
    rounds_to,
)
from .numerals import SCALE_LABELS, same_currency
from .recipe import Reading, Recipe, Ref, one_line
from .setup_file import Setup
from .store import Store
from .worker import read_data, read_report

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
                out += [f"{t.name}: {n}" for n in [*t.notices, *t.doubts]]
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
            m
            for t in self.tables.values()
            for c in t.columns
            if c.kind == "number" and (m := self.calculator.money(t, c)) is not None
        ]
        priced = any(f.currency for f in self.findings.figures)
        if (
            priced
            and any(not m.currency for m in money)
            and not any(t.currency_column for t in self.tables.values())
        ):
            out.append(
                Question(
                    id="currency",
                    text="Which currency are the amounts in the data in?",
                    option="--currency INR",
                )
            )
        if any(m.scale is None for m in money):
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
        source = read_report(PurePath(report[0]).name, report[1])
    except FileRefused as exc:
        raise FileRefused(f"{PurePath(report[0]).name}: {exc}") from exc
    findings = find_numbers(source, setup.style)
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


_SIGNED = ("change", "difference", "ratio_change")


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

    def judge(self, f: Figure, reading: Reading | Recipe, direction: str, word: str) -> _Judged:
        setup = self.check.setup
        result = self.calc.compute(reading)
        doubts = [*f.doubts, *result.doubts]
        self._fits(f, result, doubts)
        x = in_printed_unit(f, result.value, result.formula, result.dimension)
        p = f.value or Decimal(0)
        sentence = self.check.sentence(f)
        start, end = f.start - f.sentence.start, f.end - f.sentence.start
        signed = result.formula in _SIGNED and f.kind != "claim" and f.unit != "multiple"

        if direction != "none" and (
            not word or not re.search(rf"\b{re.escape(word)}\b", sentence, re.I)
        ):
            doubts.append("The word that gives the direction is not in the sentence.")
        if signed:
            in_table = f.row >= 0
            if direction != "none":
                if p < 0:
                    doubts.append("The figure has a minus sign and a word for its direction.")
                p = abs(p) if direction == "up" else -abs(p)
            if not in_table and (doubt := direction_doubt(sentence, start, end, direction)):  # type: ignore[arg-type]
                doubts.append(doubt)
            if direction == "none" and (p < 0) != (x < 0) and rounds_to(f, abs(p), abs(x)):
                if not (in_table and result.formula != "difference"):
                    doubts.append(
                        "The size is right, but the sentence does not say which way it went."
                    )
                    x = abs(x) if p > 0 else -abs(x)
        else:
            if (p < 0) != (x < 0) and p and x and rounds_to(f, abs(p), abs(x)):
                doubts.append("The size is right, but the sign is not.")
                x = -x
            before = sentence[max(0, start - 24) : start]
            near = direction_words(before)
            if near and re.fullmatch(
                r"\s*(?:by\s*)?", before[near[-1].start + len(near[-1].word) :]
            ):
                if f.kind != "claim" and f.unit != "multiple" and not f.hedge:
                    doubts.append(
                        f"The sentence says “{near[-1].word}” right before this number, but the "
                        "calculation is not a change."
                    )

        if f.range_with:
            other = self.check.figures[f.range_with]
            low, high = (f, other) if f.range_end == "low" else (other, f)
            outcome = compare_range(low, high, x)
        else:
            outcome = compare(f, p, x, setup.about)
        if f.unit == "percent" and result.percentages:
            cause = "percent written for percentage points" if outcome.level != "fail" else ""
            outcome = Outcome(
                "fail",
                "The change between two percentages is in percentage points, not in percent.",
                cause,
            )
        elif f.unit in ("points", "bps") and result.formula == "change":
            cause = "percentage points written for percent" if outcome.level != "fail" else ""
            outcome = Outcome(
                "fail", "A relative change is in percent, not in percentage points.", cause
            )
        if f.currency and result.currency and not same_currency(f.currency, result.currency):
            outcome = Outcome(
                "fail", f"The data is in {result.currency}, not {f.currency}.", "the wrong currency"
            )
        if result.unknown_scale:
            doubts.append(
                "The data does not say whether amounts are in single units or thousands or more."
            )
            if outcome.level == "fail":
                for scale, label in SCALE_LABELS.items():
                    if compare(f, p, x * scale, setup.about).level == "pass":
                        outcome = Outcome(
                            "check", f"It matches if the amounts in the data are in {label}s."
                        )
                        break
        if f.currency and result.dimension == "money" and not result.currency:
            doubts.append("The data does not say its currency.")
        explanation = result_text(reading, result, f, x, setup, self.ref_text)
        return _Judged(
            outcome=outcome, result=result, x=x, p=p, explanation=explanation,
            doubts=list(dict.fromkeys(doubts)),
        )  # fmt: skip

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
            if f.id in self.limits:
                out.verdict = "limit"
                out.headline = "Used as a limit by another figure."
                return out
            return self._unchecked(out, "It was read as a limit, but no other figure uses it.")
        if recipe.status == "not_a_figure":
            if f.unit or f.currency or f.scale != 1 or f.decimals or f.kind == "claim":
                out.verdict = "check"
                out.headline = "Claude read this as not a figure, but it is written like one."
                out.reasons = [recipe.reason]
                return out
            out.verdict = "not_a_figure"
            out.headline = recipe.reason or "Not a figure."
            return out
        if recipe.status in ("not_in_data", "not_supported"):
            fallback = {
                "not_in_data": "The data does not hold this.",
                "not_supported": "NumberCheck can't do this kind of calculation yet.",
            }[recipe.status]
            return self._unchecked(out, recipe.reason or fallback)

        out.reading_key = reading_key(recipe)
        out.calculation = reading_text(recipe, self.check.setup, self.ref_text)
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
        shown = (
            main.result.value * 100
            if main.result.formula in _SIGNED and f.kind == "claim"
            else main.x
        )
        out.recalculated = precise(f, shown if f.kind != "claim" else main.x, main.result, style)
        stated = recipe.direction != "none" and (main.p < 0) == (main.x < 0)
        out.corrected = corrected(f, main.x, style, stated)

        others: list[OtherReading] = []
        for reading in recipe.other_readings:
            if reading_key(reading) == out.reading_key:
                continue
            try:
                second = self.judge(f, reading, recipe.direction, recipe.direction_word)
            except CannotCheck as exc:
                others.append(
                    OtherReading(why=reading.why, explanation=reading_text(reading, self.check.setup, self.ref_text),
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
        elif any(o.matches for o in others):
            out.verdict = "check"
            out.headline = "Check the meaning: it matches only when read another way."
        else:
            out.verdict = "wrong"
            if main.outcome.cause == "percent written for percentage points":
                right = shown_right = f"{out.corrected.rstrip('%').rstrip()} percentage points"
            elif (main.p < 0) != (main.x < 0) and recipe.direction != "none":
                right = shown_right = (
                    f"{'up' if main.x > 0 else 'down'} {corrected(f, abs(main.x), style, True)}"
                )
            if not cause and not f.range_with:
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
                            "scale_word": label,
                        }
                    )
                    right = with_unit(
                        renamed, corrected(renamed, main.x * f.scale / scale, style, stated)
                    )
                    shown_right += f", which is {right}"
            out.headline = f"Wrong: the data gives {shown_right}."
        out.right = right
        # where a table header gives the unit, the bare figure is what belongs in the cell
        out.fix = out.corrected if right == with_unit(f, out.corrected) else right
        return out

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
                    except CannotCheck:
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
            results.append(self.figure(f))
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
