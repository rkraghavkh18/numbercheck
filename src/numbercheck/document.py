"""The report as one string plus the blocks it is made of.

Every position in NumberCheck is an offset into `Report.text`, so a number can be marked,
hidden or shown in place without searching for it again.
"""

from __future__ import annotations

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

    def table(self, rows: list[list[str]], where: str = "") -> None:
        rows = [row for row in rows if any(cell.strip() for cell in row)]
        if not rows:
            return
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
            Block(kind="table", start=start, end=self._length, where=where, rows=spans)
        )
        self._add("\n")

    @property
    def text(self) -> str:
        return "".join(self._parts)
