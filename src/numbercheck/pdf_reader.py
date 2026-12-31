"""PDF files with real text. A scan is refused with a plain message; there is no OCR.

A PDF holds letters and their places, not words, lines or tables. A page is read in steps:

  1. every letter is turned upright, and a letter that is drawn twice counts once
  2. letters in the cells of a ruled table are read cell by cell
  3. the others become words, lines, columns of text, and at last paragraphs
  4. the digits on the page are compared with those that were read, and what is missing is named
"""

from __future__ import annotations

import io
import re
import unicodedata
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterable
from itertools import pairwise
from statistics import median
from typing import Any, NamedTuple

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdftypes import resolve1
from pdfminer.psparser import PSLiteral
from pdfplumber.table import Table
from pdfplumber.utils.exceptions import PdfminerException
from pdfplumber.utils.pdfinternals import decode_text
from pdfplumber.utils.text import extract_words

from . import limits
from .document import Report, ReportBuilder, set_off
from .errors import FileRefused
from .numerals import NUMBER_WORDS

_CID = re.compile(r"\(cid:\d+\)")
_PAGE_NUMBER = re.compile(r"[-–\s]*\d{1,4}(?:\s*/\s*\d{1,4})?[-–\s]*")
_SENTENCE_END = (".", "!", "?", ":", ";")

Thing = dict[str, Any]  # a letter, a word or a line: its text, place and size
Box = tuple[float, float, float, float]  # left, top, right, bottom


# Letters -------------------------------------------------------------------------------------


def _turns(matrix: tuple[float, ...]) -> int:
    """How many quarter turns to the right bring a letter upright; -1 when it is slanted."""
    along, up = matrix[0], matrix[1]
    if min(abs(along), abs(up)) > 0.1 * max(abs(along), abs(up)):
        return -1
    if abs(along) >= abs(up):
        return 0 if along >= 0 else 2
    return 1 if up > 0 else 3


def _turned(box: Box, turns: int, width: float, height: float) -> Box:
    x0, top, x1, bottom = box
    if turns == 1:
        return height - bottom, x0, height - top, x1
    if turns == 2:
        return width - x1, height - bottom, width - x0, height - top
    if turns == 3:
        return top, width - x1, bottom, width - x0
    return box


