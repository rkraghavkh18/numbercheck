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

_TOTAL = re.compile(
    r"\W*(?:(?:grand|sub|overall|net|gross|company|group)[\s-]*)?totals?\b|\W*(?:sum|in\s+total|all\s+(?:regions|products|stores|segments))\W*$",
    re.IGNORECASE,
)
_SUBTOTAL = re.compile(r"\W*sub[\s-]*totals?\b", re.IGNORECASE)
_NOT_ADDITIVE = re.compile(
    r"average|\bavg\b|mean|median|ratio|\brate\b|%|per\s?cent|margin|\bper\b|share|growth|change|"
    r"index|score|price",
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
        width = max(len(row) for row in block.rows)
        for column in range(1, width):
            header = report.part(block.rows[0][column]) if column < len(block.rows[0]) else ""
            if _NOT_ADDITIVE.search(header):
                continue
            running: list[Figure] = []  # rows since the last subtotal
            everything: list[Figure] = []
            usable = True
            for r in range(1, len(block.rows)):
                found = cells.get((index, r, column), [])
                text = report.part(block.rows[r][column]) if column < len(block.rows[r]) else ""
                is_total = _TOTAL.match(labels[r]) is not None
                if not is_total:
                    if _NOT_ADDITIVE.search(labels[r]):
                        continue
                    if len(found) == 1 and found[0].value is not None and not found[0].unit:
                        running.append(found[0])
                        everything.append(found[0])
                    elif text.strip(" -–—"):
                        usable = False
                    continue
                parts = running if _SUBTOTAL.match(labels[r]) else everything
                if usable and len(found) == 1 and len(parts) > 1:
                    if (check := _add_up(found[0], parts)) is not None:
                        out.append(check)
                running = []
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
