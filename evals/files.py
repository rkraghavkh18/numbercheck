"""The same report as Word or PDF, and the same table as Excel."""

from __future__ import annotations

import csv
import datetime as dt
import io

import openpyxl
from docx import Document
from fpdf import FPDF

Block = str | list[list[str]]


def _heading(text: str) -> tuple[int, str]:
    level = len(text) - len(text.lstrip("#"))
    return level, text.lstrip("# ")


def as_docx(blocks: list[Block]) -> bytes:
    document = Document()
    for block in blocks:
        if isinstance(block, str):
            level, text = _heading(block)
            if level:
                document.add_heading(text, level)
            else:
                document.add_paragraph(text)
            continue
        table = document.add_table(len(block), len(block[0]))
        for i, line in enumerate(block):
            for j, text in enumerate(line):
                table.cell(i, j).text = text
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def as_pdf(blocks: list[Block]) -> bytes:
    """With the built-in font, which has no rupee sign and no long minus."""
    pdf = FPDF()
    pdf.set_creation_date(dt.datetime(2026, 12, 31, tzinfo=dt.UTC))
    pdf.add_page()
    for block in blocks:
        if isinstance(block, str):
            level, text = _heading(block.replace("−", "-"))
            pdf.set_font("Helvetica", "B" if level else "", 16 - 2 * level if level else 11)
            pdf.multi_cell(0, 6, text, new_x="LMARGIN", new_y="NEXT")
            pdf.ln(3)
            continue
        pdf.set_font("Helvetica", "", 10)
        with pdf.table(text_align="LEFT") as table:
            for line in block:
                row = table.row()
                for text in line:
                    row.cell(text.replace("−", "-"))
        pdf.ln(4)
    return bytes(pdf.output())


def as_xlsx(content: bytes, name: str) -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = name
    lines = list(csv.reader(io.StringIO(content.decode())))
    sheet.append(lines[0])
    for line in lines[1:]:
        cells: list[object] = []
        for text in line:
            try:
                cells.append(dt.date.fromisoformat(text))
                continue
            except ValueError:
                pass
            try:
                cells.append(float(text) if "." in text else int(text))
            except ValueError:
                cells.append(text)
        sheet.append(cells)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
