"""Attack review of the file readers. Each test fails on the reviewed version and names a problem
that a user or an attacker could meet. All content is made up."""

from __future__ import annotations

import io
import random
import re
import time
import zipfile
from collections.abc import Callable
from typing import Any

import openpyxl
import pytest
from fpdf import FPDF

from numbercheck.document import Report
from numbercheck.engine import FigureResult, evaluate, open_check
from numbercheck.errors import FileRefused
from numbercheck.finder import find_numbers
from numbercheck.recipe import Recipe
from numbercheck.setup_file import read_setup
from numbercheck.word_reader import read_word
from numbercheck.worker import read_report

from .golden import part, recipe, where
from .helpers import INR, docx, find, p, r

FILL = "Net sales are described in this report in plain words."
RAISED = "<w:vertAlign w:val='superscript'/>"
WHITE = "<w:color w:val='FFFFFF'/>"
FOOTNOTE_STYLE = (
    "<w:style w:type='character' w:styleId='FootnoteReference'><w:name w:val='footnote reference'/>"
    f"<w:rPr>{RAISED}</w:rPr></w:style>"
)
COUNT = part("count_rows", None)


def para(inner: str) -> str:
    return f"<w:p>{inner}</w:p>"


def values(report: Report) -> list[str]:
    return [str(f.value) for f in find_numbers(report).figures]


def orders(n: int) -> bytes:
    return b"invoice,amount\n" + b"".join(b"I%d,100\n" % i for i in range(n))


def verdicts(
    name: str, content: bytes, data: tuple[str, bytes], recipes: list[Recipe]
) -> list[FigureResult]:
    check = open_check((name, content), [data], read_setup(INR.encode()))
    try:
        return evaluate(check, recipes)
    finally:
        check.close()


def book(rows: list[list[Any]], formats: dict[str, str]) -> tuple[str, bytes]:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "sales"
    for row in rows:
        sheet.append(row)
    for cell, number_format in formats.items():
        sheet[cell].number_format = number_format
    out = io.BytesIO()
    workbook.save(out)
    return "sales.xlsx", out.getvalue()


def page(size: int = 11) -> FPDF:
    d = FPDF()
    d.add_page()
    d.set_font("Helvetica", size=size)
    d.text(15, 15, FILL)
    d.set_xy(10, 30)
    return d


def read(d: FPDF) -> Report:
    return read_report("r.pdf", bytes(d.output()))


def mark(d: FPDF, x: float, base: float, text: str) -> None:
    """A small raised footnote mark right after a word."""
    d.set_font("Helvetica", size=7)
    d.text(x + 0.3, base - 1.6, text)
    d.set_font("Helvetica", size=11)


# A wrong number becomes Correct, or a number changes without a word --------------------------


def test_pdf_sideways_numbers_are_not_read_backwards() -> None:
    d = page()
    with d.rotation(90, 100, 200):
        d.text(100, 200, "Orders 21")
    results = verdicts(
        "r.pdf", bytes(d.output()), ("sales.csv", orders(12)), [recipe("n1", "value", COUNT)]
    )
    assert [x.verdict for x in results] != ["correct"]  # the page says 21, the data 12


def test_pdf_sideways_table_is_read_or_named() -> None:
    d = page()
    with d.rotation(90, 100, 200):
        for i, (name, n) in enumerate([("Region", "Orders"), ("North", "2481"), ("South", "3192")]):
            d.text(60, 200 + i * 7, name)
            d.text(100, 200 + i * 7, n)
    report = read(d)
    assert "1842" not in report.text
    assert "2481" in report.text or report.not_read


def test_word_an_xml_comment_does_not_cut_a_number() -> None:
    body = para("<w:r><w:t>We had 12<!-- -->0 orders.</w:t></w:r>")
    results = verdicts(
        "r.docx", docx(body), ("sales.csv", orders(12)), [recipe("n1", "value", COUNT)]
    )
    assert [x.verdict for x in results] != ["correct"]  # Word shows 120 orders


def test_word_an_xml_comment_does_not_hide_the_rest_of_the_text() -> None:
    body = para("<w:r><w:t>We had 12 orders<!-- -->, worth 9,99,999.</w:t></w:r>")
    report = read_report("r.docx", docx(body))
    assert "9,99,999" in report.text or report.not_read


