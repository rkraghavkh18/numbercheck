"""Rows that look like totals of other rows. A sum over all rows would count their values twice.

A label such as "Total" is enough. A weaker sign, such as "All regions", a row without any
label or an unknown word in the last row, counts only when the numbers add up.
"""

from __future__ import annotations

import re
from decimal import Decimal

from .data_model import Cell, Column

_WORD = (
    r"(?:(?:grand|sub|net|gross|overall|final|running)[\s-]*)?(?:totals?|sum|overall)"
    r"|(?:zwischen|gesamt)?summe|gesamt|insgesamt"
)
_TOTAL = re.compile(rf"\W*(?:{_WORD})\W*(?:\([^)]*\)\W*)?", re.IGNORECASE)
_NEAR_TOTAL = re.compile(
    rf"\W*(?:{_WORD})\b\W*(?:(?:for|of)\s+)?(?P<after>.*)|(?P<before>.*)\b(?:{_WORD})\W*",
    re.IGNORECASE,
)
_WEAK = re.compile(
    r"\W*(?:(?:grand|overall)\s+)?(?:average|avg|mean|all|combined|together|both)\b.*"
    r"|.*\b(?:average|avg|mean)\W*",
    re.IGNORECASE,
)
_ANY_WORD = re.compile(
    "total|sum|overall|gesamt|average|avg|mean|all|combined|together|both", re.IGNORECASE
)
_AVERAGE = re.compile(r"\b(?:average|avg|mean)\b", re.IGNORECASE)
FEWEST_ROWS = 3  # above a last row whose label is an unknown word: 100, 200, 300 can be chance

NONE = Decimal(0)


def find_totals(
    columns: list[Column],
    cells: list[list[Cell]],
    texts: list[dict[Cell, str]],
    values: list[dict[Cell, Decimal]],
) -> list[int]:
    """The positions of such rows among the records, from 0. `cells` holds a list for each column,
    `texts` what each cell was read as and `values` the same for numbers."""
    count = len(cells[0])
    labels = [i for i, c in enumerate(columns) if c.kind != "number"]
    usual = [i for i, c in enumerate(columns) if 2 * c.blanks < count]  # filled in most records
    sure: set[int] = set()
    maybe: dict[int, str] = {}
    for i, column in enumerate(columns):
        # a total row can also put a word into a column of numbers, such as a year
        words = texts[i] if column.kind == "text" else set(cells[i]) - texts[i].keys()
        if not _ANY_WORD.search("\n".join(w for w in words if isinstance(w, str))):
            continue
        found = {w: w for w in words if isinstance(w, str) and _looks_like_one(w)}
        if not found:
            continue
        groups = {str(w).strip().casefold() for w in words}
        for row, cell in enumerate(cells[i]):
            if cell not in found:
                continue
            label = found[str(cell)]
            near = _NEAR_TOTAL.fullmatch(label)
            first = all(_blank(cells[x][row]) for x in range(i))
            if _TOTAL.fullmatch(label) or (
                near
                and (
                    (first and "total" in label.casefold())
                    or any(_blank(cells[x][row]) for x in usual if x != i)
                    or _of_a_group(near, groups)
                )
            ):
                sure.add(row)
            else:
                maybe[row] = label
    keys = labels or [0]
    if all(columns[i].blanks for i in keys):
        for row in range(count):
            if row not in sure and all(_blank(cells[i][row]) for i in keys):
                maybe.setdefault(row, "")
    numbers = [
        [known.get(cell, NONE) for cell in cells[i]]
        for i, known in enumerate(values)
        if columns[i].kind == "number"
    ]
    if maybe:
        sure |= _adding_up(numbers, sure, maybe)
    last = count - 1
    if numbers and last not in sure and last - len(sure) >= FEWEST_ROWS:
        others_sum = [sum(n) - n[last] - sum(n[t] for t in sure) for n in numbers]
        if any(others_sum) and [n[last] for n in numbers] == others_sum:
            sure.add(last)
    return sorted(sure)


def _adding_up(numbers: list[list[Decimal]], sure: set[int], maybe: dict[int, str]) -> set[int]:
    """Which of the rows that may be totals hold what the rows above them add up to: those since
    the last total, or all records from the start."""
    out: set[int] = set()
    whole, part = [NONE] * len(numbers), [NONE] * len(numbers)
    records = since = at = 0
    for row in sorted(sure | maybe.keys()):
        part = [p + sum(n[at:row]) for p, n in zip(part, numbers, strict=True)]
        since += row - at
        at = row
        is_total = row in sure or any(
            _fits(n[row], total, rows, maybe[row])
            for n, w, p in zip(numbers, whole, part, strict=True)
            for total, rows in ((p, since), (w + p, records + since))
            if len(numbers) == 1 or not _goes_on_counting(n, row)
        )
        if is_total:
            out.add(row)
            whole = [w + p for w, p in zip(whole, part, strict=True)]
            part = [NONE] * len(numbers)
            records, since, at = records + since, 0, row + 1
    return out


def _goes_on_counting(values: list[Decimal], row: int) -> bool:
    """Invoice 3 after 1 and 2 is the next invoice and not their sum."""
    return row > 0 and values[row] == values[row - 1] + 1


def _fits(value: Decimal, total: Decimal, rows: int, label: str) -> bool:
    if not value or rows < (1 if label else 2):
        return False  # a second row without a label can simply repeat the first
    if _AVERAGE.search(label):
        total /= rows
    return abs(value - total) <= abs(total) / 1000  # the parts may have been rounded


def _looks_like_one(text: str) -> bool:
    if len(text) > 80 or not _ANY_WORD.search(text):
        return False
    return bool(_NEAR_TOTAL.fullmatch(text) or _WEAK.fullmatch(text))


def _blank(cell: Cell) -> bool:
    return isinstance(cell, str) and not cell.strip()


def _of_a_group(near: re.Match[str], groups: set[str]) -> bool:
    """ "North Total" in a column that also holds "North"."""
    rest = (near.group("after") or near.group("before") or "").strip(" \t:-–—").casefold()
    return bool(rest) and rest in groups
