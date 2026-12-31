"""Checks that need only the report: totals that must equal their rows, and figures for the same
calculation that must not contradict each other."""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from typing import NamedTuple

from .document import Report
from .finder import Figure
from .judge import half_digit

_KINDS = r"(?:(?:grand|overall|company|group|sub)[\s-]*)?"
# "Total" and "Grand total (₹ lakh)" are the sum of their rows. "Total visitors" may be a measure of
# its own and "Total India" a part of the table
_TOTAL = re.compile(
    rf"\W*(?:{_KINDS}totals?|sum|in\s+total|all\s+(?:regions|products|stores|segments))"
    r"(?:\s*\([^()]*\))?\W*",
    re.IGNORECASE,
)
_SOME_TOTAL = re.compile(rf"\W*(?:{_KINDS}|(?:net|gross)[\s-]+)totals?\b", re.IGNORECASE)
_SUBTOTAL = re.compile(r"\W*sub[\s-]*totals?\b", re.IGNORECASE)
_WHOLE_TABLE = re.compile(r"\W*(?:grand|overall|company|group)\b", re.IGNORECASE)
# rows that are taken off, or that are a part of the row above them
_NOT_ADDED = re.compile(
    r"\W*(?:less|minus|deduct\w*|of\s+which|out\s+of\s+which|thereof|incl\w*|excl\w*|memo)\b",
    re.IGNORECASE,
)
_NOT_ADDITIVE = re.compile(
    r"average|\bavg\b|mean|median|ratio|\brate\b|%|per\s?cent|margin|\bper\b|share|growth|change|"
    r"index|score|price|unique|distinct|different|cumulative|running|"
    r"\b(?:largest|smallest|highest|lowest|maximum|minimum)\b|"
    # one customer can be in several rows
    r"\b(?:customers|clients|users|visitors|buyers|subscribers)\b",
    re.IGNORECASE,
)


class TotalCheck(NamedTuple):
    figure: str
    agrees: bool
    total: Decimal  # the sum of the printed rows, in the printed unit
    rows: int


def check_totals(report: Report, figures: list[Figure]) -> list[TotalCheck]:
    """Every total row is compared with the rows printed above it, allowing for rounding.
    Percentages, averages and ratios do not add up, so they are left alone."""
    cells: dict[tuple[int, int, int], list[Figure]] = defaultdict(list)
    for f in figures:
        if f.row > 0 and f.column > 0:
            cells[f.block, f.row, f.column].append(f)
    out: list[TotalCheck] = []
    for index, block in enumerate(report.blocks):
        if block.kind != "table" or len(block.rows) < 3:
            continue
        labels = [report.part(row[0]) if row else "" for row in block.rows]
        with_numbers = {r for b, r, _ in cells if b == index}
        first = min(with_numbers, default=1)
        if any(labels[r].strip() for r in range(1, first)):
            first = 1  # only a row without a label is a second row of headers, such as "Q1 | Q2"
        width = max(len(row) for row in block.rows)
        for column in range(1, width):
            header = report.part(block.rows[0][column]) if column < len(block.rows[0]) else ""
            if _NOT_ADDITIVE.search(header):
                continue
            lines: list[tuple[str, Figure | None]] = []
            for r in range(first, len(block.rows)):
                found = cells.get((index, r, column), [])
                text = report.part(block.rows[r][column]) if column < len(block.rows[r]) else ""
                if len(found) == 1:
                    lines.append((labels[r], found[0]))
                elif text.strip(" -–—"):
                    lines.append((labels[r], None))
            out += _check_column(lines)
    return out


def _check_column(lines: list[tuple[str, Figure | None]]) -> list[TotalCheck]:
    """The totals of one column. None stands for a cell that is not one number."""
    out = []
    rows: list[Figure] = []  # all rows that are no total
    group: list[Figure] = []  # those since the last total
    totals: list[Figure] = []
    plain = True  # every row is known to be a part of the total
    whole = True  # no total has ended a part of the table so far
    for label, figure in lines:
        if not _SOME_TOTAL.match(label) and not _TOTAL.fullmatch(label):
            if _NOT_ADDITIVE.search(label):
                continue
            if figure is None or figure.value is None or figure.unit or _NOT_ADDED.match(label):
                plain = False
            if figure is not None and figure.value is not None and not figure.unit:
                rows.append(figure)
                group.append(figure)
            continue
        if figure is not None:
            subtotal = _SUBTOTAL.match(label) is not None
            mine = rows if whole or _WHOLE_TABLE.match(label) else group
            mine = group if subtotal else mine
            checks = [_add_up(figure, x) for x in (mine, group, rows, totals) if x]
            fits = [c for c in checks if c and c.agrees]
            if not _TOTAL.fullmatch(label):
                plain = plain and bool(fits)  # it may measure something else
            else:
                check = fits[0] if fits else _add_up(figure, mine)
                if not fits and (not plain or _one_taken_off(figure, mine)):
                    check = None
                if check and check.rows > 1:
                    out.append(check)
                whole = whole and subtotal
            totals.append(figure)
        group = []
    return out


def _add_up(total: Figure, parts: list[Figure]) -> TotalCheck | None:
    if total.value is None or total.unit or total.hedge or any(p.hedge for p in parts):
        return None
    if any(p.scale != total.scale or p.currency != total.currency for p in parts):
        return None
    added = sum((p.value for p in parts if p.value is not None), Decimal(0))
    slack = half_digit(total) + sum((half_digit(p) for p in parts), Decimal(0))
    whole = all(p.decimals == 0 and p.scale == 1 and not p.currency for p in [*parts, total])
    if whole:
        slack = Decimal(0)  # counts are not rounded
    return TotalCheck(total.id, abs(added - total.value) <= slack, added, len(parts))


def _one_taken_off(total: Figure, parts: list[Figure]) -> bool:
    """Whether the total is right if one row is taken off: 500 sent, 50 returned, total 450."""
    for i, p in enumerate(parts):
        less = p.model_copy(update={"value": -(p.value or Decimal(0))})
        check = _add_up(total, [*parts[:i], less, *parts[i + 1 :]])
        if check and check.agrees:
            return True
    return False


def contradictions(figures: list[Figure], keys: dict[str, str]) -> list[tuple[str, str]]:
    """Pairs of figures with the same calculation whose printed values can't both be right."""
    groups: dict[str, list[Figure]] = defaultdict(list)
    for f in figures:
        if f.id in keys and f.value is not None and not f.hedge and not f.range_end:
            groups[keys[f.id]].append(f)
    out = []
    for group in groups.values():
        for i, a in enumerate(group):
            for b in group[i + 1 :]:
                if a.number is None or b.number is None or a.unit != b.unit:
                    continue
                slack = half_digit(a) * a.scale + half_digit(b) * b.scale
                if abs(abs(a.number) - abs(b.number)) > slack:
                    out.append((a.id, b.id))
    return out