def test_excel_amounts_in_several_currencies_are_not_added_up() -> None:
    data = book(
        [["region", "amount"], ["North", 100], ["South", 200], ["West", 300]],
        {"B2": "[$$-409]#,##0.00", "B3": "[$€-407]#,##0.00", "B4": "[$₹-4009]#,##0.00"},
    )
    results = verdicts(
        "r.md", "Sales were ₹600.".encode(), data, [recipe("n1", "value", part("sum", "amount"))]
    )
    assert results[0].verdict != "correct"


# A right number becomes Wrong ----------------------------------------------------------------


def test_excel_percent_cells_are_percentages() -> None:
    data = book(
        [["region", "discount"], ["North", 0.10], ["South", 0.15]], {"B2": "0.0%", "B3": "0.0%"}
    )
    results = verdicts(
        "r.md",
        b"The average discount was 12.5%.",
        data,
        [recipe("n1", "value", part("avg", "discount"))],
    )
    assert results[0].verdict != "wrong"


@pytest.mark.parametrize(
    "properties",
    ["<w:rStyle w:val='FootnoteReference'/>", "<w:position w:val='6'/><w:sz w:val='14'/>"],
)
def test_word_a_raised_mark_does_not_join_the_number(properties: str) -> None:
    body = para(r("We had 12") + r("1", properties) + r(" orders."))
    assert values(read_report("r.docx", docx(body, styles=FOOTNOTE_STYLE))) == ["12"]


def test_word_a_raised_letter_does_not_take_the_scale_or_the_number_away() -> None:
    body = para(
        r("Sales were ₹4.57 crore")
        + r("a", RAISED)
        + r(" from 139")
        + r("b", RAISED)
        + r(" orders.")
    )
    found = find_numbers(read_report("r.docx", docx(body))).figures
    assert [str(f.number) for f in found] == ["45700000.00", "139"]


def test_pdf_a_raised_mark_in_a_ruled_table_does_not_join_the_number() -> None:
    d = page()
    for row in (["Region", "Orders"], ["North", "12"]):
        for cell in row:
            x, y = d.get_x(), d.get_y()
            d.cell(45, 8, cell, border=1)
            if cell == "12":
                mark(d, x + 1 + d.get_string_width(cell), y + 5.4, "1")
        d.ln()
    assert values(read(d)) == ["12"]


def test_pdf_a_raised_mark_with_a_bracket_does_not_join_the_number() -> None:
    d = page()
    d.text(15, 40, "We had 12")
    end = 15 + d.get_string_width("We had 12")
    mark(d, end, 40, "1)")
    d.text(end + 4, 40, "orders in all, which is a good result")
    assert "12" in values(read(d))


def test_word_a_header_over_two_columns_gives_its_unit_to_both() -> None:
    def cell(text: str, span: int = 1) -> str:
        return f'<w:tc><w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr>{p(text)}</w:tc>'

    rows = [
        cell("Region") + cell("Net sales (₹ lakh)", 2),
        cell("") + cell("Q1") + cell("Q2"),
        cell("North") + cell("12.50") + cell("14.75"),
    ]
    body = "<w:tbl>" + "".join(f"<w:tr>{row}</w:tr>" for row in rows) + "</w:tbl>"
    data = b"region,quarter,amount\nNorth,Q1,1250000\nNorth,Q2,1475000\n"
    recipes = [
        recipe(f"n{i}", "value", part("sum", "amount", where("quarter", f"Q{i}"))) for i in (1, 2)
    ]
    results = verdicts("r.docx", docx(body), ("sales.csv", data), recipes)
    assert "wrong" not in [x.verdict for x in results]


def test_pdf_two_columns_of_text_are_not_mixed() -> None:
    left = ["Net sales came to Rs 1.2", "lakh in the quarter, a good", "result for the new team."]
    right = [
        "The shops were busy in the",
        "second month, when the fair",
        "brought visitors to town.",
    ]
    d = page()
    for i, (a, b) in enumerate(zip(left, right, strict=True)):
        d.text(15, 40 + i * 5, a)
        d.text(110, 40 + i * 5, b)
    report = read(d)
    assert str(find_numbers(report).figures[0].number) == "120000.0" or report.not_read


def test_pdf_a_word_divided_at_the_end_of_a_line_is_put_together() -> None:
    d = page()
    d.text(15, 40, "Net sales in the quarter, with the new shops, came to Rs 1.2 mil-")
    d.text(15, 45, "lion, which was a good result for the team.")
    assert str(find_numbers(read(d)).figures[0].number) == "1200000.0"


