"""Phase 1: files are read completely, or what was not read is named."""

from __future__ import annotations

import csv
import io
import os
import re
import time
import zipfile
from pathlib import Path

import openpyxl
import pytest
from docx import Document
from fpdf import FPDF

from numbercheck.data_model import DataFile, DateOrder
from numbercheck.errors import FileRefused
from numbercheck.finder import find_numbers
from numbercheck.numerals import NumberStyle
from numbercheck.worker import read_data, read_report

from .helpers import docx, p, r


def load(
    content: str | bytes, name: str = "d.csv", style: NumberStyle = "western", dates: DateOrder = ""
) -> tuple[DataFile, list[list[list[str]]]]:
    raw = content.encode() if isinstance(content, str) else content
    with read_data(name, raw, style, dates) as file:
        rows = [
            [row[:-1] for row in csv.reader(Path(t.path).read_text(encoding="utf-8").splitlines())]
            for t in file.tables
        ]
        return file, rows


def xlsx(book: openpyxl.Workbook) -> bytes:
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# Word ---------------------------------------------------------------------------------------

BOX = (
    '<w:p><w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline><a:graphic>'
    '<a:graphicData uri="x"><wps:wsp><wps:txbx><w:txbxContent>{}</w:txbxContent></wps:txbx></wps:wsp>'
    "</a:graphicData></a:graphic></wp:inline></w:drawing></mc:Choice><mc:Fallback><w:pict><v:shape>"
    "<v:textbox><w:txbxContent>{}</w:txbxContent></v:textbox></v:shape></w:pict></mc:Fallback>"
    "</mc:AlternateContent></w:r></w:p>"
)
PICTURE = (
    "<w:p><w:r><w:drawing><wp:inline><a:graphic><a:graphicData><pic:pic/></a:graphicData>"
    "</a:graphic></wp:inline></w:drawing></w:r></w:p>"
)
CHART = PICTURE.replace("<pic:pic/>", '<c:chart r:id="r9"/>')


def test_a_number_in_every_part_of_a_word_file_is_listed_or_named() -> None:
    body = (
        p("Body 101 units.")
        + f'<w:p>{r("Inserted ")}<w:ins w:id="1">{r("102 units")}</w:ins></w:p>'
        + f'<w:p>{r("Deleted ")}<w:del w:id="2"><w:r><w:delText>103 units</w:delText></w:r></w:del></w:p>'
        + f'<w:p><w:sdt><w:sdtContent>{r("Control 104 units")}</w:sdtContent></w:sdt></w:p>'
        + f"<w:sdt><w:sdtContent>{p('Block control 105 units')}</w:sdtContent></w:sdt>"
        + f'<w:p>{r("Hidden 106 units", "<w:vanish/>")}</w:p>'
        + f'<w:p>{r("Not hidden 107 units", "<w:vanish w:val=\'0\'/>")}</w:p>'
        + BOX.format(p("Box 108 units"), p("Box 108 units"))
        + PICTURE
        + CHART
        + "<w:tbl><w:tr><w:tc><w:p/></w:tc><w:tc>" + p("Q1") + "</w:tc></w:tr><w:tr><w:tc>"
        + p("North") + "</w:tc><w:tc>" + p("109") + "</w:tc></w:tr></w:tbl>"
        + f'<w:p><w:hyperlink>{r("Link 110 units")}</w:hyperlink></w:p>'
        + f'<w:p w:x="1"><w:pPr><w:pStyle w:val="Secret"/></w:pPr>{r("Hidden by style 111 units")}</w:p>'
    )  # fmt: skip
    note = '<w:{0} w:id="0" w:type="separator">{2}</w:{0}><w:{0} w:id="2">{1}</w:{0}>'
    content = docx(
        body,
        {
            "header": p("Header 201 units"),
            "footer": p("Footer 202 units"),
            "footnotes": note.format("footnote", p("Footnote 203 units"), p("999")),
            "endnotes": note.format("endnote", p("Endnote 204 units"), p("999")),
            "comments": f'<w:comment w:id="0">{p("Comment 205 units")}</w:comment>',
        },
        styles='<w:style w:styleId="Secret"><w:name w:val="Secret"/><w:rPr><w:vanish/></w:rPr></w:style>',
    )
    report = read_report("r.docx", content)
    listed = {int(f.value) for f in find_numbers(report).figures if f.value is not None}
    assert listed == {101, 102, 104, 105, 107, 108, 109, 110, 201, 202, 203, 204}
    assert report.not_read == [
        "1 image", "1 chart", "1 comment", "2 pieces of hidden text",
    ]  # fmt: skip
    assert any("tracked changes" in n for n in report.notices)
    assert "103" not in report.text and "106" not in report.text and "111" not in report.text
    assert report.text.count("108") == 1  # a text box is stored twice in the file


