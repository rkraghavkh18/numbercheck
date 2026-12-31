"""The periods that a report names, and whether a calculation uses one of them.

Claude chooses the dates of every calculation, and with enough dates to choose from, some choice
fits almost any figure. So the period has to stand in the report: beside the figure, or anywhere
else when its sentence names none. Two periods are the same when they pick the same rows.
"""

from __future__ import annotations

import calendar
import datetime as dt
import re
from bisect import bisect_left, bisect_right
from collections.abc import Iterable
from functools import lru_cache
from typing import NamedTuple

from .data_model import Column, Table
from .data_reader import read_cell_date
from .document import Span
from .engine import Check
from .errors import NumberCheckError
from .explain import filter_text
from .finder import Figure
from .periods import Period, read_period, shift
from .recipe import Filter, Part, Recipe, one_line
from .setup_file import Setup
from .store import qi

PERIODS = ("a date", "a month", "a period", "a year")  # what the finder calls them

# Reading periods ---------------------------------------------------------------------------------


class Open(NamedTuple):
    """A period without its year: "Q2", "August" or "14 August"."""

    month: int
    months: int
    day: int = 0
    last: int = 0


class Named(NamedTuple):
    """One place in a text that names a period, with everything it can mean."""

    start: int
    end: int
    known: frozenset[Period]
    open: frozenset[Open]
    joined: bool = False  # to the one before it, as in "April to June 2026"


_SHORT = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
_MONTH = (
    r"(?P<month>January|February|March|April|May|June|July|August|September|October|November|"
    r"December|(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)(?![a-z])\.?|"
    r"JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER|"
    r"(?:JAN|FEB|MAR|APR|JUN|JUL|AUG|SEPT?|OCT|NOV|DEC)(?![A-Z])\.?)"
)
_FOUR = r"(?:19|20)\d\d"
_TH = r"(?:st|nd|rd|th)?"
_TO = r"\s*(?:[-–—]|to|and)\s*"
_YEAR = (
    r"(?:(?P<fiscal>(?i:FY|F\.Y\.|AY|fiscal(?:\s+year)?|financial\s+year))\s*[-'’]?\s*"
    rf"(?P<y1>{_FOUR}|\d\d)|(?P<calendar>(?i:CY|calendar\s+year))\s*[-'’]?\s*(?P<y2>{_FOUR}|\d\d)|"
    rf"(?P<y3>{_FOUR})|(?<!\w)['’](?P<y4>\d\d))(?:\s?[-/–]\s?(?P<to>{_FOUR}|\d\d))?"
)
_OF_YEAR = rf"(?:[\s,/(-]*(?i:of\s+)?{_YEAR}|(?P<short>\d\d))?"
_NTH = {"first": 1, "second": 2, "third": 3, "fourth": 4, "1st": 1, "2nd": 2, "3rd": 3, "4th": 4}
_COUNTED = "|".join(_NTH)
_BEFORE, _AFTER = r"(?<![\w.,/-])", r"(?![\w%]|[.,]\d)"
_PATTERNS = [
    re.compile(pattern + _AFTER)
    for pattern in (
        rf"{_BEFORE}(?P<y>{_FOUR})[-/.](?P<m>\d\d?)[-/.](?P<d>\d\d?)",
        rf"{_BEFORE}(?P<a>\d\d?)([-/.])(?P<b>\d\d?)\2(?P<y>{_FOUR}|\d\d)",
        rf"{_BEFORE}(?:(?P<first>\d\d?){_TH}{_TO})?(?P<d>\d\d?){_TH}[\s-]+(?:of\s+)?{_MONTH}"
        rf"(?:[\s,-]+(?P<y>{_FOUR})|\s*['’](?P<yy>\d\d)|-(?P<yd>\d\d))?",
        rf"(?<!\w){_MONTH}\s+(?P<first>\d\d?){_TH}(?:{_TO}(?P<d>\d\d?){_TH})?(?:,?\s+(?P<y>{_FOUR}))?",
        rf"(?<!\w){_MONTH}(?:[\s,-]*(?P<y>{_FOUR})|\s*['’](?P<yy>\d\d)|-(?P<yd>\d\d))?",
        rf"{_BEFORE}(?P<y>{_FOUR})-(?P<m>0[1-9]|1[0-2])",
        rf"(?<![\w.,])(?:Q(?P<q1>[1-4])|(?P<q2>[1-4])Q|(?i:(?P<q3>{_COUNTED})[\s-]+quarter)){_OF_YEAR}",
        rf"(?<![\w.,])(?:H(?P<h1>[12])|(?P<h2>[12])H|(?i:(?P<h3>first|second|1st|2nd)[\s-]+half)){_OF_YEAR}",
        rf"(?<![\w.,])(?P<n>3|6|9|12)M{_OF_YEAR}",
        rf"(?<![\w.,]){_YEAR}",
    )
]
_LISTED = re.compile(r"\s*(?:,|,?\s*(?:and|or|to|[-–—&]))\s*", re.IGNORECASE)
_JOINED = re.compile(r"\s*(?:[-–—]|to|until|till|through|and)\s*(?:the\s+)?", re.IGNORECASE)