def test_pdf_text_drawn_twice_is_read_once() -> None:
    d = page()
    for shift in (0, 0.12):  # how some programs make bold letters
        d.text(15 + shift, 40, "We had 45 orders in all")
    assert values(read(d)) == ["45"]


def test_pdf_words_set_close_together_stay_apart() -> None:
    d = page(10)
    x = 15.0
    for word in ["In", "the", "year", "to", "June", "2026", "140", "orders", "came", "in"]:
        d.text(x, 40, word)  # no space characters, as TeX writes it; the gap is 2.6 points
        x += d.get_string_width(word) + 2.6 * 25.4 / 72
    report = read(d)
    assert "2026140" not in report.text
    assert "140" in values(report)


# Something is skipped, and nobody is told ----------------------------------------------------


def test_pdf_text_beside_the_cells_of_a_table_is_read_or_named() -> None:
    d = page()
    for row in (["Item", "Units", "Amount"], ["Chairs", "10", "148.50"]):
        for cell in row:
            d.cell(45, 8, cell, border=1)
        d.ln()
    d.cell(45, 8, "77 orders were late")
    d.cell(45, 8, "Total", border=1)
    d.cell(45, 8, "288.45", border=1)
    report = read(d)
    assert "77" in report.text or report.not_read


def _comment(d: FPDF) -> None:
    d.free_text_annotation("Net sales were 4.57 crore", x=20, y=60, w=80, h=10)


def _note(d: FPDF) -> None:
    d.text_annotation(x=20, y=80, text="88 orders are missing")


def _attachment(d: FPDF) -> None:
    d.embed_file(basename="sales.csv", bytes=b"a,b\n1,2\n")


def _page_of_shapes(d: FPDF) -> None:
    d.add_page()  # letters drawn as shapes, as design programs export them
    for i in range(30):
        d.line(20 + i * 2, 50, 21 + i * 2, 60)


@pytest.mark.parametrize("add", [_comment, _note, _attachment, _page_of_shapes])
def test_pdf_what_is_not_page_text_is_named(add: Callable[[FPDF], None]) -> None:
    d = page()
    add(d)
    report = read(d)
    assert report.not_read or re.search("4.57|88", report.text)


def test_pdf_a_filled_in_form_field_is_named() -> None:
    d = page()
    d.set_compression(False)
    raw = bytes(d.output()).rstrip() + b"\n"
    size = int(re.findall(rb"/Size (\d+)", raw)[-1])
    root = int(re.findall(rb"/Root (\d+) 0 R", raw)[-1])
    before = int(re.findall(rb"startxref\s+(\d+)", raw)[-1])
    found = re.search(rb"(\d+) 0 obj\s*(<<(?:(?!endobj).)*?/Type /Page\b(?!s).*?)endobj", raw, re.S)
    assert found
    number, content = int(found.group(1)), found.group(2).strip()
    parts = {
        number: content[:2] + b" /Annots [%d 0 R]" % size + content[2:],
        size: b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (sales) /V (Rs 9.99 crore) "
        b"/Rect [60 600 200 620] /P %d 0 R /F 4 >>" % number,
    }
    places = {}
    for n, inner in parts.items():
        places[n] = len(raw)
        raw += b"%d 0 obj\n%s\nendobj\n" % (n, inner)
    at = len(raw)
    raw += b"xref\n" + b"".join(b"%d 1\n%010d 00000 n \n" % x for x in sorted(places.items()))
    raw += b"trailer\n<< /Size %d /Root %d 0 R /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (
        size + 1,
        root,
        before,
        at,
    )
    report = read_report("r.pdf", raw)
    assert "9.99" in report.text or report.not_read