class _Letters:
    """The letters of a page, each turned upright. Those with the same number of turns belong
    together."""

    def __init__(self, page: Any) -> None:
        self.by_turns: dict[int, list[Thing]] = defaultdict(list)
        self.unknown = 0
        self.overprinted = False
        self.places: dict[tuple[int, int, int], list[Thing]] = defaultdict(list)
        for c in page.chars:
            text = c["text"]
            box = (c["x0"], c["top"], c["x1"], c["bottom"])
            turns = _turns(c["matrix"])
            x0, top, x1, bottom = _turned(box, turns, page.width, page.height)
            size = round(c["size"] if turns in (0, -1) else bottom - top, 3)
            if not text or _CID.fullmatch(text):
                text = "\ufffd"
            self.add(
                turns,
                {
                    "text": text, "x0": x0, "top": top, "x1": x1, "bottom": bottom, "size": size,
                    "doctop": top, "upright": True, "told": False,
                    "at": ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2),  # on the page as it lies
                }
            )  # fmt: skip
        for letters in self.by_turns.values():
            with_spaces = {round(c["bottom"]) for c in letters if c["text"].isspace()}
            near = {y + d for y in with_spaces for d in (-1, 0, 1)}
            for c in letters:
                c["told"] = round(c["bottom"]) in near

    def add(self, turns: int, letter: Thing) -> None:
        """Some programs make bold or shadowed letters by drawing them twice, a little apart."""
        text, x, y = letter["text"], letter["x0"], letter["top"]
        if not text.isspace():
            near = max(0.15 * letter["size"], 0.01)
            column, row = int(x // near), int(y // near)
            for i in (column - 1, column, column + 1):
                for j in (row - 1, row, row + 1):
                    for other in self.places.get((turns, i, j), ()):
                        if abs(other["x0"] - x) >= near or abs(other["top"] - y) >= near:
                            continue
                        if other["text"] == text:
                            return
                        if other["text"].isdigit() and text.isdigit():  # nobody can tell which
                            self.overprinted = True
                            other["text"] = letter["text"] = "\ufffd"
            self.places[turns, column, row].append(letter)
            self.unknown += text == "\ufffd"
        self.by_turns[turns].append(letter)


# Words and lines -----------------------------------------------------------------------------


def _words(letters: list[Thing]) -> list[Thing]:
    """Letters joined into words. A line with space characters says itself where words end. Some
    programs write none, and there a small gap is all there is to see."""
    out: list[Thing] = []
    for told, gap in ((True, 0.2), (False, 0.15)):
        part = [c for c in letters if c["told"] is told]
        if part:
            out += extract_words(
                part, x_tolerance_ratio=gap, y_tolerance_ratio=0.2, extra_attrs=["size"]
            )
    return out


def _rows(words: list[Thing]) -> list[list[Thing]]:
    """Words at the same height, from left to right."""
    rows: list[list[Thing]] = []
    for word in sorted(words, key=lambda w: (round(w["bottom"], 1), w["x0"])):
        for row in reversed(rows[-4:]):
            big = max(row, key=lambda w: w["size"])
            overlap = min(big["bottom"], word["bottom"]) - max(big["top"], word["top"])
            if overlap > 0.5 * min(big["bottom"] - big["top"], word["bottom"] - word["top"]):
                row.append(word)
                break
        else:
            rows.append([word])
    return [sorted(row, key=lambda w: w["x0"]) for row in rows]


def _line(row: list[Thing]) -> Thing:
    """One line. Wide gaps cut it into `cells`, each with its words and its text."""
    size = median(w["size"] for w in row for _ in w["text"])
    base = median(w["bottom"] for w in row for _ in w["text"])
    middle = (min(w["top"] for w in row) + max(w["bottom"] for w in row)) / 2
    cells: list[tuple[list[Thing], str]] = []
    text = ""
    for i, word in enumerate(row):
        piece = word["text"]
        gap = word["x0"] - row[i - 1]["x1"] if i else 0
        if word["size"] < 0.8 * size:
            raised = (word["top"] + word["bottom"]) / 2 < middle
        else:
            raised = base - word["bottom"] > 0.25 * size
        if raised and gap < 0.5 * size:
            piece = set_off(piece)
        if not i or gap > 2.5 * size:
            text = piece
            cells.append(([word], text))
            continue
        text += ("" if gap < 0.12 * size else " ") + piece
        cells[-1] = ([*cells[-1][0], word], text)
    return {
        "text": "   ".join(t for _, t in cells),
        "cells": cells,
        "size": size,
        "top": min(w["top"] for w in row),
        "bottom": max(w["bottom"] for w in row),
        "x0": row[0]["x0"],
        "x1": max(w["x1"] for w in row),
    }


def _lines(words: list[Thing]) -> list[Thing]:
    return sorted((_line(row) for row in _rows(words)), key=lambda x: x["top"])


def _joined(first: str, then: str) -> str:
    """The text of two lines that follow each other. A word divided at the end of a line is put
    together: "1.2 mil-" and "lion". So that "two-thirds" and "year-on-year" keep their hyphen,
    it stays after a number word and before a word with another hyphen."""
    first, then = first.rstrip(), then.lstrip()
    if not (m := re.search(r"(\w+)[-‐\u00ad]$", first)):
        return f"{first} {then}".strip()
    rest = re.match(r"[^\W\d_]+(?![\w-])", then)
    divided = m.group(1)[-1].islower() and rest is not None and rest.group()[0].islower()
    if divided and rest and NUMBER_WORDS.fullmatch(m.group(1)):
        divided = re.fullmatch(r"teen(?:th)?|ty|tieth", rest.group()) is not None  # "seven-teen"
    return (first[:-1] if divided or first[-1] == "\u00ad" else first) + then


def _text(letters: list[Thing]) -> str:
    text = ""
    for line in _lines(_words(letters)):
        text = _joined(text, line["text"])
    return text


# Ruled tables --------------------------------------------------------------------------------


class _Ruled(NamedTuple):
    box: Box
    rows: list[list[str]]
    turns: int


def _taken(cell: Box, letters: list[Thing], heights: list[float]) -> list[Thing]:
    """The letters whose middle is in a cell. `letters` are sorted by height."""
    x0, top, x1, bottom = cell
    band = letters[bisect_left(heights, top) : bisect_left(heights, bottom)]
    return [c for c in band if x0 <= c["at"][0] < x1]


def _whole_words(letters: list[Thing], cells: dict[int, Box], page: Any) -> None:
    """A word that runs over the edge of its cell, or a label that a line of a chart goes through,
    isn't cut in two there. It belongs to the cell in which it starts."""

    def place(c: Thing) -> tuple[int, int, float]:
        return c["turns"], round(c["bottom"]), c["x0"]

    def edges(c: Thing) -> tuple[float, float]:
        cell = cells.get(id(c))
        box = _turned(cell, c["turns"], page.width, page.height) if cell else None
        return (box[0], box[2]) if box else (c["x0"], c["x1"])

    cut = False
    for a, b in pairwise(sorted((c for c in letters if not c["text"].isspace()), key=place)):
        touch = place(a)[:2] == place(b)[:2] and abs(b["x0"] - a["x1"]) < 0.1 * a["size"]
        slack = 0.05 * a["size"]
        over = a["x1"] > edges(a)[1] + slack or b["x0"] < edges(b)[0] - slack
        cut = touch and cells.get(id(a)) != cells.get(id(b)) and (cut or over)
        if cut and id(a) in cells:
            cells[id(b)] = cells[id(a)]
        elif cut:
            del cells[id(b)]


def _tables(page: Any, letters: _Letters) -> tuple[list[_Ruled], dict[int, list[Thing]]]:
    """The tables drawn with lines, and the words that are in none of them."""
    found = page.find_tables()
    pool = [{**c, "turns": t} for t, group in letters.by_turns.items() if t >= 0 for c in group]
    if found:
        pool.sort(key=lambda c: c["at"][1])
    heights = [c["at"][1] for c in pool]
    cells: dict[int, Box] = {}
    # the smallest first, so that a table in a cell of another table is read once
    for cell in sorted({c for t in found for c in t.cells}, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])):  # fmt: skip
        for c in _taken(cell, pool, heights):
            cells.setdefault(id(c), cell)
    _whole_words(pool, cells, page)
    inside: dict[Box | None, list[Thing]] = defaultdict(list)
    for c in pool:
        inside[cells.get(id(c))].append(c)
    words = {
        t: _words([c for c in inside[None] if c["turns"] == t])
        for t in sorted(letters.by_turns)
        if t >= 0
    }
    out = []
    for table in found:
        # counted by cells: long headers can stand sideways over short figures
        count = Counter(_directions(inside[cell])[0] for cell in table.cells if inside[cell])
        turns = max(sorted(count), key=lambda t: count[t], default=0)
        back = {_turned(c, turns, page.width, page.height): c for c in table.cells}
        upright = Table(page, list(back))
        rows = [[_cell(inside[back[c]]) if c else "" for c in row.cells] for row in upright.rows]
        words[turns] = _beside(upright, rows, words.get(turns, []))
        out.append(_Ruled(upright.bbox, rows, turns))
    return out, words


