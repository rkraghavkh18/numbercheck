"""What Claude gets to see: the report with every figure hidden, and what the columns are called.

Rows are never part of it. The same text is shown to the user before anything is sent.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable
from typing import NamedTuple

from pydantic import BaseModel

from . import limits
from .calc import Calculator
from .data_model import Column, Table
from .document import Block, Report, Span, visible
from .explain import part_text
from .finder import Figure, Findings, NotFigure, sentences
from .numerals import CURRENCY_SYMBOLS, SCALE_NAMES
from .periods import read_period, show
from .recipe import Filter, Part, Reading, Recipe, Ref, one_line
from .setup_file import SCALES, Setup

HIDDEN = "[[?]]"
NOT_SHOWN = "(a value that is not shown)"
_WHEN = ("a date", "a month", "a period", "a year", "a time")
_TAG = re.compile(r"<(?=\s*/?\s*untrusted)", re.IGNORECASE)
DEFINES = re.compile(
    r"\b(?:exclud\w*|includ\w*|defin\w*|means?|refers?\s+to|calculated\s+(?:as|from|on)|"
    r"counted\s+(?:as|when|only)|net\s+of|unless|do(?:es)?\s+not\s+count)\b|"
    r"\ball\s+(?:figures|amounts|numbers|values)\b",
    re.IGNORECASE,
)


def escape(text: str) -> str:
    """Break up `[[` and `]]`, so nothing in a file can look like one of our markers, and tags
    that look like ours. What can't be seen isn't sent either."""
    text = re.sub(r"\[(?=\[)", "[ ", visible(text))
    text = re.sub(r"\](?=\])", "] ", text)
    return _TAG.sub("‹", text)


class Cover:
    """Hides the report's own figures where they also stand in the data: in a column name, or in
    a category such as "net sales were 45,652,500". Size words and separators don't matter, so
    45652500 is covered when the report says 4.57 crore."""

    _NUMBER = re.compile(r"\d(?:[\d.,'’\u00a0\u202f]*\d)?")
    _SIGN = re.compile(
        r"[₹$€£¥₩₺₪฿₫₱₦]\s*$|(?<![^\W\d])(?:"
        + "|".join(sorted(re.escape(x) for x in CURRENCY_SYMBOLS if x.isalpha()))
        + r")\.?\s*$",
        re.IGNORECASE,
    )
    _UNIT = re.compile(
        r"[\s_-]*(?:%|(?:per\s?cent|percent|pct|percentage|points?|pts|bps?|ppts?|pps?|x|times|"
        + "|".join(sorted(map(re.escape, SCALE_NAMES), key=len, reverse=True))
        + r")(?![^\W\d_]))",
        re.IGNORECASE,
    )

    def __init__(self, figures: Iterable[Figure] = ()) -> None:
        printed = [m.group() for f in figures for m in self._NUMBER.finditer(f.text)]
        self.all = {self._digits(x) for x in printed} - {""}
        self.long = {self._digits(x) for x in printed if self._length(x) >= 3} - {""}

    @staticmethod
    def _length(text: str) -> int:
        return sum(c.isdecimal() for c in text)

    @staticmethod
    def _digits(text: str) -> str:
        """The digits that matter: the same for 4.57, 45,70,000 and 0.0457."""
        return "".join(str(unicodedata.digit(c)) for c in text if c.isdecimal()).strip("0")

    def _known(self, text: str, start: int, end: int) -> bool:
        number = text[start:end]
        digits = self._digits(number)
        if digits in self.all and (
            self._SIGN.search(text[:start])
            or self._UNIT.match(text, end)
            or re.search(r"\d\.\d", number)
        ):
            return True
        if self._length(number) < 3:
            return False  # as in "Q2" or "size 10"
        if digits in self.long:
            return True
        if re.fullmatch(r"(?:19|20)\d\d", number):
            return False  # a year can look like a figure that was rounded
        for size in range(3, len(digits)):
            down = int(digits[:size])
            if {str(down).strip("0"), str(down + 1).strip("0")} & self.long:
                return True
        return False

    def find(self, text: str) -> list[Span]:
        """The places where a figure of the report stands."""
        return [
            Span(*m.span()) for m in self._NUMBER.finditer(text) if self._known(text, *m.span())
        ]

    def hide(self, text: str) -> str:
        """Text from the data as Claude may see it."""
        text = visible(text)
        out, at = "", 0
        for start, end in self.find(text):
            out += escape(text[at:start])
            out += (" " if out.endswith("[") else "") + HIDDEN
            at = end
        return out + _spaced(out, escape(text[at:]))

    def quoted(self, text: str) -> str:
        return self.hide(json.dumps(text, ensure_ascii=False))


def marker(f: Figure) -> str:
    return f"[[{f.id}: {f.claim}]]" if f.claim else f"[[{f.id}]]"


class _Cut(NamedTuple):
    start: int
    end: int
    marker: str


def _stray(text: str, cuts: list[_Cut], not_figures: list[NotFigure]) -> list[NotFigure]:
    """Every digit that would still be visible must belong to something listed as "not a
    figure". Any other is hidden too, and listed as unread. The finder should leave none; this
    is the check that it did."""
    known = bytearray(len(text))
    for start, end in [(c.start, c.end) for c in cuts] + [(x.start, x.end) for x in not_figures]:
        known[start:end] = b"\x01" * (end - start)
    out: list[NotFigure] = []
    for i, ch in enumerate(text):
        if not known[i] and ch.isnumeric():
            if out and out[-1].end == i:
                out[-1].end, out[-1].text = i + 1, out[-1].text + ch
            else:
                out.append(NotFigure(start=i, end=i + 1, text=ch, reason="could not be read"))
    return out


class Mask:
    """The report text with its figures taken out."""

    def __init__(self, report: Report, findings: Findings) -> None:
        self.report = report
        cuts: list[_Cut] = []
        for f in findings.figures:
            for i, span in enumerate(f.hide):
                cuts.append(_Cut(span.start, span.end, "" if i else marker(f)))
        cuts += [_Cut(x.start, x.end, HIDDEN) for x in findings.unread]
        self.stray = _stray(report.text, cuts, findings.not_figures)
        cuts += [_Cut(x.start, x.end, HIDDEN) for x in self.stray]
        # a file name or a code can hold a figure: "sales-4.57cr.pdf"
        cover = Cover(findings.figures)
        for x in findings.not_figures:
            if x.reason not in _WHEN:
                cuts += [_Cut(x.start + a, x.start + b, HIDDEN) for a, b in cover.find(x.text)]
        self.cuts = sorted(cuts)
        for one, two in zip(self.cuts, self.cuts[1:], strict=False):
            if two.start < one.end:
                raise AssertionError("two hidden pieces overlap")

    def text(self, start: int, end: int) -> str:
        out = ""
        at = start
        for cut in self.cuts:
            if cut.end <= start or cut.start >= end:
                continue
            out += _spaced(out, escape(self.report.text[at : max(at, cut.start)]))
            if cut.marker and out.endswith("["):
                out += " "
            out += cut.marker
            at = max(at, cut.end)
        return out + _spaced(out, escape(self.report.text[at:end]))


def _spaced(before: str, text: str) -> str:
    """A bracket of the report's own never touches one of our markers."""
    return " " + text if text.startswith("]") and before.endswith("]]") else text