DRAWING = (
    '<w:r><w:drawing><wp:inline><a:graphic><a:graphicData uri="x"><lc:lockedCanvas xmlns:lc="x"><a:sp>'
    "<a:txSp><a:txBody><a:p><a:r><a:t>Sales of 45 lakh</a:t></a:r></a:p></a:txBody></a:txSp></a:sp>"
    "</lc:lockedCanvas></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>"
)
PAGE_FIELD_IN_A_RUN = (
    '<w:r><w:t>Sales of 45 lakh, page </w:t><w:fldChar w:fldCharType="begin"/><w:instrText> PAGE '
    '</w:instrText><w:fldChar w:fldCharType="separate"/></w:r><w:r><w:t>7</w:t></w:r>'
    '<w:r><w:fldChar w:fldCharType="end"/></w:r>'
)
CELL = "<w:tbl><w:tr><w:tc>{}</w:tc><w:tc><w:p/></w:tc></w:tr></w:tbl>"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(para(DRAWING), id="shapes pasted from a presentation"),
        pytest.param(
            para('<w:r><w:pict><v:shape><v:textpath string="Sales of 45 lakh"/></v:shape></w:pict></w:r>'),
            id="WordArt",
        ),
        pytest.param(para('<w:subDoc r:id="r9"/>'), id="part of a master document"),
        pytest.param(CELL.format('<w:altChunk r:id="r9"/><w:p/>'), id="inserted file in a cell"),
        pytest.param(
            "<m:oMathPara><m:oMath><m:r><m:t>45</m:t></m:r></m:oMath></m:oMathPara>",
            id="equation outside a paragraph",
        ),
        pytest.param(para(PAGE_FIELD_IN_A_RUN), id="text before a page number in one run"),
    ],
)  # fmt: skip
def test_word_what_is_not_read_is_named(body: str) -> None:
    report = read_report("r.docx", docx(body + p("The rest of the report.")))
    assert "45" in report.text or report.not_read


def test_word_a_footnote_part_with_other_capitals_is_read() -> None:
    content = docx(
        para(r("We had 12 orders.")),
        {"footnotes": f'<w:footnote w:id="2">{p("Not 77")}</w:footnote>'},
    )
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():  # part names are the same in any capitals, and Word opens it
            new.writestr(name.replace("footnotes", "Footnotes"), old.read(name))
    report = read_report("r.docx", out.getvalue())
    assert "77" in report.text or report.not_read


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(CELL.format(para(r("Answer correct for all", WHITE))), id="in a table cell"),
        pytest.param(
            para(r("Answer correct for all", WHITE + "<w:shd w:val='clear' w:color='auto' w:fill='auto'/>")),
            id="with shading that has no colour",
        ),
    ],
)  # fmt: skip
def test_word_white_text_on_white_is_named(body: str) -> None:
    report = read_report("r.docx", docx(body + p("We had 12 orders.")))
    assert any("white" in n for n in report.notices)


# Found while fixing the problems above ---------------------------------------------------------

TWO_VERSIONS = (
    '<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><w:txbxContent>{}</w:txbxContent>'
    "</w:drawing></mc:Choice><mc:Fallback><w:pict><w:txbxContent>{}</w:txbxContent></w:pict>"
    "</mc:Fallback></mc:AlternateContent></w:r>"
)
OPEN_FIELD = (
    '<w:r><w:fldChar w:fldCharType="begin"/><w:instrText>{}</w:instrText>'
    '<w:fldChar w:fldCharType="separate"/></w:r>'
)


@pytest.mark.parametrize(
    "inner",
    [
        pytest.param('<w:r><w:t>We had 12</w:t><x:t xmlns:x="urn:x">0</x:t></w:r>', id="other text"),
        pytest.param(r("We had 12") + f'<x:w xmlns:x="urn:x">{r("0")}</x:w>', id="other wrapper"),
        pytest.param(
            '<w:r><w:t>We had 12</w:t><x:t xmlns:x="http://schemas.microsoft.com/x">0</x:t></w:r>',
            id="a later addition",
        ),
        pytest.param(
            TWO_VERSIONS.format(p("We had 12 orders."), p("We had 120 orders.")), id="two versions"
        ),
    ],
)  # fmt: skip
def test_word_what_other_programs_show_differently_is_named(inner: str) -> None:
    report = read_report("r.docx", docx(para(inner)))
    assert values(report) == ["12"]  # Word leaves out elements it doesn't know
    assert report.not_read


def test_word_nothing_inside_a_text_cuts_it() -> None:
    for inside in ("<?x y?>", "<![CDATA[]]>", "<!-- 9 -->"):
        body = para(f"<w:r><w:t>We had 12{inside}0 orders.</w:t></w:r>")
        assert values(read_report("r.docx", docx(body))) == ["120"]
    with pytest.raises(FileRefused, match="inside a piece of text"):
        read_report("r.docx", docx(para("<w:r><w:t>We had 12<w:b/>0 orders.</w:t></w:r>")))