def test_word_superscripts_do_not_join_the_number() -> None:
    body = f"<w:p>{r('Sales were ₹4.57')}{r('2', "<w:vertAlign w:val='superscript'/>")}{r(' crore')}</w:p>"
    found = find_numbers(read_report("r.docx", docx(body)))
    assert [str(f.value) for f in found.figures] == ["4.57"]


def test_word_page_fields_and_contents_are_not_figures() -> None:
    field = (
        '<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText>{}</w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>{}<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>'
    )
    body = (
        field.format(" PAGE ", r("7"))
        + field.format(' TOC \\o "1-3" ', r("Sales 12"))
        + p("9 units")
    )
    report = read_report("r.docx", docx(body))
    assert [f.text for f in find_numbers(report).figures] == ["9"]
    assert report.not_read == ["1 table of contents"]


def test_a_file_saved_by_a_word_library_reads_the_same() -> None:
    document = Document()
    document.add_heading("Sales", 1)
    document.add_paragraph("Net sales were ₹4.57 crore.")
    table = document.add_table(rows=2, cols=2)
    for cell, text in zip(
        [c for row in table.rows for c in row.cells],
        ["Region", "₹ lakh", "North", "139.95"],
        strict=True,
    ):
        cell.text = text
    out = io.BytesIO()
    document.save(out)
    report = read_report("r.docx", out.getvalue())
    assert report.blocks[0].kind == "heading"
    found = find_numbers(report).figures
    assert [str(f.number) for f in found] == ["45700000.00", "13995000.00"]
    assert found[1].row_label == "North"


# PDF ----------------------------------------------------------------------------------------


def pdf(lines: list[str], table: list[list[str]] | None = None, borders: bool = True) -> bytes:
    page = FPDF()
    page.add_page()
    page.set_font("Helvetica", size=11)
    for line in lines:
        page.multi_cell(0, 6, line, new_x="LMARGIN", new_y="NEXT")
        page.ln(3)
    for row in table or []:
        for cell in row:
            page.cell(45, 8, cell, border=1 if borders else 0)
        page.ln()
    return bytes(page.output())


@pytest.mark.parametrize("borders", [True, False])
def test_pdf_text_and_tables(borders: bool) -> None:
    content = pdf(
        ["Net sales were Rs 4.57 crore, up 17.7% on the quarter."],
        [
            ["Net sales (Rs lakh)", "Q1", "Q2"],
            ["North", "148.50", "139.95"],
            ["South", "107.55", "164.03"],
        ],
        borders,
    )
    found = find_numbers(read_report("r.pdf", content)).figures
    assert [f.text for f in found] == [
        "Rs 4.57 crore",
        "17.7%",
        "148.50",
        "139.95",
        "107.55",
        "164.03",
    ]
    assert (found[5].row_label, found[5].column_header, str(found[5].number)) == (
        "South",
        "Q2",
        "16403000.00",
    )


def test_a_scan_is_refused_in_plain_words() -> None:
    with pytest.raises(FileRefused, match="scan"):
        read_report("r.pdf", pdf([]))