def _directions(letters: list[Thing]) -> list[int]:
    return [turns for turns, _ in Counter(c["turns"] for c in letters).most_common()]


def _cell(letters: list[Thing]) -> str:
    """The text of a cell. A header can stand sideways in it."""
    return " ".join(_text([c for c in letters if c["turns"] == t]) for t in _directions(letters))


def _beside(table: Table, rows: list[list[str]], words: list[Thing]) -> list[Thing]:
    """Words in the outline of a table where it has no lines, such as a corner, go to the place
    in the rows where a reader sees them. Returns the others, and with them what stands beside a
    row that has a label of its own."""
    left, top, right, bottom = table.bbox
    lefts = sorted({c[0] for c in table.cells})
    tops = sorted({c[1] for c in table.cells})
    cells = [row.cells for row in table.rows]
    within: list[Thing] = []
    outside: list[Thing] = []
    for w in words:
        x, y = (w["x0"] + w["x1"]) / 2, (w["top"] + w["bottom"]) / 2
        (within if left <= x < right and top <= y < bottom else outside).append(w)
    for line in _lines(within):
        for group, text in line["cells"]:
            first = group[0]
            r = bisect_right(tops, (first["top"] + first["bottom"]) / 2) - 1
            c = bisect_right(lefts, (first["x0"] + first["x1"]) / 2) - 1
            following = next((x for x in rows[r][c + 1 :] if x), "")
            labelled = (
                r > 0 and re.search(r"[^\W\d_]", following) and not re.search(r"\d", following)
            )
            if cells[r][c] is None and not labelled:
                rows[r][c] = _joined(rows[r][c], text)
            else:
                outside += group
    return outside