INSIDE = {
    "w:p": "w:r w:hyperlink w:ins w:sdt mc:AlternateContent m:oMath w:subDoc w:fldSimple",
    "w:r": "w:t w:t w:drawing mc:AlternateContent w:ruby w:pict",
    "w:tbl": "w:tr", "w:tr": "w:tc", "w:tc": "w:p w:tbl mc:AlternateContent w:altChunk",
    "w:sdt": "w:sdtContent", "mc:AlternateContent": "mc:Choice mc:Fallback",
    "w:drawing": "w:txbxContent a:txBody pic:pic", "w:txbxContent": "w:p", "w:hyperlink": "w:r",
    "w:ruby": "w:rt w:rubyBase", "w:rubyBase": "w:r", "a:txBody": "a:t", "m:oMath": "m:t",
}  # fmt: skip
ANYWHERE = [*INSIDE, "w:t", "w:del", "w:moveFrom", "w:customXml", "w:bdo", "w:object", "w:unknown"]


def test_word_text_in_any_place_is_read_or_something_is_named() -> None:
    """Elements put into each other at random, mostly as the format has them."""
    chance = random.Random(7)  # noqa: S311 - not a secret

    def element(name: str, depth: int, put: list[str]) -> str:
        if name.endswith(":t"):
            put.append(f"{len(put) + 100}")
            return f"<{name}>{put[-1]} </{name}>"
        usual = INSIDE.get(name, "").split() if chance.random() < 0.8 else []
        inner = [
            chance.choice(usual or ANYWHERE) for _ in range(chance.randint(1, 3) if depth else 0)
        ]
        return f"<{name}>{''.join(element(x, depth - 1, put) for x in inner)}</{name}>"

    for _ in range(1_500):
        put: list[str] = []
        body = "".join(element(chance.choice(["w:p", "w:tbl", "w:sdt"]), 6, put) for _ in range(2))
        report = read_word("r.docx", docx(body))
        lost = [n for n in put if n not in report.text]
        assert not lost or report.not_read or report.notices, body


def test_word_text_set_from_right_to_left_is_not_read_backwards() -> None:
    body = para(r("We had ") + f'<w:bdo w:val="rtl">{r("21")}</w:bdo>' + r(" orders."))
    report = read_report("r.docx", docx(body))
    assert values(report) == [] and report.not_read  # Word shows 12


@pytest.mark.parametrize("font", ["F02D", "F030"])  # a minus and a zero
def test_word_a_number_beside_a_symbol_is_not_checked_without_it(font: str) -> None:
    symbol = f'<w:r><w:sym w:font="Symbol" w:char="{font}"/></w:r>'
    for body in (r("It was ") + symbol + r("12."), r("It was 12") + symbol + r(" orders.")):
        found = find_numbers(read_report("r.docx", docx(para(body)))).figures
        assert [(f.value, "beside" in f.problem) for f in found] == [(None, True)]


def test_a_character_that_is_not_identified_beside_a_number_stops_the_check() -> None:
    assert [f.value for f in find("We had 12\ufffd orders and \uf02d5 lakh.").figures] == [
        None,
        None,
    ]
    assert [str(f.value) for f in find("\uf0b7 12 orders, 5 lakh \ufffd").figures] == ["12", "5"]


def test_word_ordinary_raised_and_lowered_text_is_read_as_before() -> None:
    low = "<w:vertAlign w:val='subscript'/>"
    body = para(
        r("On the 1") + r("st", RAISED) + r(" of June we had 45") + r("%", RAISED)
        + r(" of 120 m") + r("2", RAISED) + r(" and 7 t of CO") + r("2", low) + r(".")
    )  # fmt: skip
    raised = "<w:position w:val='6'/>"  # a line that is raised as a whole has no marks in it
    heading = para(r("Sales of 12 lakh", raised) + r(" in 9 shops", raised))
    report = read_report("r.docx", docx(body + heading))
    assert "On the 1st of June we had 45% of 120 m² and 7 t of CO₂." in report.text
    assert values(report) == ["45", "120", "7", "12", "9"]


def test_word_a_field_without_an_end_does_not_hide_the_text_after_it() -> None:
    body = para(OPEN_FIELD.format("PAGE") + r("7") + r(" we had ") + r("45")) + p("77")
    report = read_report("r.docx", docx(body))
    assert "77" in report.text and report.not_read
    report = read_report(
        "r.docx", docx(p("12") + para(OPEN_FIELD.format("TOC") + r("7")) + p("77"))
    )
    assert any("table of contents" in n for n in report.notices)


BLACK = "<w:shd w:val='clear' w:color='auto' w:fill='000000'/>"