def test_a_pdf_with_a_password_is_refused() -> None:
    page = FPDF()
    page.set_encryption(owner_password="a", user_password="b")  # noqa: S106 - a test file
    page.add_page()
    page.set_font("Helvetica", size=11)
    page.cell(0, 6, "Net sales were 4.57 crore and more words.")
    with pytest.raises(FileRefused, match="password"):
        read_report("r.pdf", bytes(page.output()))


# Data ---------------------------------------------------------------------------------------


def test_column_types_are_decided_from_all_values() -> None:
    lines = [
        f"{i:03d},{i}.5,2026-07-{i % 28 + 1:02d},{'North' if i % 2 else 'South'}"
        for i in range(1, 101)
    ]
    file, rows = load("code,amount,day,region\n" + "\n".join(lines))
    assert [c.kind for c in file.tables[0].columns] == ["text", "number", "date", "text"]
    assert rows[0][0] == ["001", "1.5", "2026-07-02", "North"]


def test_a_few_unreadable_numbers_are_counted_and_many_make_it_text() -> None:
    file, rows = load("amount\n" + "\n".join(["10"] * 97 + ["n/a"] * 3))
    column = file.tables[0].columns[0]
    assert (column.kind, column.unreadable) == ("number", 3)
    assert rows[0][99] == [""]
    file, _ = load("amount\n" + "\n".join(["10"] * 90 + ["n/a"] * 10))
    assert file.tables[0].columns[0].kind == "text"


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("₹4,56,500.50", "456500.5"), ("$1,234", "1234"), ("(500)", "-500"), ("500-", "-500"),
        ("-₹5", "-5"), ("12.5%", "0.125"), ("1.2E+05", "120000"), ("1 234,5", None),
    ],
)  # fmt: skip
def test_number_cells(cell: str, expected: str | None) -> None:
    file, rows = load(f'amount\n"{cell}"\n')
    column = file.tables[0].columns[0]
    assert column.kind == ("number" if expected else "text")
    if expected:
        assert rows[0] == [[expected]]


def test_day_and_month_order_is_asked_for_when_the_data_does_not_prove_it() -> None:
    file, _ = load("day,n\n03/04/2026,1\n05/06/2026,2\n")
    assert file.tables[0].columns[0].date_order_needed
    _, rows = load("day,n\n03/04/2026,1\n05/06/2026,2\n", dates="day_first")
    assert rows[0][0][0] == "2026-04-03"
    _, rows = load("day,n\n03/04/2026,1\n05/26/2026,2\n")
    assert rows[0][0][0] == "2026-03-04"


def test_a_total_row_and_uneven_rows_are_doubts() -> None:
    file, _ = load("region,amount\nNorth,1\nTotal,1\n")
    assert "total" in file.tables[0].doubts[0]
    file, _ = load("region,amount\nNorth,4,500\nSouth,1\n")
    assert "wrong column" in file.tables[0].doubts[0]


def test_same_named_columns_stay_apart() -> None:
    file, _ = load("amount,Amount\n1,2\n")
    assert [c.name for c in file.tables[0].columns] == ["amount", "Amount_2"]


def test_currency_columns_are_noticed() -> None:
    file, _ = load("amount,ccy\n1,EUR\n2,USD\n")
    assert file.tables[0].currency_column == "ccy"


def test_excel_types_titles_hidden_rows_sheets_and_formulas() -> None:
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Sales"
    sheet.append(["Meridian Home"])
    sheet.append([])
    sheet.append(["code", "amount (₹ lakh)", "total"])
    sheet.append(["007", 0.1 + 0.2, 5])
    sheet.append(["008", 1234567.89, "=B4*2"])
    sheet.row_dimensions[5].hidden = True
    other = book.create_sheet("Old")
    other.sheet_state = "hidden"
    other.append(["x"])
    other.append([1])
    file, rows = load(xlsx(book), "d.xlsx")
    sales, old = file.tables
    assert rows[0] == [["007", "0.3", "5"], ["008", "1234567.89", ""]]
    assert sales.columns[1].scale == 100_000 and sales.columns[1].currency == "INR"
    assert any("row 3" in n for n in sales.notices)
    assert any("1 hidden row" in d for d in sales.doubts)
    assert any("1 formula has no saved value" in d for d in sales.doubts)
    assert any("hidden" in n for n in old.notices)