# The report in parts -------------------------------------------------------------------------


class ReportPart(BaseModel):
    ids: list[str]
    text: str


class _Piece(NamedTuple):
    ids: list[str]
    text: str
    heading: bool
    level: int


def _pieces(mask: Mask, findings: Findings) -> Iterable[_Piece]:
    by_block: dict[int, list[Figure]] = {}
    for f in findings.figures:
        by_block.setdefault(f.block, []).append(f)
    for index, block in enumerate(mask.report.blocks):
        figures = by_block.get(index, [])
        if block.kind == "table":
            yield from _table(mask, block, figures)
            continue
        text = block_text(mask, block)
        if block.kind == "heading":
            text = "#" * max(1, min(6, block.level)) + " " + text
        elif block.kind == "item":
            text = "- " + text
        if block.where:
            text = f"({block.where}) {text}"
        yield _Piece([f.id for f in figures], text, block.kind == "heading", block.level)


def block_text(mask: Mask, block: Block) -> str:
    text = mask.text(block.start, block.end).strip()
    return re.sub(r"^#+\s*|\s+#+$", "", text) if block.kind == "heading" else text


def title(mask: Mask) -> str:
    first = next((b for b in mask.report.blocks if b.kind == "heading"), None)
    return block_text(mask, first) if first else ""


def _table(mask: Mask, block: Block, figures: list[Figure]) -> Iterable[_Piece]:
    """A table, cut between rows when it is very long. Every piece repeats the first row."""

    def row(cells: list[Span]) -> str:
        return "| " + " | ".join(mask.text(c.start, c.end) for c in cells) + " |"

    note = f"({block.where})\n" if block.where else ""
    ids: list[str] = []
    lines: list[str] = []
    for i, cells in enumerate(block.rows):
        here = [f.id for f in figures if f.row == i]
        if ids and len(ids) + len(here) > limits.NUMBERS_PER_PART:
            yield _Piece(ids, note + "\n".join(lines), False, 0)
            ids, lines = [], [row(block.rows[0])]
        ids += here
        lines.append(row(cells))
    ids += [f.id for f in figures if f.row < 0]
    yield _Piece(ids, note + "\n".join(lines), False, 0)