@pytest.mark.parametrize(
    ("body", "styles", "named"),
    [
        (CELL.format(f"<w:tcPr>{BLACK}</w:tcPr>" + para(r("Region", WHITE))), "", False),
        (
            CELL.format(para(r("Region", WHITE))).replace(
                "<w:tbl>", "<w:tbl><w:tblPr><w:tblStyle w:val='T'/></w:tblPr>"
            ),
            "<w:style w:type='table' w:styleId='T'><w:tblStylePr w:type='firstRow'><w:tcPr>"
            f"{BLACK}</w:tcPr></w:tblStylePr></w:style>",
            False,
        ),
        (
            para("<w:pPr><w:pStyle w:val='S'/></w:pPr>" + r("Region")),
            f"<w:style w:styleId='S'><w:pPr>{BLACK}</w:pPr><w:rPr>{WHITE}</w:rPr></w:style>",
            False,
        ),
        (
            para("<w:pPr><w:pStyle w:val='S'/></w:pPr>" + r("Region")),
            f"<w:style w:styleId='S'><w:rPr>{WHITE}</w:rPr></w:style>",
            True,
        ),
        (CELL.format(f"<w:tcPr>{BLACK}</w:tcPr>" + para(r("Region", "<w:sz w:val='2'/>"))), "", True),
    ],
    ids=["dark cell", "dark table style", "dark band", "white by its style", "tiny in a dark cell"],
)  # fmt: skip
def test_word_only_text_that_can_not_be_seen_is_named(body: str, styles: str, named: bool) -> None:
    report = read_report("r.docx", docx(body, styles=styles))
    assert any("white or tiny" in n for n in report.notices) is named


def test_word_table_cells_know_how_many_columns_they_cover() -> None:
    def cell(text: str, span: int = 1) -> str:
        return f'<w:tc><w:tcPr><w:gridSpan w:val="{span}"/></w:tcPr>{p(text)}</w:tc>'

    def table(*rows: str) -> str:
        return "<w:tbl>" + "".join(f"<w:tr>{row}</w:tr>" for row in rows) + "</w:tbl>"

    further_in = '<w:trPr><w:gridBefore w:val="1"/></w:trPr>'
    body = (
        table(
            cell("Region") + cell("Net sales (₹ lakh)", 2),
            cell(""),  # a row with nothing in it is left out of the report
            further_in + cell("Q1") + cell("Q2"),
            cell("North") + cell("12.50") + cell("14.75"),
        )
        + p("Between")
        + table(cell("Region") + cell("Q1"), cell("North") + cell("3"))
    )
    report = read_report("r.docx", docx(body))
    first, _, second = report.blocks
    assert first.wide == [[1, 2, 1], [1, 1, 1], [1, 1, 1]]
    assert [[report.part(c) for c in row] for row in first.rows] == [
        ["Region", "Net sales (₹ lakh)", ""], ["", "Q1", "Q2"], ["North", "12.50", "14.75"],
    ]  # fmt: skip
    assert second.wide == []


def test_word_a_part_that_is_missing_or_there_twice_is_not_passed_over() -> None:
    content = docx(p("We had 12 orders."), {"footnotes": f"<w:footnote>{p('Not 77')}</w:footnote>"})

    def changed(names: Callable[[str], list[str]]) -> bytes:
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(content)) as old, zipfile.ZipFile(out, "w") as new:
            for name in old.namelist():
                for other in names(name):
                    new.writestr(other, old.read(name))
        return out.getvalue()

    without = changed(lambda n: [] if "footnotes" in n else [n])
    assert any("footnotes" in x for x in read_report("r.docx", without).not_read)
    twice = changed(
        lambda n: [n, n.replace("document", "Document")] if "document.xml" in n else [n]
    )
    with pytest.raises(FileRefused, match="same name"):
        read_report("r.docx", twice)


@pytest.mark.parametrize("angle", [90, -90, 180])
def test_pdf_turned_text_is_read_in_its_own_direction(angle: int) -> None:
    d = page()
    with d.rotation(angle, 100, 150):
        d.text(100, 150, "We had 21 orders")
        d.set_xy(60, 160)
        for row in (["Region", "Q1 (Rs lakh)", "Q2 (Rs lakh)"], ["North", "12.50", "14.75"]):
            for cell in row:
                d.cell(35, 8, cell, border=1)
            d.ln()
            d.set_x(60)
    found = find_numbers(read(d)).figures
    assert [str(f.number) for f in found] == ["21", "1250000.00", "1475000.00"]
    assert (found[2].row_label, found[2].column_header) == ("North", "Q2 (Rs lakh)")