# Columns of text -----------------------------------------------------------------------------


class _Area(NamedTuple):
    """A part of a page that is read from top to bottom."""

    lines: list[Thing]
    tables: list[_Ruled]


def _wrapped(lines: list[Thing]) -> int:
    """How many lines go on in the next one: it starts with a small letter, and its first word
    had no room before. That is running text and not the cells of a table."""
    runs: list[list[Thing]] = []
    for line in lines:
        if runs and line["top"] - runs[-1][-1]["bottom"] < line["size"]:
            runs[-1].append(line)
        else:
            runs.append([line])
    count = 0
    for run in runs:
        edge = max(line["x1"] for line in run)
        for line, following in pairwise(run):
            first = following["cells"][0][0][0]
            no_room = line["x1"] + 0.2 * line["size"] + first["x1"] - first["x0"] > edge
            goes_on = first["text"][0].islower() and not line["text"].endswith(_SENTENCE_END)
            count += no_room and goes_on
    return count


def _wordy(lines: list[Thing]) -> bool:
    text = " ".join(x["text"] for x in lines)
    letters = sum(c.isalpha() for c in text)
    return len(text.split()) >= 3 * len(lines) and letters > 0.6 * len(text.replace(" ", ""))


def _ends_a_sentence(lines: list[Thing]) -> bool:
    return any(re.search(r"\w[.!?](?:\s|$)", x["text"]) for x in lines)


class _Band(NamedTuple):
    words: list[Thing]
    tables: list[_Ruled]
    side_by_side: bool


def _bands(words: list[Thing], tables: list[_Ruled], x: float, gap: float) -> tuple[list[_Band], int, bool]:  # fmt: skip
    """The page cut across, at everything that reaches over the empty strip left of `x`. Says
    how sure it is that the strip parts two columns of text, and whether it may do so."""

    def reaches_over(x0: float, x1: float) -> bool:
        return x0 < x - 0.5 and x1 > x - gap

    items: list[tuple[float, list[Thing], list[_Ruled], bool]] = [
        (min(w["top"] for w in row), row, [], any(reaches_over(w["x0"], w["x1"]) for w in row))
        for row in _rows(words)
    ]
    items += [(t.box[1], [], [t], reaches_over(t.box[0], t.box[2])) for t in tables]
    items.sort(key=lambda i: i[0])
    out: list[_Band] = []
    sure, perhaps = 0, False
    band: list[tuple[float, list[Thing], list[_Ruled], bool]] = []

    def close() -> None:
        nonlocal sure, perhaps
        if not band:
            return
        inside = [w for _, row, _, _ in band for w in row]
        left = _lines([w for w in inside if w["x0"] < x - 0.5])
        right = _lines([w for w in inside if w["x0"] >= x - 0.5])
        side_by_side = False
        if left and right:
            a, b = _wrapped(left), _wrapped(right)
            prose = [_wordy(x) and _ends_a_sentence(x) for x in (left, right)]
            enough = a >= 0.3 * (len(left) - 1) and b >= 0.3 * (len(right) - 1)
            side_by_side = all(prose) and enough and min(a, b) > 0 and a + b > 3
            sure += a + b if side_by_side else 0
            # text beside short lines could also be a table, so there it is only pointed out
            seems = any(prose) and (max(a, b) > 2 or (a + b > 0 and _wordy(left + right)))
            perhaps = perhaps or (seems and not side_by_side)
        out.append(_Band(inside, [t for _, _, ts, _ in band for t in ts], side_by_side))
        band.clear()

    for item in items:
        if item[3]:
            close()
            out.append(_Band(item[1], item[2], False))
        else:
            band.append(item)
    close()
    return out, sure, perhaps


