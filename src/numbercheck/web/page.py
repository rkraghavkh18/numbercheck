"""The report as a page: its blocks with every number marked where it stands.

Nothing here makes HTML. It cuts the text into runs, and the templates escape every one of them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import NamedTuple

from ..document import Block, Report, Span, visible
from ..engine import Check
from ..finder import Figure
from ..recipe import one_line

HIDDEN = re.compile(r"(\[\[(?:n\d+(?:: \w+)?|\?)\]\])")
_EMPHASIS = re.compile(r"(?<![\w*])([*_`])(?=\S)([^*_`]+?)(?<=\S)\1(?![\w*])")


class Run(NamedTuple):
    text: str
    bold: bool = False
    figure: str = ""  # the id of a number
    unread: bool = False


class Cell(NamedTuple):
    runs: list[Run]
    header: str  # "col", "row" or empty
    number: bool


class Shown(NamedTuple):
    kind: str  # heading, paragraph, item or table
    level: int
    where: str
    runs: list[Run]
    rows: list[list[Cell]]


class _Marks:
    def __init__(self, check: Check) -> None:
        self.markdown = check.report.kind == "md"
        spots = [(f.start, f.end, f.id) for f in check.findings.figures]
        spots += [(x.start, x.end, "") for x in check.findings.unread]
        self.spots = sorted(spots)
        self.next = 0

    def runs(self, report: Report, start: int, end: int) -> list[Run]:
        """Blocks and cells come in reading order, so the marks are walked through only once."""
        out: list[Run] = []
        bold = False
        at = start

        def text(piece: str) -> None:
            nonlocal bold
            if not self.markdown:
                out.append(Run(visible(piece)))
                return
            for i, bit in enumerate(re.split(r"\*\*|__", _EMPHASIS.sub(r"\2", piece))):
                bold = bold ^ (i > 0)
                if bit:
                    out.append(Run(visible(bit), bold))

        while self.next < len(self.spots) and self.spots[self.next][0] < start:
            self.next += 1
        while self.next < len(self.spots) and self.spots[self.next][0] < end:
            a, b, id = self.spots[self.next]
            self.next += 1
            if a < at:
                continue
            text(report.text[at:a])
            out.append(Run(_plain(report, a, b), bold, id, not id))
            at = b
        text(report.text[at:end])
        return [r for r in out if r.text]


def _plain(report: Report, start: int, end: int) -> str:
    text = visible(report.text[start:end])
    return re.sub(r"[*_`]", "", text) if report.kind == "md" else text


def printed(check: Check, figure: Figure) -> str:
    """A number exactly as its mark in the report shows it."""
    return _plain(check.report, figure.start, figure.end)


def _trim(report: Report, block: Block) -> Span:
    text = report.text[block.start : block.end]
    if block.kind == "heading" and (m := re.match(r"#+\s*", text)):
        return Span(block.start + m.end(), block.end)
    if block.kind == "item" and (m := re.match(r"\s*[-*+•]\s+", text)):
        return Span(block.start + m.end(), block.end)
    return Span(block.start, block.end)


def pages(check: Check) -> list[Shown]:
    marks = _Marks(check)
    report = check.report
    numbers = {(f.block, f.row, f.column) for f in check.findings.figures if f.row >= 0}
    out = []
    for index, block in enumerate(report.blocks):
        where = one_line(block.where, 60)
        if block.kind != "table":
            runs = marks.runs(report, *_trim(report, block))
            out.append(Shown(block.kind, max(1, block.level), where, runs, []))
            continue
        rows = []
        for i, spans in enumerate(block.rows):
            row = []
            for j, s in enumerate(spans):
                header = "col" if i == 0 else "row" if j == 0 else ""
                number = (index, i, j) in numbers or (i == 0 and (index, 1, j) in numbers)
                row.append(Cell(marks.runs(report, s.start, s.end), header, number))
            rows.append(row)
        out.append(Shown("table", 0, where, [], rows))
    return out


def grouped(blocks: Iterable[Shown]) -> list[list[Shown]]:
    """List items that follow each other belong into one list."""
    out: list[list[Shown]] = []
    for b in blocks:
        if b.kind == "item" and out and out[-1][0].kind == "item":
            out[-1].append(b)
        else:
            out.append([b])
    return out


def markers(text: str) -> list[tuple[str, bool]]:
    """What Claude sees, cut so that the markers can be shown as covered figures."""
    return [(piece, bool(i % 2)) for i, piece in enumerate(HIDDEN.split(text)) if piece]