def test_pdf_slanted_text_is_named() -> None:
    d = page()
    with d.rotation(45, 100, 150):
        d.text(100, 150, "Draft 21")
    report = read(d)
    assert "slanted text on page 1" in report.not_read and "21" not in report.text


def test_pdf_a_header_that_stands_sideways_belongs_to_its_column() -> None:
    d = page()
    for i, header in enumerate(["", "Orders", "Returns"]):
        d.rect(10 + i * 30, 60, 30, 25)
        with d.rotation(90, 25 + i * 30, 82):
            d.text(25 + i * 30, 82, header)
    d.set_xy(10, 85)
    for cell in ("North", "45", "3"):
        d.cell(30, 8, cell, border=1)
    found = find_numbers(read(d)).figures
    assert [(str(f.value), f.column_header) for f in found] == [("45", "Orders"), ("3", "Returns")]


def test_pdf_a_corner_without_lines_gives_its_unit_and_a_note_beside_the_total_does_not() -> None:
    d = page()
    for row in (
        ["(Rs lakh)", "Q1", "Q2"],
        ["North", "12.50", "14.75"],
        ["5 notes", "Total", "27.25"],
    ):
        for cell in row:
            d.cell(45, 8, cell, border=0 if cell in ("(Rs lakh)", "5 notes") else 1)
        d.ln()
    found = find_numbers(read(d)).figures
    assert [str(f.number) for f in found] == ["1250000.00", "1475000.00", "2725000.00", "5"]


def test_pdf_a_line_through_a_word_does_not_cut_the_number() -> None:
    d = page()
    for row in (
        ["Region", "Q1", "Q2"],
        ["Sales of 1200 in the North", "", ""],
        ["South", "12", "45"],
    ):
        for cell in row:
            d.cell(20, 8, cell, border=1)  # the text runs over into the empty cell beside it
        d.ln()
    for i in range(5):  # a chart: its lines look like a table, and its labels stand on them
        d.line(20 + i * 20, 80, 20 + i * 20, 120)
        d.line(20, 80 + i * 10, 100, 80 + i * 10)
    d.text(37, 88, "4139")
    assert values(read(d)) == ["1200", "12", "45", "4139"]


def test_pdf_ordinary_raised_text_is_read_as_before() -> None:
    d = page()
    x = 15.0
    for text, raised in (("On the 1", "st"), ("of June 12", "a"), ("orders came to Rs 4.57 crore", "b"),
                         ("for 120 m", "2")):  # fmt: skip
        d.text(x, 40, text)
        mark(d, x + d.get_string_width(text), 40, raised)
        x += d.get_string_width(text) + 3
    assert [str(f.number) for f in find_numbers(read(d)).figures] == ["12", "45700000.00", "120"]


@pytest.mark.parametrize(
    ("first", "then", "together"),
    [
        ("Costs were Rs 12 in the per-", "cent table", "in the percent table"),
        ("It grew to two-", "thirds of the whole", "two-thirds of"),
        ("There were seven-", "teen orders", "seventeen orders"),
        ("There were twenty-", "five orders", "twenty-five orders"),
        ("Sales on a year-", "on-year basis", "a year-on-year basis"),
        ("It came to Rs 1.2-", "crore in all", "Rs 1.2-crore in"),
        ("We had 10-", "15 orders a day", "10-15 orders"),
        ("It was sold -", "at last", "sold - at"),
        ("Sales in the North-", "East were good", "North-East were"),
    ],
)
def test_pdf_a_hyphen_at_the_end_of_a_line(first: str, then: str, together: str) -> None:
    d = page()
    d.text(15, 40, first)
    d.text(15, 45, then)
    assert together in read(d).text


NORTH = (
    "Net sales in the North came to Rs 45.2 lakh in the second quarter, which was 12.5% more than a "
    "year earlier. The shops received 1,284 orders, and 37 of them were sent back by customers."
)
COSTS = (
    "The costs of the warehouse fell to Rs 7.35 lakh, because two of the leases ended in May. We "
    "expect 14 new contracts, worth about Rs 3 crore in all, before the end of the financial year."
)