def _areas(words: list[Thing], tables: list[_Ruled]) -> tuple[list[_Area], bool]:
    """The page in reading order: one column of text after the other where there is no doubt that
    they are columns, otherwise all of it from top to bottom. Also says whether that is unsure."""
    whole = [_Area(_lines(words), tables)]
    if not words:
        return whole, False
    gap = 0.8 * median(w["size"] for w in words)
    starts = sorted(
        w["x0"]
        for row in _rows(words)
        for before, w in pairwise([None, *row])
        if w and (before is None or w["x0"] - before["x1"] >= gap)
    )
    groups: list[list[float]] = []
    for x in starts:
        if groups and x - groups[-1][0] < 2:
            groups[-1].append(x)
        else:
            groups.append([x])
    likely = sorted((g for g in groups[1:] if len(g) > 1), key=len, reverse=True)[:6]
    cuts = [_bands(words, tables, g[0], gap) for g in likely]
    best = max(range(len(cuts)), key=lambda i: cuts[i][1], default=-1)
    if best < 0 or not cuts[best][1]:
        return whole, any(perhaps for _, _, perhaps in cuts)
    x = likely[best][0]
    out: list[_Area] = []
    unsure = cuts[best][2]
    rest: tuple[list[Thing], list[_Ruled]] = ([], [])

    def full_width() -> None:
        if rest[0] or rest[1]:
            out.append(_Area(_lines(rest[0]), list(rest[1])))
            rest[0].clear()
            rest[1].clear()

    for band in cuts[best][0]:
        if not band.side_by_side:
            rest[0].extend(band.words)
            rest[1].extend(band.tables)
            continue
        full_width()
        for left in (True, False):
            areas, doubt = _areas(
                [w for w in band.words if (w["x0"] < x - 0.5) is left],
                [t for t in band.tables if (t.box[0] < x - 0.5) is left],
            )
            out += areas
            unsure = unsure or doubt
    full_width()
    return out, unsure


# Blocks --------------------------------------------------------------------------------------


class _Piece(NamedTuple):
    """What becomes a block: a paragraph, a table or a page number."""

    top: float
    kind: str
    lines: list[Thing]
    rows: list[list[str]]
    title: bool  # a page number or a running title at the edge of the page

    @property
    def text(self) -> str:
        text = ""
        for line in self.lines:
            text = _joined(text, line["text"])
        return text


def _pieces(area: _Area, height: float) -> list[_Piece]:
    out = [_Piece(t.box[1], "table", [], t.rows, False) for t in area.tables]
    paragraph: list[Thing] = []
    grid: list[Thing] = []

    def at_edge(line: Thing) -> bool:
        return bool(line["top"] < 0.08 * height or line["bottom"] > 0.92 * height)

    def far(line: Thing) -> bool:
        """Whether a line stands apart from the text, as running titles do."""
        gaps = (max(x["top"] - line["bottom"], line["top"] - x["bottom"]) for x in area.lines)
        return all(g > 1.5 * line["size"] for g in gaps if g > 0)

    def stretched(i: int) -> bool:
        """Text set to the full width of its column has wide gaps in a line with few words. Such a
        line is just as long as the one before or after it."""
        line = area.lines[i]
        return any(
            len(x["cells"]) == 1
            and max(abs(x["x0"] - line["x0"]), abs(x["x1"] - line["x1"])) < 1
            and abs(x["top"] - line["top"]) < 2 * line["size"]
            for x in area.lines[max(0, i - 1) : i + 2]
        )

    def flush() -> None:
        if paragraph:
            title = len(paragraph) == 1 and at_edge(paragraph[0]) and far(paragraph[0])
            out.append(_Piece(paragraph[0]["top"], "text", list(paragraph), [], title))
            paragraph.clear()

    def flush_grid() -> None:
        """Lines with the same number of wide gaps are the rows of a table without rules."""
        if len(grid) > 1:
            cells = [[text for _, text in x["cells"]] for x in grid]
            out.append(_Piece(grid[0]["top"], "table", [], cells, False))
        elif grid:
            out.append(_Piece(grid[0]["top"], "text", list(grid), [], False))
        grid.clear()

    for i, line in enumerate(area.lines):
        if len(line["cells"]) > 1 and stretched(i):
            text = " ".join(line["text"].split())
            line |= {"text": text, "cells": [([w for g, _ in line["cells"] for w in g], text)]}
        if grid and len(line["cells"]) != len(grid[-1]["cells"]):
            flush_grid()
        if len(line["cells"]) > 1:
            flush()
            grid.append(line)
            continue
        if at_edge(line) and _PAGE_NUMBER.fullmatch(line["text"]):
            flush()
            out.append(_Piece(line["top"], "number", [line], [], True))
            continue
        if paragraph:
            last = paragraph[-1]
            apart = line["top"] - last["bottom"] > 0.7 * last["size"]
            if apart or abs(line["size"] - last["size"]) > 0.6:
                flush()
        paragraph.append(line)
    flush()
    flush_grid()
    return sorted(out, key=lambda p: p.top)


