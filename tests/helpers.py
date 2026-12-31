"""Small builders for the files the tests need. All content is made up."""

from __future__ import annotations

import functools
import io
import zipfile

from numbercheck.document import Report, ReportBuilder
from numbercheck.engine import Check, FigureResult, SecondRead, evaluate, open_check
from numbercheck.finder import Figure, Findings, find_numbers, pieces
from numbercheck.numerals import NumberStyle
from numbercheck.recipe import Recipe
from numbercheck.setup_file import read_setup

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
OTHER = (
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture" '
    'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
    'xmlns:v="urn:schemas-microsoft-com:vml" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
)
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def report(text: str, kind: str = "md") -> Report:
    builder = ReportBuilder()
    builder.block("paragraph", text)
    return Report.model_validate(
        {"name": f"r.{kind}", "kind": kind, "text": builder.text, "blocks": builder.blocks}
    )


def find(text: str, style: NumberStyle = "western", kind: str = "md") -> Findings:
    source = report(text, kind)
    found = find_numbers(source, style)
    assert "".join(pieces(source, found)) == source.text
    return found


def only(text: str, style: NumberStyle = "western") -> Figure:
    found = find(text, style)
    assert len(found.figures) == 1, [f.text for f in found.figures]
    return found.figures[0]


def docx(
    body: str,
    parts: dict[str, str] | None = None,
    styles: str = "",
    extra: dict[str, bytes] | None = None,
) -> bytes:
    """A Word file from raw XML. `parts` maps a relationship kind, such as "footnotes" or
    "header", to that part's inner XML."""
    roots = {"footnotes": "footnotes", "endnotes": "endnotes", "header": "hdr", "footer": "ftr",
             "comments": "comments", "styles": "styles"}  # fmt: skip
    parts = dict(parts or {})
    if styles:
        parts["styles"] = styles
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="xml" ContentType="application/xml"/></Types>',
        )
        z.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="r1" Type="{REL}/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        z.writestr(
            "word/document.xml", f"<w:document {W} {OTHER}><w:body>{body}</w:body></w:document>"
        )
        links = ""
        for i, (kind, inner) in enumerate(parts.items()):
            z.writestr(
                f"word/{kind}.xml", f"<w:{roots[kind]} {W} {OTHER}>{inner}</w:{roots[kind]}>"
            )
            links += f'<Relationship Id="p{i}" Type="{REL}/{kind}" Target="{kind}.xml"/>'
        z.writestr(
            "word/_rels/document.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{links}</Relationships>",
        )
        for name, content in (extra or {}).items():
            z.writestr(name, content)
    return out.getvalue()


def p(text: str) -> str:
    return f'<w:p><w:r><w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def r(text: str, properties: str = "") -> str:
    props = f"<w:rPr>{properties}</w:rPr>" if properties else ""
    return f'<w:r>{props}<w:t xml:space="preserve">{text}</w:t></w:r>'


INR = "fiscal_year_starts: April\namounts: {currency: INR, scale: units}\nnumber_style: indian\n"


@functools.lru_cache(maxsize=16)
def _opened(text: str, tables: tuple[tuple[str, str], ...], setup: str) -> Check:
    """Files are read in a separate process, so tests that share files share the reading."""
    return open_check(
        ("report.md", text.encode()),
        [(f"{name}.csv", content.encode()) for name, content in tables],
        read_setup(setup.encode()),
    )


def opened(text: str, data: str | dict[str, str], setup: str = INR) -> Check:
    """A report with its data. `data` is the CSV of a table called "sales", or several tables by
    name."""
    tables = {"sales": data} if isinstance(data, str) else data
    return _opened(text, tuple(tables.items()), setup)


def check(
    text: str,
    data: str | dict[str, str],
    recipes: list[Recipe],
    setup: str = INR,
    second: dict[str, tuple[SecondRead, str]] | None = None,
) -> dict[str, FigureResult]:
    """Run the whole engine over a small report."""
    return {r.id: r for r in evaluate(opened(text, data, setup), recipes, second)}