def definitions(mask: Mask, findings: Findings) -> list[str]:
    """Sentences that say what a term means, for the parts that do not contain them."""
    out = []
    for block in mask.report.blocks:
        if block.kind in ("paragraph", "item"):
            for s in sentences(mask.report.text, block.start, block.end):
                text = mask.report.text[s.start : s.end]
                if len(text) < 400 and DEFINES.search(text):
                    out.append(mask.text(s.start, s.end).strip())
    return out[:20]


def split(mask: Mask, findings: Findings) -> list[ReportPart]:
    """Parts of about 50 numbers, cut at headings where possible."""
    title_text = title(mask)
    known = definitions(mask, findings)
    parts: list[ReportPart] = []
    path: list[_Piece] = []  # the headings above the current place
    ids: list[str] = []
    lines: list[str] = []
    above: list[str] = []

    def close() -> None:
        nonlocal ids, lines, above
        if ids:
            body = "\n\n".join(lines)
            intro = []
            if title_text and title_text not in body:
                intro.append(f"Title: {title_text}")
            if above:
                intro.append("Under: " + " > ".join(above))
            elsewhere = [d for d in known if d not in body]
            if elsewhere:
                intro.append("Definitions given elsewhere in the report:")
                intro += [f"- {d}" for d in elsewhere]
            head = "\n".join(intro)
            parts.append(ReportPart(ids=ids, text=f"{head}\n\n{body}" if head else body))
        ids, lines = [], []
        above = [re.sub(r"^#+ ", "", p.text) for p in path]

    sections: list[list[_Piece]] = [[]]
    for piece in _pieces(mask, findings):
        if piece.heading and sections[-1]:
            sections.append([])
        sections[-1].append(piece)
    for section in sections:
        size = sum(len(p.ids) for p in section)
        if ids and len(ids) + size > limits.NUMBERS_PER_PART:
            close()
        for piece in section:
            if ids and len(ids) + len(piece.ids) > limits.NUMBERS_PER_PART:
                close()
            if piece.heading:
                path = [p for p in path if p.level < piece.level]
                if not lines:
                    above = [re.sub(r"^#+ ", "", p.text) for p in path]
                path.append(piece)
            lines.append(piece.text)
            ids = [*ids, *piece.ids]
    close()
    return parts


# The data --------------------------------------------------------------------------------------


class ColumnView(BaseModel):
    """One column as Claude would see it, for the switch on the screen."""

    table: str
    name: str
    described: str
    values_sent: bool
    can_withhold: bool  # there are values that the user could hold back


def _short_list(table: Table, column: Column) -> bool:
    """Few enough values to list, and not so many that they give the table away."""
    return (
        bool(column.values)
        and column.distinct <= limits.VALUES_SENT
        and column.distinct * 2 <= table.rows
        and all(len(v) <= limits.VALUE_LENGTH_SENT for v in column.values)
    )


def _describe(
    calc: Calculator, table: Table, column: Column, withheld: bool, cover: Cover
) -> ColumnView:
    listed = False
    can = False
    if column.personal:
        text = "only its name is given, because it looks personal or like an identifier"
    elif column.kind == "date":
        can = bool(column.smallest) and not column.date_order_needed
        listed = can and not withheld
        text = f"date, from {column.smallest} to {column.largest}" if listed else "date"
    elif column.kind == "number":
        text = "number"
        money = calc.money(table, column)
        if column.percent or column.header_percent:
            text = "number, a percentage"
        elif money is not None:
            names = {v: k if k != "units" else "single units" for k, v in SCALES.items()}
            scale = (
                "" if money.scale is None else f", in {names.get(money.scale, str(money.scale))}"
            )
            text = f"number, an amount of money{f' in {money.currency}' if money.currency else ''}{scale}"
    else:
        can = _short_list(table, column)
        listed = can and not withheld
        text = "text"
        if listed:
            text += ", one of: " + ", ".join(cover.quoted(v) for v in column.values)
        elif can:
            text += ", its values are withheld"
        else:
            text += ", with many different values"
    return ColumnView(
        table=table.name, name=column.name, described=text, values_sent=listed, can_withhold=can
    )


def column_views(
    calc: Calculator, withheld: set[tuple[str, str]], cover: Cover
) -> list[ColumnView]:
    return [
        _describe(calc, t, c, (t.name, c.name) in withheld or ("", c.name) in withheld, cover)
        for t in calc.tables.values()
        for c in t.columns
    ]