def _go_on(before: list[_Piece], after: list[_Piece]) -> None:
    """Put a paragraph together that starts in one column or page and ends in the next, so that
    "1.2" at the end of one keeps the "lakh" at the start of the other."""
    here = next((i for i, p in enumerate(after) if not p.title or p.text[:1].islower()), None)
    if here is None or after[here].kind != "text" or not after[here].text[:1].islower():
        return
    size = after[here].lines[0]["size"]
    for i in range(len(before) - 1, -1, -1):
        piece = before[i]
        if piece.title or (piece.lines and abs(piece.lines[-1]["size"] - size) > 0.6):
            continue  # a running title or a footnote
        if piece.kind == "text" and not piece.text.endswith(_SENTENCE_END):
            before[i] = piece._replace(lines=piece.lines + after.pop(here).lines)
        return


# Everything that isn't text of a page --------------------------------------------------------


def _name(value: Any) -> str:
    value = resolve1(value)
    return str(value.name) if isinstance(value, PSLiteral) else ""


def _entry(value: Any, *names: str) -> Any:
    """An entry in nested dictionaries, or None. Any of them can have the wrong form."""
    for name in names:
        value = resolve1(value)
        value = value.get(name) if isinstance(value, dict) else None
    return resolve1(value)


def _list(value: Any) -> list[Any]:
    value = resolve1(value)
    return value if isinstance(value, list) else []


def _attached(tree: Any, depth: int = 0) -> int:
    """How many files a tree of names holds."""
    if depth > 20:
        return 0
    kids = _list(_entry(tree, "Kids"))
    return len(_list(_entry(tree, "Names"))) // 2 + sum(_attached(k, depth + 1) for k in kids)


def _on_top(page: Any) -> Counter[str]:
    """Comments and form fields: a viewer shows them, but they aren't text of the page."""
    out: Counter[str] = Counter()
    for item in _list(page.page_obj.annots):
        kind = _name(_entry(item, "Subtype"))
        if kind == "Widget":
            value = _entry(item, "V") or _entry(item, "Parent", "V")
            if isinstance(value, bytes | str):
                value = decode_text(value).strip()
            if value and isinstance(value, str | list):  # a tick is a name, and no figure
                out["filled-in form field"] += 1
        elif kind == "FileAttachment":
            out["attached file"] += 1
        elif kind not in ("", "Link", "Popup"):
            out["comment"] += 1
    return out


def _numbered(pages: Iterable[int]) -> str:
    """ "page 3", or "pages 1 to 4, 7"."""
    runs: list[list[int]] = []
    for n in sorted(set(pages)):
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    text = ", ".join(str(r[0]) if len(r) == 1 else f"{r[0]} to {r[-1]}" for r in runs)
    return f"page{'s' if len(runs) > 1 or len(runs[0]) > 1 else ''} {text}"


def _digits(texts: Iterable[str]) -> Counter[int]:
    return Counter(d for t in texts for c in t if (d := unicodedata.digit(c, -1)) >= 0)


# Putting it together -------------------------------------------------------------------------


def _open(content: bytes) -> Any:
    try:
        return pdfplumber.open(io.BytesIO(content))
    except PDFPasswordIncorrect as exc:
        raise FileRefused(
            "This PDF is protected with a password. Remove it and try again."
        ) from exc
    except PdfminerException as exc:
        if exc.args and isinstance(exc.args[0], PDFPasswordIncorrect):
            raise FileRefused(
                "This PDF is protected with a password. Remove it and try again."
            ) from exc
        raise FileRefused("This PDF is damaged and cannot be read.") from exc


