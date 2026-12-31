"""Where the values in a calculation come from.

Claude sees no figures. So a number in a filter that is not in the text it was given can only be
made up, or was talked into it some other way. The same goes for the name of a single invoice or
customer that nobody mentioned, for a selection of regions that the report doesn't make, and for a
period that it doesn't name (when.py). Such a value may even be right, but the figure can't be
Correct.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from decimal import Decimal
from typing import NamedTuple

from .blind import DEFINES, Mask
from .calc import CannotCheck
from .data_model import Column, Table
from .data_reader import read_cell_number
from .definitions import Definition, same_condition
from .engine import Check
from .errors import NumberCheckError
from .finder import Figure, sentences
from .recipe import Filter, Part, Recipe, Ref, one_line
from .when import PERIODS, Timing

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
# digits that number the report's own parts say nothing about the data
_COUNTING = ("numbering", "a page number", "a reference to a part of the document", "a time",
             "a footnote mark", "a footnote mark or a power", "an ordinal")  # fmt: skip
_TIME_NAME = re.compile(r"day|date|week|month|year|quarter", re.IGNORECASE)


def _plain(number: str) -> str:
    read = read_cell_number(number, "western")
    return f"{read[0].normalize():f}" if read else number


def _list(values: Iterable[str]) -> str:
    shown = [f"“{one_line(v, 60)}”" for v in values]
    more = f" and {len(shown) - 3} more" if len(shown) > 3 else ""
    return ", ".join(shown[:3]) + more


class _Text:
    """A piece of the report, to look for names in."""

    def __init__(self, text: str) -> None:
        self.text = text.casefold()
        self.words = set(re.findall(r"[^\W\d_]+", self.text))
        self.digits = set(re.findall(r"\d+", self.text))
        self.numbers = {_plain(x) for x in _NUMBER.findall(self.text)}

    def says(self, value: str, common: frozenset[str] = frozenset(), every: bool = True) -> bool:
        """Whether a name stands in it, perhaps in another form: "cancellations" for "Cancelled".
        One word is enough unless `every` is set: "the North" for "North Zone"; the words that are
        `common` to most names of a column don't count."""
        name = value.casefold().strip()
        if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", self.text):
            return True
        if any(x not in self.digits and (x[0] == "0" or _plain(x) not in self.numbers)
               for x in re.findall(r"\d+", name)):  # fmt: skip
            return False  # "invoices" does not name "Invoice-005"
        # the same beginning is close enough for a word
        words = [w for w in re.findall(r"[^\W\d_]{4,}", name) if w not in common]
        found = [any(w.startswith(x[: max(4, len(x) - 3)]) for w in self.words) for x in words]
        return bool(found) and (all(found) if every else any(found))


class _Values:
    """The names in one column whose values Claude was given, and where the report uses them."""

    def __init__(self, column: Column, pieces: list[_Text]) -> None:
        self.all = set(column.values)
        counts: dict[str, int] = {}
        for value in column.values:
            for word in set(re.findall(r"[^\W\d_]{4,}", value.casefold())):
                counts[word] = counts.get(word, 0) + 1
        self.common = frozenset(w for w, n in counts.items() if n * 2 > max(2, len(self.all)))
        self.pieces = [found for x in pieces if (found := self.named(x))]
        self.anywhere = set[str]().union(*self.pieces)

    def named(self, text: _Text) -> set[str]:
        return {v for v in self.all if text.says(v, self.common, every=False)}

    def together(self, picked: set[str]) -> bool:
        """Whether some sentence names just these, or all the others: "Web and App count as
        online", "cancelled and returned orders are left out"."""
        return any(found in (picked, self.all - picked) for found in self.pieces)


class _Use(NamedTuple):
    """A hidden number in a filter of another figure's calculation."""

    user: str
    limit: str
    doubt: str
    other_side: bool = False  # "the rest" of what another figure counts


