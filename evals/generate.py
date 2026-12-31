"""Writes the made-up reports, with their data, the true answers and the mistakes planted in them.

    uv run python -m evals.generate dev      8 reports to develop with
    uv run python -m evals.generate final    16 reports for the final test

The true answers come from truth.py. Nothing here uses NumberCheck.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import random
import re
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import truth
from .companies import COMPANIES, Company, add_months, rows, targets
from .truth import Amount, Calc, Month, Rows
from .wording import ABOUT, DEV, FINAL

HERE = Path(__file__).parent
MISTAKES = (
    "wrong value", "swapped digits", "scale slip", "wrong period", "wrong place or product",
    "wrong direction", "percent for points", "bad rounding", "wrong table total",
    "left-out rows included",
)  # fmt: skip
WORDS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
]
MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]
SCALES = {
    "western": [("million", 10**6), ("thousand", 10**3)],
    "indian": [("crore", 10**7), ("lakh", 10**5)],
}
SPANS = {1: "month", 3: "quarter", 6: "half-year"}


# Periods --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Period:
    first: Month
    length: int
    fiscal: int  # the month in which the year starts

    @property
    def months(self) -> tuple[Month, ...]:
        return tuple(add_months(self.first, i) for i in range(self.length))

    def moved(self, months: int) -> Period:
        return replace(self, first=add_months(self.first, months))

    @property
    def number(self) -> int:
        return ((self.first[1] - self.fiscal) % 12) // self.length + 1

    @property
    def year(self) -> int:
        """The year in which the fiscal year ends."""
        start = add_months(self.first, -((self.first[1] - self.fiscal) % 12))
        return start[0] if self.fiscal == 1 else start[0] + 1

    @property
    def year_name(self) -> str:
        return str(self.year) if self.fiscal == 1 else f"FY{self.year % 100:02d}"

    @property
    def short(self) -> str:
        if self.length == 1:
            return MONTHS[self.first[1] - 1]
        return f"{'Q' if self.length == 3 else 'H'}{self.number}"

    @property
    def full(self) -> str:
        return f"{self.short} {self.year_name}" if self.length > 1 else f"{self.short} {self.first[0]}"  # fmt: skip

    @property
    def words(self) -> str:
        if self.length == 1:
            return self.short
        nth = ("first", "second", "third", "fourth")[self.number - 1]
        return f"the {nth} {'quarter' if self.length == 3 else 'half'}"


# How a number is printed ------------------------------------------------------------------------


@dataclass(frozen=True)
class Form:
    kind: str  # money, percent, points, count, times, number
    factor: Fraction  # printed value = true value x factor
    decimals: int = 0
    before: str = ""
    after: str = ""
    style: str = "western"
    word: bool = False
    signed: bool = False

    def round(self, value: Fraction) -> Fraction:
        """Half up, away from zero, as people round."""
        steps = abs(value) * self.factor * 10**self.decimals
        nearest = Fraction(math.floor(steps + Fraction(1, 2)), 10**self.decimals)
        return nearest if value >= 0 else -nearest

    def tie(self, value: Fraction) -> bool:
        """Exactly halfway, where two ways of rounding are both right."""
        return bool((abs(value) * self.factor * 10**self.decimals) % 1 == Fraction(1, 2))

    def digits(self, printed: Fraction) -> str:
        if self.word:
            return WORDS[int(abs(printed))]
        steps = abs(printed) * 10**self.decimals
        assert steps.denominator == 1
        text = str(steps.numerator).rjust(self.decimals + 1, "0")
        whole = text[: len(text) - self.decimals] if self.decimals else text
        rest = "." + text[-self.decimals :] if self.decimals else ""
        return group(whole, self.style) + rest

    def sign(self, printed: Fraction) -> str:
        return "" if not self.signed or not printed else "+" if printed > 0 else "−"


def group(whole: str, style: str) -> str:
    if len(whole) <= 3:
        return whole
    head, tail = whole[:-3], whole[-3:]
    size = 2 if style == "indian" else 3
    parts: list[str] = []
    while head:
        parts.insert(0, head[-size:])
        head = head[:-size]
    return ",".join([*parts, tail])


@dataclass
class Number:
    form: Form
    calc: Calc | None = None
    role: str = "figure"  # figure, limit or outside (the data can't answer it)
    true: Fraction | None = None
    printed: Fraction = Fraction(0)
    directed: bool = False  # the sentence says up or down
    flipped: bool = False
    hedge: str = ""
    total: bool = False
    column: str = ""  # which place or product, for the slip "wrong place or product"
    choices: tuple[str, ...] = ()
    mistake: str = ""
    word: str = ""  # the word in the sentence that gives the direction


@dataclass
class Report:
    name: str
    company: Company
    period: Period
    split: str
    text: str = ""
    numbers: list[Number] = field(default_factory=list)
    shown: list[dict[str, Any]] = field(default_factory=list)
    meant: list[Calc | None] = field(default_factory=list)  # in the order of `shown`


# One report -------------------------------------------------------------------------------------


class Writer:
    def __init__(
        self, name: str, company: Company, period: Period, split: str, format: str, seed: int,
        mistakes: list[str], agreed: bool, into: Path,
    ) -> None:  # fmt: skip
        self.chance = random.Random(seed)
        self.c, self.p, self.split, self.format = company, period, split, format
        self.name, self.agreed, self.into = name, agreed, into
        self.wording = FINAL if split == "final" else DEV
        self.q, self.y = period.moved(-period.length), period.moved(-12)
        months = sorted({
            *period.months, *self.q.months, *self.y.months, add_months(period.months[-1], 1),
        })  # fmt: skip
        each = {1: 30, 3: 15, 6: 9}[period.length] * TIMES.get(split, 1)
        self.files = {company.table: rows(company, months, each, self.chance).encode()}
        if company.targets:
            plan = targets(company, [*period.months, *self.q.months], each, self.chance)
            self.files["targets"] = plan.encode()
        self.tables = truth.read(self.files)
        self.numbers: list[Number] = []
        self.wanted = mistakes
        self.used: set[str] = set()

    # calculations

    def rows(self, period: Period | None = None, *, all: bool = False, **where: str) -> Rows:
        c = self.c
        return Rows(
            c.table, c.date, (period or self.p).months,
            tuple((getattr(c, k), v) for k, v in where.items()),
            () if all else tuple((c.status, name) for name, _ in c.bad),
        )  # fmt: skip

    def money(self, period: Period | None = None, **where: str) -> Amount:
        return Amount("sum", self.rows(period, all=False, **where), self.c.money)

    def units(self, period: Period | None = None, **where: str) -> Amount:
        return Amount("sum", self.rows(period, all=False, **where), self.c.units)

    def left(self, period: Period) -> Amount:
        return Amount("sum", self.rows(period), self.c.money, self.c.cost)

    def true(self, calc: Calc) -> Fraction:
        """The answer. A draw in which some place sold nothing is given up."""
        try:
            value = truth.answer(self.tables, calc)
        except (ZeroDivisionError, ValueError):
            raise LookupError("nothing to report") from None
        if not value:
            raise LookupError("nothing to report")
        return value

    # numbers

    def add(self, number: Number) -> str:
        if number.calc is not None:
            number.true = self.true(number.calc)
            if number.form.tie(number.true):
                number.form = replace(number.form, decimals=number.form.decimals + 1)
            number.printed = number.form.round(number.true)
        self.numbers.append(number)
        return f"\ue000{len(self.numbers) - 1}\ue001"

    def money_form(self, value: Fraction) -> Form:
        c = self.c
        for word, size in SCALES[c.style]:
            if abs(value) >= size and (c.style == "indian" or size > 1000):
                decimals = 2 if abs(value) < 100 * size else 1
                return Form("money", Fraction(1, size), decimals, c.sign, f" {word}", c.style)
        if self.chance.random() < 0.35 and c.style == "western":
            return Form("money", Fraction(1, 1000), 1, c.sign, " thousand", c.style)
        return Form("money", Fraction(1), 0, c.sign, "", c.style)

    def cash(self, calc: Calc, **more: Any) -> Number:
        return Number(self.money_form(self.true(calc)), calc, **more)

    def percent(self, calc: Calc, **more: Any) -> Number:
        return Number(Form("percent", Fraction(100), 1, after="%"), calc, **more)

    def points(self, calc: Calc, **more: Any) -> Number:
        after = " percentage points"
        return Number(Form("points", Fraction(100), 1, after=after), calc, **more)

    def count(self, calc: Calc, **more: Any) -> Number:
        value = self.true(calc)
        word = value < 13 and self.chance.random() < 0.6
        return Number(Form("count", Fraction(1), style=self.c.style, word=word), calc, **more)

    def change(self, now: Amount, before: Amount) -> Number:
        return self.percent(Calc("change", (now, before)), directed=True)

    def of_place(self, number: Number, place: str) -> Number:
        number.column, number.choices = self.c.place, tuple(x for x in self.c.places if x != place)
        return number

    def of_kind(self, number: Number, kind: str) -> Number:
        number.column, number.choices = self.c.kind, tuple(x for x in self.c.kinds if x != kind)
        return number

    def softened(self, number: Number) -> Number:
        """Sometimes "about 1.2 million" in place of "1.23 million"."""
        if number.calc is None or self.chance.random() > 0.14:
            return number
        value = self.true(number.calc)
        for decimals in range(number.form.decimals - 1, -1, -1):
            form = replace(number.form, decimals=decimals)
            printed, exact = form.round(value), value * form.factor
            off = abs(printed - exact) / abs(exact)
            if Fraction(2, 1000) < off < Fraction(2, 100):
                side = "about" if self.chance.random() < 0.5 else "under" if exact < printed else "over"  # fmt: skip
                number.hedge = self.chance.choice(
                    ABOUT["final" if self.split == "final" else "dev"][side]
                )
                number.form = replace(form, before=f"{number.hedge} {form.before}")
                return number
        return number

    # sentences

    def say(self, kind: str, only: str = "", **more: str) -> str:
        """One of the sentences for this kind, each used once before any is used again."""
        options = [only] if only else self.wording[kind]
        if "b" not in more:
            options = [o for o in options if "{b}" not in o] or options
        fresh = [o for o in options if o not in self.used] or options
        chosen = self.chance.choice(fresh)
        self.used.add(chosen)
        c = self.c
        words = {
            "name": c.name, "t": c.term, "T": cap(c.term), "was": c.was, "it": c.it, "at": c.at,
            "P": self.chance.choice([self.p.short, self.p.words]),
            "Q": self.chance.choice([self.q.short, self.q.words]),
            "span": SPANS[self.p.length], "period": self.p.full, "u": c.unit_word,
            "U": cap(c.unit_word), "record": c.record, "records": c.records,
            "Records": cap(c.records), "good": c.good_word, "bad": c.bad_word, "who": c.who_word,
            "place": c.place, "Place": cap(c.place), "costs": c.cost_word, "left": c.left_out,
            "Left": cap(c.left_out), **more,
        }  # fmt: skip
        directed = [
            i for v in more.values() for i in re.findall(r"^\ue000(\d+)\ue001$", v)
            if self.numbers[int(i)].directed
        ]  # fmt: skip
        if "<" in chosen:
            (one,) = directed
            chosen = chosen.replace("<", f"<{one}:")
        else:
            for i in directed:
                self.numbers[int(i)].directed = False
        text = chosen.format(**words)
        return re.sub(r"(^|[.:] )([a-z])", lambda m: m[1] + m[2].upper(), text)

    def two_places(self) -> tuple[str, str]:
        a, b = self.chance.sample(self.c.places, 2)
        if self.true(Calc("value", (self.money(place=a),))) < self.true(Calc("value", (self.money(place=b),))):  # fmt: skip
            a, b = b, a
        return a, b

    def claims(self) -> dict[str, Callable[[], str | None]]:
        c, p, q = self.c, self.p, self.q
        now, before = self.money(), self.money(q)
        chance = self.chance

        def total() -> str:
            return self.say(
                "total", a=self.add(self.cash(Calc("value", (now,)))),
                b=self.add(self.change(now, before)), c=self.add(self.cash(Calc("value", (before,)))),
            )  # fmt: skip

        def place_share() -> str:
            d = chance.choice(c.places)
            mine = self.money(place=d)
            return self.say(
                "place_share", D=d,
                a=self.add(self.of_place(self.softened(self.cash(Calc("value", (mine,)))), d)),
                b=self.add(self.of_place(self.percent(Calc("share", (mine, now))), d)),
            )  # fmt: skip

        def place_move() -> str:
            d = chance.choice(c.places)
            mine, old = self.money(place=d), self.money(q, place=d)
            return self.say(
                "place_move", D=d, a=self.add(self.of_place(self.change(mine, old), d)),
                b=self.add(self.of_place(self.cash(Calc("value", (mine,))), d)),
            )  # fmt: skip

        def kind_share() -> str:
            i = chance.randrange(len(c.kinds))
            mine = self.money(kind=c.kinds[i])
            number = self.softened(self.percent(Calc("share", (mine, now))))
            return self.say("kind_share", E=c.kind_words[i], a=self.add(self.of_kind(number, c.kinds[i])))  # fmt: skip

        def kind_value() -> str:
            i = chance.randrange(len(c.kinds))
            number = self.softened(self.cash(Calc("value", (self.money(kind=c.kinds[i]),))))
            return self.say("kind_value", E=c.kind_words[i], a=self.add(self.of_kind(number, c.kinds[i])))  # fmt: skip

        def units() -> str:
            mine, old = self.units(), self.units(q)
            return self.say(
                "units", a=self.add(self.count(Calc("value", (mine,)))),
                b=self.add(self.change(mine, old)), c=self.add(self.count(Calc("value", (old,)))),
            )  # fmt: skip

        def left_out() -> str | None:
            name = c.bad[0][0]
            chosen = self.rows(all=True, status=name)
            if len(truth.pick(self.tables, chosen)) < 2:
                return None
            return self.say(
                "left_out", a=self.add(self.count(Calc("value", (Amount("rows", chosen),)))),
                b=self.add(self.count(Calc("value", (Amount("rows", self.rows(all=True)),)))),
                c=self.add(self.cash(Calc("value", (Amount("sum", chosen, c.money),)))),
            )  # fmt: skip

        def average() -> str:
            mean = Calc("value", (Amount("average", self.rows(), c.money),))
            return self.say("average", a=self.add(self.softened(self.cash(mean))))

        def average_units() -> str:
            mean = Calc("value", (Amount("average", self.rows(), c.units),))
            return self.say("average_units", a=self.add(Number(Form("number", Fraction(1), 1), mean)))  # fmt: skip

        def margin() -> str:
            return self.say(
                "margin", a=self.add(self.percent(Calc("share", (self.left(p), now)))),
                b=self.add(self.points(Calc("moved", (self.left(p), now, self.left(q), before)), directed=True)),
            )  # fmt: skip

        def limit() -> tuple[str, Rows]:
            high = c.prices[1]
            step = 10 ** (len(str(high)) - 1)
            value = Fraction(chance.choice([1, 2, 3]) * step, 2) if step * 2 < high else Fraction(step, 2)  # fmt: skip
            form = self.money_form(value)
            whole = value * form.factor
            form = replace(form, decimals=0 if whole.denominator == 1 else 1)
            chosen = replace(self.rows(), above=(c.money, value))
            return self.add(Number(form, role="limit", printed=whole)), chosen

        def above_share() -> str:
            edge, chosen = limit()
            part = Calc("share", (Amount("sum", chosen, c.money), now))
            return self.say("above_share", a=edge, b=self.add(self.percent(part)))

        def above_count() -> str:
            edge, chosen = limit()
            return self.say("above_count", a=edge, b=self.add(self.count(Calc("value", (Amount("rows", chosen),)))))  # fmt: skip

        def month() -> str | None:
            if p.length == 1:
                return None
            sums = {m: self.money(replace(p, first=m, length=1)) for m in p.months}
            best = max(sums, key=lambda m: self.true(Calc("value", (sums[m],))))
            return self.say("month", M=MONTHS[best[1] - 1], a=self.add(self.cash(Calc("value", (sums[best],)))))  # fmt: skip

        def gap() -> str:
            d, f = self.two_places()
            words = self.wording["gap"][0] if chance.random() < 0.6 else ""
            if words and chance.random() < 0.4:
                d, f = f, d
            calc = Calc("gap", (self.money(place=d), self.money(place=f)))
            return self.say("gap", D=d, F=f, a=self.add(self.cash(calc, directed=True)), only=words)

        def gap_before() -> str:
            return self.say("gap_before", a=self.add(self.cash(Calc("gap", (now, before)), directed=True)))  # fmt: skip

        def times() -> str | None:
            d, f = self.two_places()
            calc = Calc("share", (self.money(place=d), self.money(place=f)))
            if self.true(calc) < Fraction(13, 10):
                return None
            return self.say("times", D=d, F=f, a=self.add(Number(Form("times", Fraction(1), 1), calc)))  # fmt: skip

        def largest() -> str:
            top = Calc("value", (Amount("largest", self.rows(), c.money),))
            return self.say("largest", a=self.add(self.cash(top)))

        def who() -> str | None:
            if self.agreed:  # then the report doesn't say whether a cancelled order counts here
                return None
            people = Calc("value", (Amount("different", self.rows(), c.who),))
            return self.say("who", a=self.add(self.count(people)))

        def year() -> str:
            return self.say("year", a=self.add(self.change(now, self.money(self.y))))

        def target() -> str | None:
            if not c.targets:
                return None
            d = chance.choice(c.places)
            plan = Amount("sum", Rows("targets", "month_start", p.months, ((c.place, d),)), "revenue_target")  # fmt: skip
            a = self.add(self.of_place(self.percent(Calc("share", (self.money(place=d), plan))), d))
            if chance.random() < 0.5 or self.split != "final":
                return self.say("target", D=d, a=a)
            return self.say("target", D=d, a=a, b=self.add(self.of_place(self.cash(Calc("value", (plan,))), d)))  # fmt: skip

        return {
            f.__name__: f
            for f in (
                total, place_share, place_move, kind_share, kind_value, units, left_out, average,
                average_units, margin, above_share, above_count, month, gap, gap_before, times,
                largest, who, year, target,
            )
        }  # fmt: skip

    def outside(self) -> str:
        chance = self.chance
        percent = Number(Form("percent", Fraction(1), after="%"), role="outside")
        percent.printed = Fraction(chance.randrange(3, 95))
        count = Number(Form("count", Fraction(1), style=self.c.style), role="outside")
        count.printed = Fraction(chance.randrange(21, 48_000))
        options = [o for o in self.wording["outside"] if o not in self.used]
        chosen = chance.choice(options)
        self.used.add(chosen)
        if "hours" in chosen or "members" in chosen:
            count.printed = Fraction(chance.randrange(21, 70))
        return chosen.replace("{percent}", self.add(percent) if "{percent}" in chosen else "").replace(
            "{count}", self.add(count) if "{count}" in chosen else ""
        )  # fmt: skip

    def forecast(self) -> str:
        now = self.true(Calc("value", (self.money(),)))
        hoped = now * Fraction(self.chance.randrange(103, 125), 100)
        number = Number(replace(self.money_form(hoped)), role="outside")
        if number.form.factor == 1:
            hoped = Fraction(round(hoped / 1000) * 1000)
        else:
            number.form = replace(number.form, decimals=1)
        number.printed = number.form.round(hoped)
        return self.say("forecast", a=self.add(number))

    # tables

    def table(self) -> tuple[str, list[list[str]]]:
        c, p, q, chance = self.c, self.p, self.q, self.chance
        layouts = ["two periods", "with change", "by kind"] if self.split != "final" else [
            "two periods", "with change", "with share", "by month", "by month and place",
        ]  # fmt: skip
        if p.length == 1:
            layouts = [x for x in layouts if "month" not in x]
        layout = chance.choice([x for x in layouts if x not in self.used])
        self.used.add(layout)
        size, unit = {
            "GBP": (1000, "£ thousand"), "USD": (1000, "$ thousand"), "INR": (10**5, "₹ lakh"),
        }[c.currency]  # fmt: skip
        form = Form("money", Fraction(1, size), 1 if c.style == "western" else 2, style=c.style)

        def cell(amount: Amount, total: bool = False, place: str = "") -> str:
            number = Number(form, Calc("value", (amount,)), total=total)
            return self.add(self.of_place(number, place) if place else number)

        head = f"{cap(c.term)} ({unit})"
        lines: list[list[str]] = []
        if layout == "by month":
            lines.append([f"{MONTHS[p.first[1] - 1]} to {MONTHS[p.months[-1][1] - 1]}", head, cap(c.unit_word)])  # fmt: skip
            for m in [*p.months, None]:
                part = replace(p, first=m, length=1) if m else p
                units = Number(Form("count", Fraction(1), style=c.style), Calc("value", (self.units(part),)), total=not m)  # fmt: skip
                lines.append([MONTHS[m[1] - 1] if m else "Total", cell(self.money(part), not m), self.add(units)])  # fmt: skip
            return "month", lines
        if layout == "by month and place":
            lines.append([head, *(MONTHS[m[1] - 1] for m in p.months[:3]), *(["Total"] if p.length == 3 else [])])  # fmt: skip
            parts = [replace(p, first=m, length=1) for m in p.months[:3]] + ([p] if p.length == 3 else [])  # fmt: skip
            for d in [*c.places, ""]:
                where = {"place": d} if d else {}
                lines.append([d or "Total", *(cell(self.money(x, **where), not d, d) for x in parts)])  # fmt: skip
            return c.place, lines
        names, column = (c.kinds, "kind") if layout == "by kind" else (c.places, "place")
        third = {"with change": "Change", "with share": "Share of total"}.get(layout, "")
        periods = [p] if third and (layout == "with share" or self.split != "final") else [q, p]
        lines.append([head, *(x.short for x in periods), *([third] if third else [])])
        for name in [*names, ""]:
            where = {column: name} if name else {}
            line = [name or "Total"]
            for x in periods:
                line.append(cell(self.money(x, **where), not name, name if column == "place" else ""))  # fmt: skip
            if third:
                now = self.money(p, **where)
                if third == "Change":
                    number = self.change(now, self.money(q, **where))
                    number.form = replace(number.form, signed=True)
                else:
                    number = self.percent(Calc("share", (now, self.money())))
                number.total = not name
                line.append(self.add(number))
            lines.append(line)
        return c.kind if layout == "by kind" else c.place, lines

    # mistakes

    def plant(self) -> None:
        for wanted in self.wanted:
            order = [n for n in self.numbers if n.role == "figure" and not n.mistake]
            self.chance.shuffle(order)
            if not any(self.spoil(n, wanted) for n in order):
                raise LookupError(wanted)

    def spoil(self, n: Number, how: str) -> bool:
        """Turn a right number into a wrong one, if this slip is possible here."""
        assert n.calc is not None and n.true is not None
        form, chance, right = n.form, self.chance, n.printed
        step = Fraction(1, 10**form.decimals)
        new = right
        if how == "wrong direction":
            if not n.directed:
                return False
            n.flipped = True
        elif how == "percent for points":
            if form.kind != "points":
                return False
            n.form = replace(form, after="%")
        elif how == "scale slip":
            others = {" million": " thousand", " crore": " lakh", " lakh": " crore", " thousand": " million"}  # fmt: skip
            if form.kind != "money" or form.after not in others or n.hedge:
                return False
            n.form = replace(form, after=others[form.after])
        elif how == "wrong table total" and not (n.total and form.kind in ("money", "count")):
            return False
        else:
            if n.total != (how == "wrong table total"):
                return False
            if how in ("wrong value", "wrong table total"):
                factor = Fraction(chance.choice([*range(-28, -5), *range(6, 29)]), 100)
                if n.hedge:
                    factor = factor + Fraction(1, 10) * (1 if factor > 0 else -1)
                new = form.round(n.true * (1 + factor))
            elif how == "swapped digits":
                digits = [ch for ch in form.digits(right) if ch.isdigit()]
                if n.hedge or form.word:
                    return False
                places = [i for i in range(len(digits) - 1) if digits[i] != digits[i + 1] and not (i == 0 and digits[1] == "0")]  # fmt: skip
                if not places:
                    return False
                i = chance.choice(places)
                digits[i], digits[i + 1] = digits[i + 1], digits[i]
                new = Fraction(int("".join(digits)), 10**form.decimals) * (1 if right >= 0 else -1)
            elif how == "bad rounding":
                exact = n.true * form.factor
                if n.hedge or form.kind == "count" or abs(right) < 20 * step:
                    return False
                new = right + step if exact > right else right - step
            elif how == "left-out rows included":
                new = form.round(self.true(truth.with_everything(n.calc)))
            elif how == "wrong period":
                first = n.calc.parts[0].rows.months
                if n.calc.formula != "value" or len(first) != self.p.length:
                    return False
                other = self.q if first == self.p.months else self.p
                new = form.round(self.true(truth.with_rows(n.calc, months=other.months)))
            elif how == "wrong place or product":
                if not n.choices or n.calc.formula not in ("value", "share"):
                    return False
                rows = n.calc.parts[0].rows
                other_name = chance.choice(n.choices)
                where = tuple((k, other_name if k == n.column else v) for k, v in rows.where)
                new = form.round(self.true(truth.with_rows(n.calc, where=where)))
            needed = Fraction(12, 100) * abs(right) if n.hedge else 2 * step
            if how not in ("bad rounding", "swapped digits") and abs(new - right) < needed:
                return False
            if new == right or not new or (new > 0) != (right > 0) or (form.word and new > 12):
                return False
        n.printed, n.mistake = new, how
        return True

    # putting it together

    def write(self) -> Report:
        chance, say = self.chance, self.say
        claims = self.claims()
        blocks: list[str | list[list[str]]] = ["# " + say("title"), "## " + say("first")]
        blocks.append(claims.pop("total")())  # type: ignore[arg-type]
        margin = claims.pop("margin")
        define = []
        if not self.agreed:
            define.append(say("define"))
        names = list(claims)
        chance.shuffle(names)
        texts = [margin() or ""] if (with_margin := chance.random() < 0.75) else []
        if with_margin:
            define.append(say("define_margin"))
        blocks[-1] = f"{blocks[-1]} {' '.join(define)}".strip()
        aim = 15 + chance.randrange(-2, 3)
        while len(self.numbers) < aim and names:
            texts.append(claims[names.pop()]() or "")
        texts = [t for t in texts if t] + [self.outside() for _ in range(chance.choice([1, 1, 2]))]
        if chance.random() < 0.4:
            texts.append(self.forecast())
        texts += chance.sample(self.wording["filler"], 2)
        body, last = texts[: len(texts) // 2], texts[len(texts) // 2 :]
        blocks += ["## " + say("second"), *paragraphs(body, chance)]
        row, table = self.table()
        blocks += [say("table", row=row), table]
        blocks += ["## " + say("third"), *paragraphs(last, chance)]
        self.plant()
        return self.finish([b for b in blocks if b])

    def finish(self, blocks: list[str | list[list[str]]]) -> Report:
        report = Report(self.name, self.c, self.p, self.split, numbers=self.numbers)
        out = io.StringIO()
        plainly: list[str | list[list[str]]] = []

        def put(text: str) -> str:
            """The text with its numbers printed, noting where each one stands."""
            start = out.tell()
            done = ""
            for piece in re.split(r"(\ue000\d+\ue001|<[^<>|]+\|[^<>|]+>)", text):
                if piece.startswith("\ue000"):
                    n = self.numbers[int(piece[1:-1])]
                    shown = -n.printed if n.flipped and n.form.signed else n.printed
                    digits = n.form.digits(shown)
                    if n.form.word and (not done or done.endswith((". ", ": "))) and start == out.tell():  # fmt: skip
                        digits = cap(digits)
                    before = n.form.sign(shown) + n.form.before
                    if not done or done.endswith(". "):
                        before = cap(before)
                    done += before
                    report.shown.append(
                        entry(n, len(report.shown), digits, start + len(done), before)
                    )
                    report.shown[-1]["n"] = int(piece[1:-1])
                    report.meant.append(n.calc)
                    done += digits + n.form.after
                elif piece.startswith("<"):
                    id, words = piece[1:-1].split(":")
                    up, down = words.split("|")
                    n = self.numbers[int(id)]
                    n.word = up if ((n.true or 0) > 0) != n.flipped else down
                    done += n.word
                else:
                    done += piece
            out.write(done)
            return done

        for block in blocks:
            if isinstance(block, str):
                plainly.append(put(block))
                out.write("\n\n")
                continue
            table = []
            for i, line in enumerate(block):
                cells = []
                for text in line:
                    out.write("| ")
                    cells.append(put(text))
                    out.write(" ")
                out.write("|\n" + ("|" + " --- |" * len(line) + "\n" if i == 0 else ""))
                table.append(cells)
            plainly.append(table)
            out.write("\n")
        report.text = out.getvalue()
        for e in report.shown:
            e["direction_word"] = self.numbers[e.pop("n")].word
            assert report.text[e["at"] :].startswith(e["digits"]), e
        self.save(report, plainly)
        return report

    def save(self, report: Report, blocks: list[str | list[list[str]]]) -> None:
        from .files import as_docx, as_pdf, as_xlsx

        folder = self.into / self.name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.md").write_text(report.text, encoding="utf-8")
        if self.format == "docx":
            (folder / "report.docx").write_bytes(as_docx(blocks))
        elif self.format == "pdf":
            (folder / "report.pdf").write_bytes(as_pdf(blocks))
        for name, content in self.files.items():
            (folder / f"{name}.csv").write_bytes(content)
        if self.c.currency == "USD":
            (folder / f"{self.c.table}.xlsx").write_bytes(as_xlsx(self.files[self.c.table], self.c.table))  # fmt: skip
        (folder / "setup.yaml").write_text(self.setup(), encoding="utf-8")
        facts = {
            "report": f"report.{self.format}",
            "data": [f"{n}.{'xlsx' if self.c.currency == 'USD' else 'csv'}" for n in self.files],
            "company": self.c.name, "period": self.p.full, "terms_in_setup": self.agreed,
            "numbers": report.shown,
        }  # fmt: skip
        (folder / "truth.json").write_text(json.dumps(facts, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")  # fmt: skip

    def setup(self) -> str:
        c = self.c
        lines = [
            f"company: {c.name}", f"fiscal_year_starts: {MONTHS[c.fiscal - 1]}",
            f"number_style: {c.style}", "amounts:", f"  currency: {c.currency}", "  scale: units",
        ]  # fmt: skip
        if self.agreed:
            out = ", ".join(name for name, _ in c.bad)
            lines.append("definitions:")
            for name, column, also in ((c.term, c.money, c.also), (c.unit_word, c.units, ())):
                lines += [
                    f"  - name: {name}", *([f"    synonyms: [{', '.join(also)}]"] if also else []),
                    "    function: sum", f"    column: {column}", "    filters:",
                    f'      - {{ column: {c.status}, op: "!=", values: [{out}] }}',
                ]  # fmt: skip
        return "\n".join(lines) + "\n"


def cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def paragraphs(texts: list[str], chance: random.Random) -> Iterator[str]:
    """Two or three sentences together, and now and then a list."""
    rest = list(texts)
    chance.shuffle(rest)
    while rest:
        size = chance.choice([2, 2, 3])
        yield " ".join(rest[:size])
        rest = rest[size:]


def entry(n: Number, index: int, digits: str, at: int, before: str) -> dict[str, Any]:
    exact = None if n.true is None else n.true * n.form.factor
    return {
        "index": index, "at": at, "digits": digits, "text": before + digits + n.form.after, "after": n.form.after,
        "role": n.role, "mistake": n.mistake, "hedge": n.hedge,
        "true": None if exact is None else f"{float(exact):.6f}",
        "true_in_single_units": None if n.true is None else str(n.true),
        "in_table_total": n.total,
        "calc": describe(n.calc) if n.calc else "",
    }  # fmt: skip


def describe(calc: Calc) -> str:
    def rows_of(r: Rows) -> str:
        span = f"{r.months[0][0]}-{r.months[0][1]:02d} to {r.months[-1][0]}-{r.months[-1][1]:02d}"
        only = [f"{k} = {v}" for k, v in r.where] + [f"{k} not {v}" for k, v in r.leave_out]
        if r.above:
            only.append(f"{r.above[0]} > {r.above[1]}")
        return "; ".join([f"{r.table} {span}", *only])

    parts = [
        f"{a.how} {a.column}{' - ' + a.minus if a.minus else ''} [{rows_of(a.rows)}]"
        for a in calc.parts
    ]
    return f"{calc.formula}: " + " | ".join(parts)


# The two sets -----------------------------------------------------------------------------------

# company, first month, length, format, how many mistakes, terms in the setup file
PLANS: dict[str, list[tuple[str, Month, int, str, int, bool]]] = {
    "dev": [
        ("alderwick", (2026, 4), 3, "md", 5, False), ("tarnbrook", (2026, 7), 3, "docx", 4, False),
        ("indravan", (2026, 7), 3, "md", 6, True), ("alderwick", (2026, 8), 1, "pdf", 7, True),
        ("tarnbrook", (2026, 1), 6, "md", 5, True), ("indravan", (2026, 4), 6, "docx", 5, False),
        ("alderwick", (2026, 7), 3, "md", 0, False), ("tarnbrook", (2026, 9), 1, "md", 8, False),
    ],
    "final": [
        ("alderwick", (2026, 1), 3, "md", 5, False), ("tarnbrook", (2026, 4), 3, "md", 4, True),
        ("indravan", (2026, 4), 3, "docx", 6, False), ("alderwick", (2026, 7), 3, "pdf", 5, True),
        ("tarnbrook", (2026, 7), 3, "docx", 0, False), ("indravan", (2026, 7), 3, "md", 7, False),
        ("alderwick", (2026, 6), 1, "md", 5, False), ("tarnbrook", (2026, 7), 6, "md", 5, False),
        ("indravan", (2026, 1), 3, "md", 6, True), ("alderwick", (2026, 1), 6, "docx", 4, False),
        ("tarnbrook", (2026, 10), 1, "pdf", 5, True), ("indravan", (2026, 10), 1, "md", 8, True),
        ("alderwick", (2026, 10), 3, "md", 5, True), ("tarnbrook", (2026, 10), 3, "md", 5, False),
        ("indravan", (2026, 4), 6, "md", 6, False), ("indravan", (2025, 10), 3, "docx", 4, False),
    ],
    # an extra test in the development wording: does the size of the data matter?
    "larger": [
        ("alderwick", (2026, 4), 3, "md", 5, False), ("tarnbrook", (2026, 7), 3, "md", 5, False),
        ("indravan", (2026, 7), 3, "md", 5, False), ("alderwick", (2026, 7), 3, "md", 5, False),
    ],
    "largest": [
        ("alderwick", (2026, 4), 3, "md", 5, False), ("tarnbrook", (2026, 7), 3, "md", 5, False),
        ("indravan", (2026, 7), 3, "md", 5, False), ("alderwick", (2026, 7), 3, "md", 5, False),
    ],
}  # fmt: skip
SEED = {"dev": 41_000, "final": 87_000, "larger": 123_000, "largest": 154_000}
TIMES = {"larger": 10, "largest": 40}  # so many times the rows


def build(split: str, into: Path, first_seed: int = 0) -> list[Report]:
    """All reports of a set. Slips take turns, so that every kind is planted about equally often."""
    queue: list[str] = []
    out = []
    for i, (key, first, length, format, wanted, agreed) in enumerate(PLANS[split], 1):
        company = COMPANIES[key]
        while len(queue) < wanted + len(MISTAKES):
            queue += MISTAKES
        for attempt in range(200):  # another draw when a slip is not possible in this report
            seed = (first_seed or SEED[split]) + i * 1000 + attempt
            writer = Writer(
                f"{i:02d}-{key}", company, Period(first, length, company.fiscal), split,
                format, seed, queue[:wanted], agreed, into,
            )  # fmt: skip
            try:
                out.append(writer.write())
            except LookupError:
                continue
            break
        else:
            raise SystemExit(f"Report {i} could not be made.")
        queue = queue[wanted:]
    return out


def checksum(folder: Path) -> str:
    """Of every file in a set, so that a change after the final run can't go unnoticed."""
    total = hashlib.sha256()
    for path in sorted(folder.rglob("*")):
        if path.is_file():
            content = hashlib.sha256(path.read_bytes()).hexdigest()
            total.update(f"{path.relative_to(folder).as_posix()} {content}\n".encode())
    return total.hexdigest()


def main() -> None:
    split = sys.argv[1]
    reports = build(split, HERE / "sets" / split)
    entries = [e for r in reports for e in r.shown]
    print(f"{len(reports)} reports, {len(entries)} numbers")
    print(Counter(e["role"] for e in entries), Counter(e["mistake"] for e in entries))
    print("checksum", checksum(HERE / "sets" / split))


if __name__ == "__main__":
    main()