# Refusals -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "content", "words"),
    [
        ("r.doc", b"x", "Save the file as .docx"),
        ("r.docm", b"x", "macros"),
        ("r.exe", b"x", "must be one of"),
        ("r.docx", b"plain text", "something else"),
        ("r.docx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1aaaa", "password"),
        ("r.pdf", b"plain text", "something else"),
        ("r.md", b"PK\x03\x04", "not text"),
        ("r.txt", b"", "empty"),
        ("r.md", b"   \n", "no text"),
        ("r.docx", b"PK\x03\x04broken", "damaged"),
    ],
)
def test_wrong_files_are_refused_with_a_reason(name: str, content: bytes, words: str) -> None:
    with pytest.raises(FileRefused, match=re.escape(words)):
        read_report(name, content)


def test_macros_inside_a_docx_are_refused() -> None:
    with pytest.raises(FileRefused, match="macros"):
        read_report("r.docx", docx(p("1 unit"), extra={"word/vbaProject.bin": b"x"}))


def test_zip_bombs_are_refused() -> None:
    bomb = docx(p("1 unit"), extra={"word/media/a.bin": b"\0" * (12 * 1024 * 1024)})
    assert len(bomb) < 100_000
    with pytest.raises(FileRefused, match="unpacks to far more"):
        read_report("r.docx", bomb)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for i in range(5_001):
            z.writestr(f"word/{i}.xml", "")
    with pytest.raises(FileRefused, match="too many parts"):
        read_report("r.docx", out.getvalue())


def test_xml_entities_are_refused() -> None:
    evil = '<!DOCTYPE d [<!ENTITY a "9999">]><w:document/>'
    content = docx(p("1 unit"))
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as old, zipfile.ZipFile(out, "w") as new:
        for item in old.namelist():
            new.writestr(item, evil if item == "word/document.xml" else old.read(item))
    with pytest.raises(FileRefused, match="document type"):
        read_report("r.docx", out.getvalue())


def instead_of_the_reader(folder: Path, monkeypatch: pytest.MonkeyPatch, *lines: str) -> None:
    """Another program in the place of Python, which is told the same as the real one."""
    program = folder / "program"
    program.write_text("\n".join(["#!/bin/sh", *lines, ""]))
    program.chmod(0o700)
    monkeypatch.setattr("numbercheck.worker.sys.executable", str(program))


def test_a_parser_that_hangs_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    instead_of_the_reader(tmp_path, monkeypatch, f"echo $$ > '{tmp_path}/id'", "exec sleep 60")
    began = time.monotonic()
    with pytest.raises(FileRefused, match="took longer than 1 seconds"):
        read_report("r.md", b"12 units", seconds=1)
    assert time.monotonic() - began < 20
    with pytest.raises(ProcessLookupError):  # it is gone, not left behind
        os.kill(int((tmp_path / "id").read_text()), 0)


def test_the_process_that_reads_files_gets_no_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-a-real-key")
    monkeypatch.setenv("SOME_OTHER_SECRET", "hush")
    instead_of_the_reader(tmp_path, monkeypatch, f"env > '{tmp_path}/env'", "exit 1")
    with pytest.raises(FileRefused, match="could not be read"):
        read_report("r.md", b"12 units")
    given = (tmp_path / "env").read_text()
    assert "PATH=" in given and "sk-ant" not in given and "hush" not in given


def test_huge_cells_and_open_quotes_are_refused() -> None:
    with pytest.raises(FileRefused, match="characters"):
        load("a,b\n" + "x" * 40_000 + ",1\n")
    with pytest.raises(FileRefused, match=r"damaged|characters"):
        load('a,b\n"x"y,1\n')