class _Reading:
    """What was read so far, and what was not."""

    def __init__(self) -> None:
        self.parts: list[tuple[str, int, list[_Piece]]] = []  # where, how it is turned, and what
        self.skipped: Counter[str] = Counter()
        self.pages: dict[str, list[int]] = defaultdict(list)  # with something to point out
        self.letters = 0
        self.unknown = 0

    def page(self, page: Any) -> None:
        number = page.page_number
        letters = _Letters(page)
        tables, words = _tables(page, letters)
        read: list[_Piece] = []
        for turns in sorted(words):
            areas, unsure = _areas(words[turns], [t for t in tables if t.turns == turns])
            height = page.width if turns % 2 else page.height
            for area in areas:
                pieces = _pieces(area, height)
                self.parts.append((f"page {number}", turns, pieces))
                read += pieces
            if unsure:
                self.pages["columns"].append(number)
        self.letters += len(page.chars)
        self.unknown += letters.unknown
        self.skipped["image"] += len(page.images)
        self.skipped += _on_top(page)
        shapes = len(page.lines) + len(page.rects) + len(page.curves)
        if all(c["text"].isspace() for c in page.chars) and (page.images or shapes > 1):
            self.pages["empty"].append(number)
        if any(c["text"].isalnum() for c in letters.by_turns.get(-1, ())):
            self.pages["slanted"].append(number)
        if letters.overprinted:
            self.pages["overprinted"].append(number)
        there = _digits(c["text"] for t, group in letters.by_turns.items() if t >= 0 for c in group)
        got = _digits(text for p in read for row in ([p.text], *p.rows) for text in row)
        if there - got:
            self.pages["digits"].append(number)
        for line in (x for p in read for x in p.lines):
            del line["cells"]  # the words have done their work, and 300 pages of them are heavy

    def not_read(self) -> list[str]:
        out = [f"{n} {what}{'s' if n > 1 else ''}" for what, n in self.skipped.items() if n]
        if self.unknown:
            n = self.unknown
            out.append(f"{n} character{'s' if n > 1 else ''} the PDF does not identify")
        for kind, what in (
            ("empty", "{}, without any text"),
            ("slanted", "slanted text on {}"),
            ("overprinted", "digits printed on top of each other on {}"),
            ("digits", "some digits on {}"),
        ):
            if self.pages[kind]:
                out.append(what.format(_numbered(self.pages[kind])))
        return out

    def notices(self) -> list[str]:
        out = [
            "PDF text is put back together from its position on the page. Charts drawn as shapes "
            "cannot be told apart from decoration, so they are not listed."
        ]
        if self.pages["columns"]:
            out.append(
                f"On {_numbered(self.pages['columns'])}, text may stand in columns side by side. "
                "It was read line by line across the page, so check the sentences there."
            )
        return out


def read_pdf(name: str, content: bytes) -> Report:
    reading = _Reading()
    with _open(content) as pdf:
        if len(pdf.pages) > limits.PAGES:
            raise FileRefused(f"This PDF has {len(pdf.pages)} pages. The limit is {limits.PAGES}.")
        for page in pdf.pages:
            reading.page(page)
            page.close()
        reading.skipped["attached file"] += _attached(
            _entry(pdf.doc.catalog, "Names", "EmbeddedFiles")
        )
    if reading.letters < 20:
        raise FileRefused(
            "This PDF is a scan or a picture: it has no text to read. NumberCheck cannot read "
            "scans. Use the original file, or a PDF exported from it."
        )
    sizes: Counter[float] = Counter()
    for _, _, pieces in reading.parts:
        for line in (x for p in pieces for x in p.lines):
            sizes[round(line["size"], 1)] += len(line["text"])
    body = sizes.most_common(1)[0][0] if sizes else 10.0
    upright = [pieces for _, turns, pieces in reading.parts if turns == 0]
    for before, after in reversed(list(pairwise(upright))):
        _go_on(before, after)
    out = ReportBuilder()
    for where, _, pieces in reading.parts:
        for piece in pieces:
            if piece.kind == "table":
                out.table(piece.rows, where)
            elif piece.kind == "number":
                out.block("paragraph", piece.text, 0, f"{where} page number")
            else:
                size = piece.lines[0]["size"]
                big = size > body + 0.8 and len(piece.text) < 200
                level = 1 if size > body * 1.5 else 2
                out.block("heading" if big else "paragraph", piece.text, level if big else 0, where)
    return Report(
        name=name,
        kind="pdf",
        text=out.text,
        blocks=out.blocks,
        notices=reading.notices(),
        not_read=reading.not_read(),
    )