def describe_data(
    calc: Calculator, setup: Setup, withheld: set[tuple[str, str]], cover: Cover
) -> str:
    lines: list[str] = []
    views = column_views(calc, withheld, cover)
    for table in calc.tables.values():
        lines.append(f"Table {cover.quoted(table.name)}")
        lines += [
            f"- {cover.quoted(v.name)}: {v.described}" for v in views if v.table == table.name
        ]
        lines.append("")
    if setup.fiscal_year_starts is None:
        lines.append("Fiscal year: its first month is not known. Use FY codes all the same.")
    else:
        lines.append(f"Fiscal year: FY2027 is {show(read_period('FY2027', setup))}.")
    if known := agreed_terms(calc, setup, withheld, cover):
        lines += ["", "Agreed terms. Where the report means one of these, give the part its name as "
                  "the term and use its meaning:", *known]  # fmt: skip
    return "\n".join(lines).strip()


def values_sent(calc: Calculator, columns: list[ColumnView]) -> dict[tuple[str, str], set[str]]:
    """The values that Claude is given, by table and column."""
    listed = {(v.table, v.name) for v in columns if v.values_sent}
    return {
        (t.name, c.name): set(c.values)
        for t in calc.tables.values()
        for c in t.columns
        if (t.name, c.name) in listed
    }


def without_values(
    part: Part, sent: dict[tuple[str, str], set[str]], own: Iterable[str] = ()
) -> Part:
    """The part with only the values in its filters that Claude is given, or wrote itself."""
    known = set(own)

    def shown(column: str, v: str | Ref) -> str | Ref:
        given = any(
            v in values
            for (table, name), values in sent.items()
            if name == column and part.table in ("", table)
        )
        return v if isinstance(v, Ref) or v in known or given else NOT_SHOWN

    filters = [
        f.model_copy(update={"values": [shown(f.column, v) for v in f.values]})
        for f in part.filters
    ]
    return part.model_copy(update={"filters": filters})


def agreed_terms(
    calc: Calculator, setup: Setup, withheld: set[tuple[str, str]], cover: Cover
) -> list[str]:
    """The meanings from setup.yaml. A value is only written out when that column's values are
    sent anyway, so neither a withheld value nor a limit can get out this way."""
    sent = values_sent(calc, column_views(calc, withheld, cover))
    out = []
    for d in setup.definitions:
        part = without_values(d.part(), sent)
        words = f" (also {', '.join(cover.quoted(s) for s in d.synonyms)})" if d.synonyms else ""
        where = f" in table {cover.quoted(d.table)}" if d.table else ""
        part.table = ""
        out.append(
            f"- {cover.quoted(d.name)}{words}{where}: "
            f"{cover.hide(one_line(part_text(part, setup, str), 500))}"
        )
    return out


# The request -------------------------------------------------------------------------------------


class Request(BaseModel):
    """Everything that would be sent for the first read, exactly."""

    instructions: str
    data: str
    parts: list[ReportPart]

    def message(self, part: ReportPart, ids: list[str] | None = None) -> str:
        return (
            f"<untrusted_report>\n{part.text}\n</untrusted_report>\n\n"
            f"Fill in one recipe for each of these markers: {', '.join(ids or part.ids)}"
        )

    @property
    def data_message(self) -> str:
        return f"<untrusted_data_description>\n{self.data}\n</untrusted_data_description>"

    def fingerprint(self) -> str:
        """Identifies the hidden text and columns, so a recording is only used where it belongs.
        The instructions are left out: improving them does not make old answers unsafe."""
        content = json.dumps([self.data, [[p.ids, p.text] for p in self.parts]], ensure_ascii=False)
        return hashlib.sha256(content.encode()).hexdigest()


class Names:
    """Turns the names and values Claude saw back into the real ones. They differ only when a
    name holds something that had to be escaped or hidden."""

    def __init__(self, tables: dict[str, Table], cover: Cover) -> None:
        names = [
            text
            for t in tables.values()
            for text in [t.name, *(x for c in t.columns for x in [c.name, *c.values])]
        ]
        known = set(names)
        self._real: dict[str, str] = {}
        for text in names:
            seen = cover.hide(text)
            if seen != text:
                clash = seen in known or self._real.get(seen, text) != text
                self._real[seen] = "(two names look the same)" if clash else text

    def _name(self, text: str) -> str:
        return self._real.get(text, text)

    def _part(self, part: Part) -> Part:
        filters = [
            Filter(
                column=self._name(f.column),
                op=f.op,
                values=[self._name(v) if isinstance(v, str) else v for v in f.values],
                role=f.role,
            )
            for f in part.filters
        ]
        return part.model_copy(
            update={
                "table": self._name(part.table),
                "column": self._name(part.column) if part.column is not None else None,
                "other_column": self._name(part.other_column)
                if part.other_column is not None
                else None,
                "filters": filters,
            }
        )

    def restore(self, recipe: Recipe) -> Recipe:
        if not self._real:
            return recipe
        readings = [
            Reading(why=r.why, formula=r.formula, parts=[self._part(p) for p in r.parts])
            for r in recipe.other_readings
        ]
        return recipe.model_copy(
            update={"parts": [self._part(p) for p in recipe.parts], "other_readings": readings}
        )