_WORD = r"(?:\W+(?:the|an?|of|value|amount|total|worth|mark|some|about|around))*\W*$"
_OVER = re.compile(
    r"\b(?:above|over|beyond|past|after|at\W+least|minimum|exceed\w*|topp\w*|cross\w*|reach\w*|"
    r"(?:more|greater|higher|larger|bigger|older|longer|heavier)\W+than)" + _WORD
    + r"|[>≥]\s*=?\s*$",
    re.IGNORECASE,
)  # fmt: skip
_UNDER = re.compile(
    r"\b(?:below|under|within|before|up\W+to|at\W+most|maximum|"
    r"(?:less|fewer|lower|smaller|shorter|cheaper|younger|lighter)\W+than)" + _WORD
    + r"|[<≤]\s*=?\s*$",
    re.IGNORECASE,
)  # fmt: skip
_EITHER = re.compile(
    r"(?:\b(?:between|limit|threshold|cut-?off)|\b(?:no|not|never|n['’]t)\W+(?:\w+\W+){1,3})" + _WORD,
    re.IGNORECASE,
)  # fmt: skip
_EXACTLY = re.compile(
    r"\b(?:at|of|exactly|equal\w*|priced|price|costing|cost|worth|paid|charge\w*)" + _WORD, re.I
)
_NEXT = r"^(?:\s*[^\W\d]+){0,2}?"
_OR_MORE = re.compile(
    _NEXT + r"(?:\s*\+|\s+(?:plus|upwards?)|\s+(?:or|and)\s+(?:more|above|over|higher|up|longer|older|larger|bigger|later))",
    re.IGNORECASE,
)  # fmt: skip
_OR_LESS = re.compile(
    _NEXT + r"\s+(?:or|and)\s+(?:less|below|under|lower|fewer|smaller|shorter|younger|earlier)",
    re.IGNORECASE,
)
_MARK = re.compile(_NEXT + r"[\s-]+(?:limit|threshold|mark|cut-?off|cap|minimum|maximum)\b", re.I)
_ALL = re.compile(r"\b(?:all|every|each|none|no|both|any)\b", re.IGNORECASE)
_TOTAL = re.compile(r"\b(?:total|all|overall|sum|together|whole|grand)\b", re.IGNORECASE)
_DEFINES = re.compile(r"\b(?:those|call|called)\b", re.IGNORECASE)