def _whole(year: int, month: int, months: int) -> Period:
    """Whole months. A month over 12 counts on into the next year."""
    at = year * 12 + month - 1
    first = dt.date(at // 12, at % 12 + 1, 1)
    return shift(Period(first, first, months), 0)


def _days(year: int, month: int, first: int, last: int) -> set[Period]:
    try:
        a, b = dt.date(year, month, first), dt.date(year, month, last)
    except ValueError:
        return set()
    return {Period(a, b, 0)} if a <= b else set()


def _full(year: str) -> int:
    return int(year) if len(year) == 4 else 2000 + int(year)


@lru_cache(maxsize=4096)
def _near(open: Open, day: dt.date) -> set[Period]:
    """The last such period that had begun by that day, and the next one."""
    found = {
        p
        for year in range(day.year - 2, day.year + 3)
        for p in (
            _days(year, open.month, open.day, open.last)
            if open.day
            else [_whole(year, open.month, open.months)]
        )
    }
    before, after = {p for p in found if p.first <= day}, {p for p in found if p.first > day}
    return {max(before), min(after)} if before and after else found


class Reader:
    """Reads the periods in a text, with the fiscal year of the setup."""

    def __init__(self, setup: Setup, fiscal: bool = False) -> None:
        """`fiscal` when the report counts in fiscal years, so its Q2 is never the calendar's."""
        start = setup.fiscal_year_starts
        # When it isn't known, "Q2" is only sure to be the calendar's, but any year may be meant.
        self.starts = [start or 1]
        self.years = [start] if start else range(1, 13)
        self.back = setup.fiscal_year_named_after == "end"
        self.fiscal = fiscal

    def _years(self, found: dict[str, str | None]) -> set[tuple[int, int]]:
        """The first months of the years that can be meant."""
        text = found["y1"] or found["y2"] or found["y3"] or found["y4"] or found.get("short")
        if not text:
            return set()
        year = _full(text)
        part = any(v for k, v in found.items() if k[0] in "qhn")
        starts = self.starts if part else self.years
        begins = {(year, s) for s in starts}
        if found["to"]:  # FY2026-27
            return begins
        named = {(year - (self.back and s != 1), s) for s in starts}
        if found["fiscal"]:
            return named
        return {(year, 1)} if found["calendar"] else {(year, 1)} | named | begins

    def _part_of_year(self, found: dict[str, str | None]) -> tuple[set[Period], set[Open]]:
        offset, months = 0, int(found.get("n") or 12)
        for letter, size in (("q", 3), ("h", 6)):
            for nth in (v for k, v in found.items() if k[0] == letter and v):
                offset, months = size * (_NTH.get(nth.lower()) or int(nth)) - size, size
        if years := self._years(found):
            return {_whole(y, s + offset, months) for y, s in years}, set()
        starts = {*self.starts, *([] if self.fiscal else [1])}
        return set(), {Open((s - 1 + offset) % 12 + 1, months) for s in starts}

    def _meaning(self, m: re.Match[str]) -> tuple[set[Period], set[Open]]:
        found = m.groupdict()
        year = found.get("y") or found.get("yy") or found.get("yd")
        if a := found.get("a"):  # 03/07/2026, whichever comes first
            return {
                p
                for month, day in ((a, found["b"]), (found["b"], a))
                for p in _days(_full(year or ""), int(month), int(day), int(day))
            }, set()
        if name := found.get("month"):
            month = _SHORT.index(name[:3].lower()) + 1
            last = found.get("d") or found.get("first")
            if last:
                first = int(found.get("first") or last)
                if year:
                    return _days(_full(year), month, first, int(last)), set()
                real = _days(2024, month, first, int(last))
                return set(), {Open(month, 0, first, int(last))} if real else set()
            return ({_whole(_full(year), month, 1)}, set()) if year else (set(), {Open(month, 1)})
        if text := found.get("m"):
            if day := found.get("d"):
                return _days(int(year or 0), int(text), int(day), int(day)), set()
            known = {_whole(int(year or 0), int(text), 1)}
            if int(text) == (int(year or 0) + 1) % 100:  # 2011-12
                known |= {_whole(int(year or 0), s, 12) for s in self.years}
            return known, set()
        return self._part_of_year(found)

    def read(self, text: str) -> list[Named]:
        taken = bytearray(len(text))
        found: list[Named] = []
        for pattern in _PATTERNS:
            for m in pattern.finditer(text):
                if not any(taken[m.start() : m.end()]):
                    known, open = self._meaning(m)
                    if known or open:
                        taken[m.start() : m.end()] = b"\x01" * (m.end() - m.start())
                        found.append(Named(m.start(), m.end(), frozenset(known), frozenset(open)))
        found.sort()
        for i in range(1, len(found)):
            if _JOINED.fullmatch(text, found[i - 1].end, found[i].start):
                found[i] = found[i]._replace(joined=True)
        return found


# The words around a figure -----------------------------------------------------------------------

_EARLIER = r"(?:last|previous|prior|preceding|earlier|ago|before|same)"
_YEAR_BEFORE = re.compile(
    rf"\b{_EARLIER}\W+(?:\w+\W+)?years?\b|\byears?\W+(?:ago|earlier|before|on\W+year)\b|"
    r"\b(?:yoy|LY|PY)\b",
    re.IGNORECASE,
)
_ONE_BEFORE = re.compile(
    rf"\b{_EARLIER}\b|\b(?:previously|qoq|mom|from)\b|\b(?:month|quarter)\W+on\W+(?:month|quarter)\b",
    re.IGNORECASE,
)
_UNITS = {
    1: re.compile(r"\bmonth(?:ly)?\b", re.IGNORECASE),
    3: re.compile(r"\bquarter(?:ly)?\b", re.IGNORECASE),
    6: re.compile(r"\bhalf\b", re.IGNORECASE),
    12: re.compile(r"\b(?:year(?:ly)?|annual(?:ly)?)\b", re.IGNORECASE),
}
_TOTAL = re.compile(r"\W*(?:grand\W+|sub\W*)?(?:totals?|sum|all|together)\b", re.IGNORECASE)
_WEEK = re.compile(r"\bweek\b", re.IGNORECASE)
_LONGER = re.compile(
    r"\b(?:to\W+date|ytd|ltm|ttm|so\W+far|since|cumulative(?:ly)?|until|through|onwards?|as\W+(?:of|at)|"
    r"end|ended|ending|months|weeks|days)\b",
    re.IGNORECASE,
)
_ALWAYS = re.compile(
    r"\b(?:ever|to\W+date|so\W+far|since|all\W+time|in\W+total|altogether|now|today|currently|"
    r"at\W+present|as\W+(?:of|at))\b",
    re.IGNORECASE,
)
# "up 5% on Q1" and "from 834 in Q1" name what is compared with, not the figure's own period
_COMPARED = re.compile(
    r"\b(?:from|than|against|versus|vs|since|after|before|until|unlike|compared|despite)\b"
    r"(?:\W+\w[\w.,]*){0,5}\W*$|"
    r"\b(?:on|over|with|to|above|below|like)(?:\W+(?:the|that|those|its|our|an?|in|of|same|level))*\W*$",
    re.IGNORECASE,
)
_APART = re.compile(
    r"[,;:()]|\s[–—-]\s|\b(?:and|but|or|yet|while|whereas|than|from|against|versus|vs|on|over|above|"
    r"below|since|after|before|until|by|to|through|compared|with)\b",
    re.IGNORECASE,
)
_TURNS = re.compile(r";|\b(?:but|yet|while|whereas|now|then|before|after)\b", re.IGNORECASE)
_OPENING = re.compile(r"\W*(?:in|for|during|throughout|over)\W+(?:the\W+)?", re.IGNORECASE)


def _belongs(sentence: str, f: Figure, start: int, n: Named, figures: list[Figure]) -> int:
    """Whether a period in the sentence is the figure's own: "₹4.57 crore in Q2", "In Q2, …". In
    doubt it isn't (0), because then the title counts as well. 2 when no other figure and no other
    clause stands between them, so that the rest of the sentence is about other periods."""
    a, b = f.start - start, f.end - start
    between = sentence[b : n.start] if n.start >= b else sentence[n.end : a]
    others = any(min(f.end, n.start + start) <= x.start < max(f.start, n.start + start)
                 for x in figures if x.id != f.id)  # fmt: skip
    apart = _APART.search(between)
    if n.start >= b:
        share = f.unit == "percent" or f.kind == "claim"  # "5% of Q1 sales"
        return 0 if others or apart or (share and re.search(r"\bof\b", between)) else 2
    if _OPENING.fullmatch(sentence, 0, n.start) and not _TURNS.search(between):
        return 1 if others else 2
    return 0 if others or apart or _COMPARED.search(sentence[: n.start]) else 2


class _Place(NamedTuple):
    """What is said about the period where a figure stands."""

    words: str
    named: list[Named]
    own: str  # the period that is the figure's own, in the report's words
    in_table: bool
    mine: list[Named]  # the same as objects, where that is certain


# The dates of a calculation ------------------------------------------------------------------------

Rows = tuple[int, int]  # from which to which of a column's different dates, in order


class _Axis(NamedTuple):
    """The different dates or periods in a column, in order."""

    firsts: list[dt.date]
    lasts: list[dt.date]
    texts: dict[str, Period]  # for a text column with periods such as "Jul-26"

    def rows(self, p: Period) -> Rows:
        return bisect_left(self.firsts, p.first), bisect_right(self.lasts, p.last)


class _Used(NamedTuple):
    """The dates that one part uses by one column."""

    rows: list[Rows]  # one for each value
    words: str = ""  # empty when it uses all dates
    edges: tuple[int, ...] = ()  # when it only says from or up to: where that cuts
    left_out: tuple[Rows, ...] = ()
    odd_days: bool = False  # it picks days, not months or longer
    values: frozenset[str] = frozenset()

    @property
    def merged(self) -> list[Rows]:
        return _merged(self.rows)


def _merged(rows: Iterable[Rows]) -> list[Rows]:
    out: list[Rows] = []
    for a, b in sorted(rows):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        elif a < b:
            out.append((a, b))
    return out


def _is_named(used: _Used, options: set[Rows], parts: set[Rows]) -> bool:
    """Whether a calculation's dates are one of the options, or put together from the `parts`.
    Those stand with the figure: a list of months elsewhere would allow any choice of them."""
    if not all(x in options for x in used.left_out):
        return False
    if len(used.merged) == 1 and used.merged[0] in options:
        return True
    if used.edges:
        cuts = {x for rows in (options if len(used.edges) == 1 else parts) for x in rows}
        return all(x in cuts for x in used.edges)
    return bool(parts) and all(
        _merged(x for x in parts if a <= x[0] and x[1] <= b) == [(a, b)] for a, b in used.merged
    )


class Timing:
    """Compares the dates of every calculation with the periods in the report."""

    def __init__(self, check: Check) -> None:
        self.check = check
        report, found = check.report, check.findings
        self.reader = Reader(
            check.setup,
            re.search(r"\bFY|\bfiscal|\bfinancial\s+year", report.text, re.I) is not None,
        )
        text = list(report.text)
        others = [(x.start, x.end) for x in found.not_figures if x.reason not in PERIODS]
        others += [(x.start, x.end) for x in found.unread]
        for start, end in [*others, *((x.start, x.end) for x in found.figures)]:
            text[start:end] = " " * (end - start)  # these are no periods
        self.text = "".join(text)
        self.all = self.reader.read(self.text)
        self.starts = [n.start for n in self.all]
        self._axes: dict[tuple[str, str], _Axis | None] = {}
        self._anywhere: dict[frozenset[dt.date], set[Period]] = {}
        self._places: dict[str, _Place] = {}
        self.above: list[list[Span]] = []  # for each block: the title and the headings over it
        path: dict[int, Span] = {}
        for i, block in enumerate(report.blocks):
            if block.kind == "heading" or not i:
                level = block.level if path else 0  # the title stays above everything
                path = {k: v for k, v in path.items() if k < max(1, level)}
                path[level] = Span(block.start, block.end)
            self.above.append(list(path.values()))

    def _within(self, span: Span) -> list[Named]:
        return self.all[bisect_left(self.starts, span.start) : bisect_left(self.starts, span.end)]

    # what the report says

    def headings(self, f: Figure) -> str:
        spans = self.above[f.block] if f.block < len(self.above) else []
        return "\n".join(self.check.report.part(x) for x in spans)

    def _above(self, f: Figure) -> list[Named]:
        """The periods in the title and in the headings over a figure."""
        spans = self.above[f.block] if f.block < len(self.above) else []
        return [n for x in spans for n in self._within(x)]

    def place(self, f: Figure) -> _Place:
        if f.id not in self._places:
            self._places[f.id] = self._cell(f) if f.row >= 0 else self._sentence(f)
        return self._places[f.id]

    def _sentence(self, f: Figure) -> _Place:
        text = self.check.report.text[f.sentence.start : f.sentence.end]
        named = [n._replace(start=n.start - f.sentence.start, end=n.end - f.sentence.start)
                 for n in self._within(f.sentence)]  # fmt: skip
        near = [x for x in self.check.findings.figures if x.sentence == f.sentence]
        sure = [_belongs(text, f, f.sentence.start, n, near) for n in named]
        own = " and ".join(
            [text[n.start : n.end] for n, x in zip(named, sure, strict=True) if x][:2]
        )
        for order in (range(1, len(named)), range(len(named) - 1, 0, -1)):
            for i in order:  # in "July, August and September" they belong together
                if _LISTED.fullmatch(text, named[i - 1].end, named[i].start):
                    sure[i - 1] = sure[i] = max(sure[i - 1], sure[i])
        mine = [n for n, x in zip(named, sure, strict=True) if x] if 2 in sure else []
        return _Place(text, named, own, False, mine)

    def _cell(self, f: Figure) -> _Place:
        """The words of a table for one of its figures: its header, its label, and the other cells
        above it and to the left of it that hold no figure."""
        report = self.check.report
        rows = report.blocks[f.block].rows
        filled = {(x.row, x.column) for x in self.check.findings.figures if x.block == f.block}
        cells = [(r, f.column) for r in range(f.row)] + [(f.row, c) for c in range(f.column)]
        texts = [f.column_header, f.row_label]
        texts += [report.part(rows[r][c]) for r, c in cells if c < len(rows[r]) and (r, c) not in filled]  # fmt: skip
        named = self._sum_of([report.part(row[0]) for row in rows[: f.row] if row], f.row_label)
        named += self._sum_of([report.part(x) for x in rows[0][: f.column]], f.column_header)
        own = []
        for text in dict.fromkeys(texts):
            found = self.reader.read(text)
            named += found
            own += [text[n.start : n.end] for n in found if not _COMPARED.search(text[: n.start])]
        return _Place(
            " | ".join([*texts, *(report.part(x) for x in rows[0][:1])]),
            named,
            " and ".join(own[:2]),
            True,
            [],
        )

    def _sum_of(self, labels: list[str], label: str) -> list[Named]:
        """The period of a row or column "Total" after some with a period each, such as months."""
        if not _TOTAL.match(label):
            return []
        read = [found[0] for x in labels if len(found := self.reader.read(x)) == 1]
        if len(read) < 2:
            return []
        first, last = read[0], read[-1]
        known = {Period(p.first, q.last, -1) for p in first.known for q in last.known if p <= q}
        open = {Open(p.month, (q.month + q.months - p.month - 1) % 12 + 1)
                for p in first.open for q in last.open if p.months and q.months}  # fmt: skip
        return [Named(0, 0, frozenset(known), frozenset(open))]

    def _meant(self, named: list[Named], days: Iterable[dt.date]) -> set[Period]:
        """What the named periods can mean. One without a year is taken near the given days."""
        out: set[Period] = set()
        before: Named | None = None
        for n in named:
            here = {*n.known, *(p for o in n.open for day in days for p in _near(o, day))}
            out |= here
            if n.joined and before:  # "April to June 2026" is also one period
                for p in here:
                    firsts = {*before.known, *(q for o in before.open for q in _near(o, p.last))}
                    out |= {Period(q.first, p.last, -1) for q in firsts if q.first <= p.first}
            before = n
        return out

    def _earlier(self, base: set[Period], words: str) -> set[Period]:
        """The named periods, and those before them when the words say so."""
        out = set(base)
        if _ONE_BEFORE.search(words):
            out |= {shift(p, -p.months) for p in out if p.months > 0}
        if _YEAR_BEFORE.search(words):
            out |= {shift(p, -12) for p in out if p.months > 0}
        return out

    def _implied(self, base: set[Period], words: str) -> set[Period]:
        """The periods that words such as "last year", "the quarter ended" or "to date" make of
        the named ones."""
        out = set(base)
        for months, unit in _UNITS.items():
            if not unit.search(words):
                continue
            for p in base:
                at, end = (d.year * 12 + d.month - 1 for d in (p.first, p.last))
                back = months if p.months else 2 * months  # a report's date follows its period
                out |= {
                    _whole(0, k + 1, months)
                    for k in range(at - back + 1, end + 1)
                    for s in {*self.reader.starts, 1}
                    if (k + 1 - s) % months == 0
                }
        out = self._earlier(out, words)
        if _WEEK.search(words):  # "the week of 6 July", "the last week of September"
            week = dt.timedelta(days=6)
            out |= {Period(p.first, p.first + week, -1) for p in base}
            out |= {Period(p.last - week, p.last, -1) for p in base}
        if _LONGER.search(words):
            for p in base:
                at, end = (d.year * 12 + d.month for d in (p.first, p.last))
                out |= {Period(_whole(0, end - k, 1).first, p.last, -1) for k in range(24)}
                out |= {Period(p.first, _whole(0, at + k, 1).last, -1) for k in range(24)}
                out |= {Period(dt.date.min, p.last, -1), Period(p.first, dt.date.max, -1)}
        return out

    # what the calculation uses

    def _axis(self, table: Table, column: Column) -> _Axis | None:
        key = (table.name, column.name)
        if key not in self._axes:
            self._axes[key] = self._read_axis(table, column)
        return self._axes[key]

    def _read_axis(self, table: Table, column: Column) -> _Axis | None:
        if column.kind == "date":
            name = qi(column.name)
            found = self.check.store.rows(
                f"SELECT DISTINCT {name} FROM {qi(table.name)} "  # noqa: S608 - quoted names
                f"WHERE {name} IS NOT NULL ORDER BY 1"
            )
            days = [row[0] for row in found]
            return _Axis(days, days, {}) if days else None
        if column.kind != "text" or not column.values or len(column.values) != column.distinct:
            return None
        texts: dict[str, Period] = {}
        for value in column.values:
            read = self.reader.read(value.strip())
            whole = len(read) == 1 and read[0].end - read[0].start == len(value.strip())
            if not whole or len(read[0].known) != 1:
                return None
            texts[value] = next(iter(read[0].known))
        periods = sorted(set(texts.values()))
        return _Axis([p.first for p in periods], [p.last for p in periods], texts)

    def _period(self, axis: _Axis, value: str) -> Period | None:
        if axis.texts:
            return axis.texts.get(value)
        try:
            return read_period(value, self.check.setup)
        except NumberCheckError:
            iso = read_cell_date(value, "")
            return (
                Period(dt.date.fromisoformat(iso), dt.date.fromisoformat(iso), 0) if iso else None
            )

    def _used(self, table: Table, part: Part) -> dict[str, _Used]:
        """The dates of a part, for each of its table's columns with dates that it uses."""
        out: dict[str, _Used] = {}
        for column in table.columns:
            filters = [f for f in part.filters if f.column == column.name]
            if filters and (axis := self._axis(table, column)):
                if (used := self._cut(axis, filters)) is None:
                    return {}  # it can't be calculated, and that is said elsewhere
                out[column.name] = used
        return out

    def _cut(self, axis: _Axis, filters: list[Filter]) -> _Used | None:
        size = len(axis.firsts)
        low, high = 0, size
        rows: list[Rows] = []
        edges: list[int] = []
        left_out: list[Rows] = []
        odd = False
        for f in filters:
            for value in f.values:
                p = self._period(axis, value) if isinstance(value, str) else None
                if p is None:
                    return None
                odd = odd or p.months == 0
                a, b = axis.rows(p)
                if f.op in ("=", "in"):
                    rows.append((a, b))
                elif f.op == "!=":
                    left_out.append((a, b))
                else:
                    edges.append(a if f.op in (">=", "<") else b)
                    if f.op in (">=", ">"):
                        low = max(low, edges[-1])
                    else:
                        high = min(high, edges[-1])
        picked = [(max(a, low), min(b, high)) for a, b in rows or [(0, size)]]
        words = ", ".join(filter_text(f, self.check.setup, str) for f in filters)
        return _Used(
            rows=[r for r in picked if r[0] < r[1]],
            words=one_line(words, 160),
            edges=() if rows else tuple(edges),
            left_out=tuple(left_out),
            odd_days=odd,
            values=frozenset(f"{f.op}{v}" for f in filters for v in f.values),
        )

    def same_dates(self, table: Table, column: str, a: Part, b: Part) -> bool:
        one, two = (self._used(table, p).get(column) for p in (a, b))
        return (
            one is not None
            and two is not None
            and one.merged == two.merged
            and one.left_out == two.left_out
        )

    # comparing the two

    def _days(self, *named: list[Named], latest: dt.date) -> frozenset[dt.date]:
        """The days near which a period without a year is looked for. The year stands beside the
        figure, in a heading or elsewhere in the report, or else only in the data."""
        for group in named:
            if lasts := {p.last for n in group for p in n.known}:
                return frozenset({*lasts, *(min(x, latest) for x in lasts)})
        return frozenset({latest})

    def _scopes(
        self, f: Figure, place: _Place, latest: dt.date, first: bool
    ) -> tuple[set[Period], set[Period], set[Period]]:
        """The periods that count for a figure: those named beside it, or in the headings when
        there are none; the same with what the words around it make of them; and those named
        anywhere. For the first part of a calculation, the period of another figure in the
        sentence doesn't count: "₹9 crore in Q2, after a slow Q1"."""
        above = self._above(f)
        days = self._days(place.named, above, self.all, latest=latest)
        headings = self._meant(above, days)
        beside = self._meant(place.named, days)
        base = _narrow(beside, place.named) if place.in_table else beside
        other = set[Period]()
        if first and place.mine:
            base = _narrow(self._meant(place.mine, days), place.mine)
            other = beside - base
        base = (base | _in_years(headings, base)) or headings
        near = self._implied(base, place.words) - other
        if days not in self._anywhere:
            self._anywhere[days] = self._meant(self.all, days)
        far = self._anywhere[days]
        far = near | far if near else self._implied(far, place.words)
        return self._earlier(base, place.words) - other, near, far

    def doubts(self, recipes: list[Recipe]) -> dict[str, list[str]]:
        tables = self.check.tables
        known = [r for r in recipes if r.id in self.check.figures and r.status == "calculate"
                 and all(p.table in tables for p in r.parts)]  # fmt: skip
        used = {r.id: [self._used(tables[p.table], p) for p in r.parts] for r in known}
        dated = {(p.table, name) for r in known for p, u in zip(r.parts, used[r.id], strict=True)
                 for name in u}  # fmt: skip
        return {r.id: self._recipe(r, used[r.id], dated) for r in known}

    def _recipe(
        self, recipe: Recipe, used: list[dict[str, _Used]], dated: set[tuple[str, str]]
    ) -> list[str]:
        f = self.check.figures[recipe.id]
        place = self.place(f)
        out: list[str] = []
        for i, (part, own) in enumerate(zip(recipe.parts, used, strict=True)):
            table = self.check.tables[part.table]
            # a share is taken of something from the same dates, or from dates that are named
            share = used[i - 1] if i % 2 and recipe.formula in ("ratio", "ratio_change") else {}
            columns = list(own)
            if not own and i == 0:
                columns = self._without(table, part, dated)
            elif not own and part.table == recipe.parts[i - 1].table:
                columns = list(share)
            for name in columns:
                column = table.column(name)
                axis = self._axis(table, column) if column else None
                if axis is None:
                    continue
                u = own.get(name) or _Used([(0, len(axis.firsts))])
                if any((u.merged == x.merged and part.table == recipe.parts[i - 1].table)
                       or u.values == x.values for x in share.values()):  # fmt: skip
                    continue
                named, near, far = (
                    {axis.rows(p) for p in periods}
                    for periods in self._scopes(f, place, axis.lasts[-1], first=not i)
                )
                if _is_named(u, near, named) or (not u.words and _ALWAYS.search(place.words)):
                    continue
                shown = u.words or f"all dates in “{one_line(name, 60)}”"
                if i == 0 and place.own:
                    out.append(self._instead(place, shown))
                elif _is_named(u, far, set()):
                    continue
                elif not i and not u.words:
                    if (part.function == "sum" or (table.name, name) in dated) and (
                        title := self._title(f)
                    ):
                        out.append(f"The report is about “{title}”, but the calculation uses {shown}.")  # fmt: skip
                elif not i or share or u.odd_days or len(u.merged) > 1:
                    what = "compares with" if i and not share else "uses"
                    out.append(f"The calculation {what} {shown}, which the report doesn't name.")
        return out

    def _instead(self, place: _Place, shown: str) -> str:
        own = one_line(place.own, 60)
        out = f"The report says “{own}” here, but the calculation uses {shown}."
        if self.check.setup.fiscal_year_starts is None and re.search(
            r"[QH]\d|\dQ|FY|arter|half", own
        ):
            out += " It is not known in which month the fiscal year starts."
        return out

    def _title(self, f: Figure) -> str:
        """The period that the headings above a figure name. The day of a report is none."""
        found = [
            self.text[n.start : n.end]
            for n in self._above(f)
            if any(p.months for p in n.known) or any(o.months for o in n.open)
        ]
        return one_line(found[0], 60) if found else ""

    def _without(self, table: Table, part: Part, dated: set[tuple[str, str]]) -> list[str]:
        """The column with the dates that a part takes no notice of."""
        columns = [c for c in table.columns if self._axis(table, c)]
        if not columns or any(_unit(f.column) for f in part.filters):
            return []  # there are none, or it picks a year or a month by its number
        return [max(columns, key=lambda c: (table.name, c.name) in dated).name]

    # years, months and quarters without a date

    def by_value(
        self, f: Figure, table: Table, column: Column, x: Filter, first: bool
    ) -> str | None:
        """The same for a column such as "month" with 8 or "Aug" in it. None when the column holds
        something else, and otherwise the doubt, or an empty text."""
        if column.kind == "date" or self._axis(table, column):
            return ""
        values = [v for v in x.values if isinstance(v, str)]
        year = _unit(column.name) == "year" and column.kind == "number"
        choices = [] if year else self._months(column, values)
        if not values or not (year or choices):
            return None

        def fits(periods: set[Period], parts: Iterable[Period] = ()) -> bool:
            if year:
                known = {str(y) for p in periods for y in self._year_names(p)}
                return known.issuperset(values)
            covered = [_covered(p) for p in periods]
            if x.op not in ("=", "in"):
                return any(c <= months for c in choices for months in covered)
            beside = [_covered(p) for p in parts]  # "in July and September"
            return any(
                c in covered or c == frozenset().union(*(m for m in beside if m <= c))
                for c in choices
            )

        place = self.place(f)
        named, near, far = self._scopes(f, place, dt.date(2000, 12, 31), first)
        if fits(near, named) or (year and not any(n.known for n in self.all)):
            return ""
        shown = one_line(filter_text(x, self.check.setup, str), 160)
        if place.own:
            return self._instead(place, shown)
        return "" if fits(far) else f"The calculation uses {shown}, which the report doesn't name."

    def _year_names(self, p: Period) -> set[int]:
        out = {p.first.year, p.last.year}
        for s in self.reader.starts:
            begin = p.first.year - (p.first.month < s)
            out |= {begin, begin + (self.reader.back and s != 1)}
        return out

    def _months(self, column: Column, values: list[str]) -> list[frozenset[int]]:
        """The months of the year that some values can stand for, one set for each way to count."""
        unit, size = _unit(column.name), {"month": 1, "quarter": 3}.get(_unit(column.name), 0)
        if column.kind == "number":
            if not size or not all(re.fullmatch(r"\d\d?", v) for v in values):
                return []
            fiscal = re.match(r"\W*fi[ns]" if unit == "month" else r"\W*(?!cal)", column.name, re.I)
            return [
                frozenset((s + size * (int(v) - 1) + k - 1) % 12 + 1 for v in values for k in range(size))
                for s in (self.reader.starts if fiscal else [1])
            ]  # fmt: skip
        read = [self.reader.read(v.strip()) for v in values]
        if not all(len(r) == 1 and r[0].end - r[0].start == len(v.strip()) and r[0].open
                   for r, v in zip(read, values, strict=True)):  # fmt: skip
            return []
        ways = [sorted(r[0].open) for r in read]
        return [
            frozenset((o.month + k - 1) % 12 + 1 for w in ways for o in [w[min(i, len(w) - 1)]]
                      for k in range(o.months or 1))
            for i in range(max(map(len, ways)))
        ]  # fmt: skip


def _in_years(periods: set[Period], named: set[Period]) -> set[Period]:
    """The same months in the years that are named: "2025" in a table under "Second quarter"."""
    years = [y for y in named if y.months == 12]
    return {
        q
        for p in periods
        if years and p.months < 12
        for k in range(-3, 4)
        for q in [Period(_years_on(p.first, k), _years_on(p.last, k), p.months)]
        if any(y.first <= q.first and q.last <= y.last for y in years)
    }


def _years_on(day: dt.date, years: int) -> dt.date:
    """The same day of another year, and the end of February for the end of February."""
    before, after = (calendar.monthrange(day.year + n, day.month)[1] for n in (0, years))
    return day.replace(year=day.year + years, day=after if day.day == before else day.day)


def _narrow(periods: set[Period], named: list[Named]) -> set[Period]:
    """Without the year, when it only says which "Q2" is meant."""
    if any(0 < o.months < 12 or o.day for n in named for o in n.open):
        return {p for p in periods if p.months != 12}
    return periods


def _covered(p: Period) -> frozenset[int]:
    if (p.last - p.first).days > 366:
        return frozenset(range(1, 13))
    count = (p.last.year - p.first.year) * 12 + p.last.month - p.first.month + 1
    return frozenset((p.first.month + k - 1) % 12 + 1 for k in range(count))


_UNIT_NAME = re.compile(
    r"(?:(?:fiscal|financial|fin|calendar|cal|order|invoice|sales?|report(?:ing)?)\s?)?"
    r"(?:(?P<year>year|yr|fy)|(?P<month>month|mon|mth)|(?P<quarter>quarter|qtr))(?:\s?(?:no|num|number))?"
)


def _unit(column: str) -> str:
    """Whether a column's name says that it holds years, months or quarters."""
    m = _UNIT_NAME.fullmatch(re.sub(r"[\W_]+", " ", column).strip().lower())
    return (m.lastgroup or "") if m else ""
