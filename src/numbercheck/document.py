"""The report as one string plus the blocks it is made of.

Every position in NumberCheck is an offset into `Report.text`, so a number can be marked,
hidden or shown in place without searching for it again.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal, NamedTuple

from pydantic import BaseModel, ConfigDict


def visible(text: str) -> str:
    """Text without characters that can't be seen. Some of them turn the reading direction
    around, so that a figure looks like another one; others could carry a message that Claude
    reads and the user never sees."""
    if text.isprintable():
        return text
    return "".join(
        c
        if c.isprintable() or c in "\n\t" or unicodedata.category(c) == "Zs"
        else ""
        if unicodedata.category(c) in ("Cf", "Co", "Cn", "Cs")
        else " "
        for c in text
    )


_HIGH = str.maketrans(
    "0123456789+-()abcdefghijklmnoprstuvwxyzABDEGHIJKLMNOPRTUVW",
    "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂ",
)
_LOW = str.maketrans("0123456789+-()", "₀₁₂₃₄₅₆₇₈₉₊₋₍₎")
_MARK = re.compile(r"[\s,()\[\]*+-]*(?:(?:\d{1,3}|[A-Za-z])(?:[\s,()\[\]*+-]+|$))+")


def set_off(text: str, low: bool = False) -> str:
    """Raised text, such as a footnote mark, or lowered text, written so that it doesn't join
    what stands before it: 12 with a raised 1 is not 121, and a raised "a" after "crore" or
    139 doesn't make another word of them. An ordinal such as 1st stays one word."""
    if not any(c.isalnum() for c in text) or re.fullmatch(r"(?:st|nd|rd|th)\s*", text, re.I):
        return text
    if _MARK.fullmatch(text):
        text = text.translate(_LOW if low else _HIGH).translate(_HIGH)
        if not any(c.isalpha() for c in text):
            return text
    return " " + text


BlockKind = Literal["heading", "paragraph", "item", "table"]


class Span(NamedTuple):
    start: int
    end: int


class Block(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: BlockKind
    start: int
    end: int
    level: int = 0
    where: str = ""  # such as "footnote", "header" or "page 3"; empty for the main text
    rows: list[list[Span]] = []  # tables only: the cells, row by row
    wide: list[list[int]] = []  # how many columns each cell covers; empty when all cover one


class Report(BaseModel):
    name: str
    kind: Literal["md", "txt", "docx", "pdf"]
    text: str
    blocks: list[Block]
    sha256: str = ""
    notices: list[str] = []  # things the reader did that the user should know
    not_read: list[str] = []  # things in the file that were not read, such as "2 images"

    def part(self, span: Span | Block) -> str:
        return self.text[span.start : span.end]


class ReportBuilder:
    """Puts a report together block by block and keeps the offsets right."""

    def __init__(self) -> None:
        self._parts: list[str] = []
        self._length = 0
        self.blocks: list[Block] = []

    def _add(self, text: str) -> Span:
        start = self._length
        self._parts.append(text)
        self._length += len(text)
        return Span(start, self._length)

    def block(self, kind: BlockKind, text: str, level: int = 0, where: str = "") -> None:
        if not text.strip():
            return
        span = self._add(text)
        self.blocks.append(
            Block(kind=kind, start=span.start, end=span.end, level=level, where=where)
        )
        self._add("\n\n")

    def table(
        self, rows: list[list[str]], where: str = "", wide: list[list[int]] | None = None
    ) -> None:
        """`wide` has the shape of `rows`. A cell over three columns has 3 there, followed by two
        empty cells."""
        kept = [i for i, row in enumerate(rows) if any(cell.strip() for cell in row)]
        if not kept:
            return
        wide = [wide[i] for i in kept] if wide else []
        rows = [rows[i] for i in kept]
        start = self._length
        spans: list[list[Span]] = []
        for row in rows:
            cells = []
            for i, cell in enumerate(row):
                self._add(" | " if i else "| ")
                cells.append(self._add(" ".join(cell.split())))
            self._add(" |\n")
            spans.append(cells)
        self.blocks.append(
            Block(kind="table", start=start, end=self._length, where=where, rows=spans, wide=wide)
        )
        self._add("\n")

    @property
    def text(self) -> str:
        return "".join(self._parts)