@pytest.mark.parametrize("lower", [0, 2.5])  # lines side by side, or half a line apart
@pytest.mark.parametrize(("columns", "gap"), [(2, 4), (2, 12), (3, 6)])
def test_pdf_columns_are_read_one_after_the_other(columns: int, gap: int, lower: float) -> None:
    d = page(9)
    d.multi_cell(0, 5, f"{COSTS} {NORTH}", new_x="LMARGIN", new_y="NEXT")
    texts = [NORTH, COSTS, f"{COSTS} {NORTH}"][:columns]
    width = (190 - gap * (columns - 1)) / columns
    for i, text in enumerate(texts):
        d.set_xy(10 + i * (width + gap), 60 + lower * (i % 2))
        d.multi_cell(width, 5, text, align="J" if i else "L")
    d.set_xy(10, 150)
    d.multi_cell(0, 5, f"{NORTH} {COSTS}")
    report = read(d)
    assert [report.part(b) for b in report.blocks[1:]] == [
        f"{COSTS} {NORTH}", *texts, f"{NORTH} {COSTS}",
    ]  # fmt: skip
    assert len(report.notices) == 1


@pytest.mark.parametrize(
    "rows",
    [
        [["Region", "Q1", "Q2"], ["North", "12", "45"], ["South", "3", "4"], ["West", "5", "6"]],
        [["net sales of the quarter", "sum of all paid orders"],
         ["orders of the quarter", "count of all the orders"],
         ["returns of the quarter", "sum of the returned items"],
         ["average order value here", "net sales by number of orders"]],
        [["Risk that we see", "What we do about it"],
         ["Prices of wood go up.", "Buy earlier in the year."],
         ["The new shop opens late.", "Rent the old one longer."],
         ["Staff leave in summer.", "Pay a bonus in spring."]],
    ],
    ids=["numbers", "phrases", "sentences"],
)  # fmt: skip
def test_pdf_a_table_without_lines_is_not_taken_for_columns(rows: list[list[str]]) -> None:
    d = page()
    for row in rows:
        for cell in row:
            d.cell(65, 6, cell)
        d.ln()
    report = read(d)
    (table,) = [b for b in report.blocks if b.kind == "table"]
    assert [[report.part(c) for c in row] for row in table.rows] == rows
    assert len(report.notices) == 1


def test_pdf_short_lines_beside_text_are_pointed_out() -> None:
    d = page()
    d.multi_cell(100, 5, f"{NORTH} {COSTS}")
    for i, text in enumerate(["45", "orders", "7", "returns"]):
        d.text(140, 34 + i * 10, text)
    assert any("On page 1, text may stand in columns" in n for n in read(d).notices)


def test_pdf_a_sentence_that_goes_on_over_the_page_keeps_its_scale() -> None:
    d = page()
    d.text(15, 250, "Many shops were busy in the quarter. Net sales came to Rs 1.2")
    d.text(15, 288, "Meridian Home report")
    d.add_page()
    d.text(15, 10, "Second quarter")
    d.text(15, 30, "lakh, which was a good result.")
    assert [str(f.number) for f in find_numbers(read(d)).figures] == ["120000.0"]


def test_pdf_wide_gaps_in_a_narrow_column_do_not_cut_the_sentence() -> None:
    d = page()
    for y, words in ((40, "All the net sales of June came to"), (45, "Rs 1.2|lakh,"), (50, "which is more than we had hoped,")):  # fmt: skip
        width = d.get_string_width("which is more than we had hoped,")
        first, *more = words.split("|") if "|" in words else (words,)
        d.set_xy(15, y)
        d.cell(width + 2, 5, first)
        if more:
            d.text(16 + width - d.get_string_width(more[0]), y + 3.76, more[0])
        elif y == 40:  # as wide as the last line
            d.text(16 + width - d.get_string_width("."), y + 3.76, ".")
    assert [str(f.number) for f in find_numbers(read(d)).figures] == ["120000.0"]


def test_pdf_digits_printed_over_each_other_are_not_checked() -> None:
    d = page()
    for text in ("We had 45 orders", "We had 48 orders"):  # a figure that somebody covered
        d.text(15, 40, text)
    report = read(d)
    assert "digits printed on top of each other on page 1" in report.not_read
    assert [f.value for f in find_numbers(report).figures] == [None]


def test_pdf_links_and_blank_pages_are_not_named() -> None:
    for drawn, named in ((0, []), (2, ["pages 3 to 4, without any text"])):
        d = page()
        d.link(15, 10, 50, 10, "https://example.com")
        d.add_page()
        for _ in range(drawn):
            _page_of_shapes(d)
        assert read(d).not_read == named


# The app hangs -------------------------------------------------------------------------------


def test_a_long_line_of_dashes_does_not_stop_the_app() -> None:
    began = time.monotonic()
    find("Total " + "-" * 1_500 + " 12 units")
    assert time.monotonic() - began < 1  # the time grows with the cube of the length