class Origin:
    def __init__(
        self,
        check: Check,
        mask: Mask,
        listed: set[tuple[str, str, str]],
        agreed: Iterable[Definition],
    ) -> None:
        """`mask` says what Claude did not see, `listed` holds the values it was given by table
        and column, and `agreed` the meanings that a person confirmed."""
        self.check = check
        self.timing = Timing(check)
        self.listed = listed
        self.agreed = {(f.column, v) for d in agreed for f in d.filters for v in f.values}
        report = check.report
        text = list(report.text)
        for cut in mask.cuts:
            text[cut.start : cut.end] = " " * (cut.end - cut.start)
        self.sent = _Text("".join(text))
        for x in check.findings.not_figures:
            if x.reason in (*PERIODS, *_COUNTING):
                text[x.start : x.end] = " " * (x.end - x.start)
        self.numbers = _Text("".join(text)).numbers
        self.pieces = [
            _Text(report.text[s.start : s.end])
            for b in report.blocks
            if b.kind != "table"
            for s in sentences(report.text, b.start, b.end)
        ]
        self._names: dict[tuple[str, str], _Values] = {}

    # values in the filters

    def _numbers(self, x: Filter) -> list[str]:
        name = one_line(x.column, 60)
        known = self.sent.numbers if _TIME_NAME.search(x.column) else self.numbers
        return [
            f"The calculation uses the number {one_line(v, 40)} for “{name}”, which the report "
            "doesn't give."
            for v in x.values
            if isinstance(v, str)
            and (x.column, v) not in self.agreed
            and _plain(v) not in {"0", "1", *known}  # 0 and 1 also stand for no and yes
        ]

    def _texts(self, f: Figure, recipe: Recipe, part: Part, table: Table, column: Column,
               alone: list[str]) -> Iterator[str]:  # fmt: skip
        """Doubts about the names that a part picks or leaves out in one column."""
        filters = [x for x in part.filters if x.column == column.name]
        name = one_line(column.name, 60)
        for picks in (True, False):
            chosen = {v: x for x in filters if (x.op != "!=") == picks for v in x.values}
            wanted = [
                v for v in chosen if isinstance(v, str) and (column.name, v) not in self.agreed
            ]
            what = "picks" if picks else "leaves out"
            strange = [v for v in wanted if (table.name, column.name, v) not in self.listed]
            if unknown := [v for v in strange if not self.sent.says(v)]:
                yield f"The calculation {what} {_list(unknown)} in “{name}”, which neither the report nor the list of values mentions."  # fmt: skip
            if strange or not wanted:
                continue
            names = self._values(table, column)
            if names.together(set(wanted)) or set(wanted) == names.all:
                continue
            beside = names.named(_Text(self.timing.place(f).words))
            if len(wanted) > 1:
                # so many choices are possible that one of them fits almost any figure
                if not set(wanted) <= (beside if picks else beside | names.anywhere):
                    yield f"The calculation {what} {_list(wanted)} in “{name}”, which the report doesn't say."  # fmt: skip
            elif picks and wanted[0] not in beside:
                # Claude may know a word for it that the program doesn't, so one name alone is
                # no doubt, unless the sentence names another one
                used = {v for p in recipe.parts for x in p.filters if x.column == column.name for v in x.values}  # fmt: skip
                other = sorted(beside - {v for v in used if isinstance(v, str)})
                above = names.named(_Text(self.timing.headings(f)))
                if other and chosen[wanted[0]].role == "slice" and wanted[0] not in above:
                    yield f"The report says {_list(other)} here, but the calculation picks {_list(wanted)} in “{name}”."  # fmt: skip
                elif wanted[0] not in names.anywhere | above:
                    alone += wanted

    def _values(self, table: Table, column: Column) -> _Values:
        key = (table.name, column.name)
        if key not in self._names:
            self._names[key] = _Values(column, self.pieces)
        return self._names[key]

    def _part(self, f: Figure, recipe: Recipe, part: Part, table: Table) -> Iterator[str]:
        alone: list[str] = []
        for name in dict.fromkeys(x.column for x in part.filters):
            column = table.column(name)
            if column is None:
                continue
            filters = [x for x in part.filters if x.column == name]
            by_time = [
                self.timing.by_value(f, table, column, x, part is recipe.parts[0]) for x in filters
            ]
            for x, doubt in zip(filters, by_time, strict=True):
                if doubt:
                    yield doubt
                elif doubt is None and column.kind == "number":
                    yield from self._numbers(x)
            if column.kind == "text" and None in by_time:
                yield from self._texts(f, recipe, part, table, column, alone)
        if len(alone) > 1:
            yield f"The calculation picks {_list(alone)}, which the report doesn't say."

    # hidden numbers in the filters

    def _limit_word(self, limit: Figure, op: str) -> tuple[bool, bool]:
        """Whether a word beside a number says that it is a limit, and the one that is used."""
        text = self.check.report.text
        before = text[max(limit.sentence.start, limit.start - 60) : limit.start]
        after = text[limit.end : min(limit.sentence.end, limit.end + 40)]
        over = bool(_OVER.search(before) or _OR_MORE.search(after)) or limit.hedge in ("over", "at_least")  # fmt: skip
        under = bool(_UNDER.search(before) or _OR_LESS.search(after)) or limit.hedge in ("under", "at_most")  # fmt: skip
        either = bool(limit.range_with or _EITHER.search(before) or _MARK.search(after))
        if op in ("=", "in", "!="):
            return (bool(_EXACTLY.search(before)),) * 2
        right = either or (over if op in (">", ">=") else under)
        return over or under or either, right

    def _nearby(self, f: Figure, limit: Figure) -> bool:
        """Whether a limit stands where the figure that uses it can mean it."""
        blocks = self.check.report.blocks
        between = blocks[limit.block : f.block]
        if limit.block == f.block or (0 < len(between) < 3) or (between and between[0].kind == "heading"):  # fmt: skip
            return True
        text = self.check.sentence(limit)
        return DEFINES.search(text) is not None or _DEFINES.search(text) is not None

    def _leaves_out(self, recipe: Recipe) -> bool:
        """Whether the hidden numbers in its filters change which rows are used."""
        for part in recipe.parts:
            rest = [x for x in part.filters if not any(isinstance(v, Ref) for v in x.values)]
            if len(rest) < len(part.filters):
                without = part.model_copy(update={"filters": rest})
                try:
                    calc = self.check.calculator
                    if calc.part(part).rows != calc.part(without).rows:
                        return True
                except CannotCheck:
                    return True
        return False

    def _uses(self, f: Figure, recipe: Recipe, statuses: Mapping[str, str]) -> Iterator[_Use]:
        figures = self.check.figures
        for part in recipe.parts:
            for x in part.filters:
                for v in x.values:
                    limit = figures.get(v.ref) if isinstance(v, Ref) else None
                    if limit is None:
                        continue
                    shown = f"“{one_line(limit.text, 40)}”"
                    if x.op in ("=", "in", ">=", "<=") and self._gives_back(f, recipe, limit):
                        yield _Use(f.id, limit.id, f"The calculation gets its result from {shown}, which the report itself prints.")  # fmt: skip
                    if statuses.get(limit.id) != "condition":
                        continue  # it is checked by itself
                    said, right = self._limit_word(limit, x.op)
                    doubt = ""
                    if not said:
                        doubt = f"{shown} is used as a limit, but no word beside it, such as “above”, says that it is one."  # fmt: skip
                    elif not self._nearby(f, limit):
                        doubt = f"{shown} is used as a limit for a figure in another part of the report."  # fmt: skip
                    elif not self._leaves_out(recipe) and not _ALL.search(self.check.sentence(f)):
                        doubt = f"{shown} is used as a limit, but it leaves nothing out."
                    elif not right:
                        doubt = f"{shown} is used as {'a lower' if x.op[0] == '>' else 'an upper'} limit, and the report says the opposite."  # fmt: skip
                    yield _Use(f.id, limit.id, doubt, said and not right)

    def _gives_back(self, f: Figure, recipe: Recipe, limit: Figure) -> bool:
        """A figure can't be proven by the same figure in another place."""
        if limit.number is None or limit.number == f.number:
            return True
        try:
            value: Decimal = self.check.calculator.compute(recipe).value
        except NumberCheckError:
            return False
        return value == limit.number

    def _limits(self, recipes: list[Recipe]) -> dict[str, list[str]]:
        statuses = {r.id: r.status for r in recipes}
        uses = [
            use
            for r in recipes
            if r.status == "calculate" and r.id in self.check.figures
            for use in self._uses(self.check.figures[r.id], r, statuses)
        ]
        clear = {u.limit for u in uses if not u.doubt}
        out: dict[str, list[str]] = {}
        for u in uses:
            if u.doubt and not (u.other_side and u.limit in clear):
                out.setdefault(u.user, []).append(u.doubt)
                if u.limit not in clear:
                    out.setdefault(u.limit, []).append(u.doubt)
        return out

    # both sides the same

    def _same(self, a: Part, b: Part) -> bool:
        table = self.check.tables.get(a.table)
        fields = ("table", "function", "column", "combine", "other_column")
        if table is None or any(getattr(a, x) != getattr(b, x) for x in fields):
            return False
        columns = {x.column for x in a.filters}
        return columns == {x.column for x in b.filters} and all(
            self.timing.same_dates(table, name, a, b) or same_condition(name, a.filters, b.filters, table)
            for name in columns
        )  # fmt: skip

    def _itself(self, f: Figure, recipe: Recipe) -> str:
        p = recipe.parts
        pairs = [(0, 1)] if len(p) == 2 else [(0, 2), (1, 3)] if len(p) == 4 else []
        same = bool(pairs) and all(self._same(p[i], p[j]) for i, j in pairs)
        if len(p) == 4:
            same = same or (self._same(p[0], p[1]) and self._same(p[2], p[3]))
        if not same:
            return ""
        if recipe.formula == "ratio":
            if f.row >= 0 and _TOTAL.search(f"{f.row_label} {f.column_header}"):
                return ""  # the total's share of the total
            return "The calculation divides a value by itself, so it gives 100% whatever the data holds."  # fmt: skip
        return "The calculation compares a value with itself, so it gives no change whatever the data holds."  # fmt: skip

    def doubts(self, recipes: list[Recipe]) -> dict[str, list[str]]:
        found = self._limits(recipes)
        for id, doubts in self.timing.doubts(recipes).items():
            found.setdefault(id, []).extend(doubts)
        for recipe in recipes:
            f = self.check.figures.get(recipe.id)
            if f is None or recipe.status != "calculate":
                continue
            here = found.setdefault(recipe.id, [])
            if itself := self._itself(f, recipe):
                here.append(itself)
            for part in recipe.parts:
                if table := self.check.tables.get(part.table):
                    here.extend(self._part(f, recipe, part, table))
        return {id: list(dict.fromkeys(d))[:3] for id, d in found.items() if d}
