"""PDF files with real text. A scan is refused with a plain message; there is no OCR."""

from __future__ import annotations

import io
import re
from collections import Counter
from statistics import median
from typing import Any

import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfplumber.utils.exceptions import PdfminerException

from . import limits
from .document import Report, ReportBuilder
from .errors import FileRefused

_SUPER = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_CID = re.compile(r"\(cid:\d+\)")


def _lines(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Words joined into lines, with raised small digits written as superscripts."""
    lines: list[list[dict[str, Any]]] = []
    for word in sorted(words, key=lambda w: (round(w["bottom"], 1), w["x0"])):
        for line in reversed(lines[-4:]):
            big = max(line, key=lambda w: w["size"])
            overlap = min(big["bottom"], word["bottom"]) - max(big["top"], word["top"])
            if overlap > 0.5 * min(big["bottom"] - big["top"], word["bottom"] - word["top"]):
                line.append(word)
                break
        else:
            lines.append([word])
    out = []
    for line in lines:
        line.sort(key=lambda w: w["x0"])
        size = median(w["size"] for w in line for _ in w["text"])
        text = ""
        previous: dict[str, Any] | None = None
        for word in line:
            piece = word["text"]
            middle = (min(w["top"] for w in line) + max(w["bottom"] for w in line)) / 2
            raised = word["size"] < 0.8 * size and (word["top"] + word["bottom"]) / 2 < middle
            if raised and piece.strip("0123456789,") == "":
                piece = piece.translate(_SUPER)
            if previous is not None:
                gap = word["x0"] - previous["x1"]
                text += "" if gap < 0.12 * size else "   " if gap > 2.5 * size else " "
            text += piece
            previous = word
        out.append(
            {
                "text": text,
                "size": size,
                "top": min(w["top"] for w in line),
                "bottom": max(w["bottom"] for w in line),
                "x0": line[0]["x0"],
                "x1": line[-1]["x1"],
            }
        )
    return sorted(out, key=lambda x: x["top"])


def read_pdf(name: str, content: bytes) -> Report:
    try:
        pdf = pdfplumber.open(io.BytesIO(content))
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
    out = ReportBuilder()
    skipped: Counter[str] = Counter()
    unknown = 0
    letters = 0
    with pdf:
        if len(pdf.pages) > limits.PAGES:
            raise FileRefused(f"This PDF has {len(pdf.pages)} pages. The limit is {limits.PAGES}.")
        sizes: Counter[float] = Counter()
        pages = []
        for page in pdf.pages:
            tables = page.find_tables()
            boxes = [t.bbox for t in tables]

            def outside(obj: dict[str, Any], boxes: list[Any] = boxes) -> bool:
                x, y = (obj["x0"] + obj["x1"]) / 2, (obj["top"] + obj["bottom"]) / 2
                return not any(a <= x <= c and b <= y <= d for a, b, c, d in boxes)

            words = [
                w
                for w in page.extract_words(extra_attrs=["size"], keep_blank_chars=False)
                if outside(w)
            ]
            lines = _lines(words)
            for line in lines:
                sizes[round(line["size"], 1)] += len(line["text"])
            grids = [(t.bbox[1], [[c or "" for c in row] for row in t.extract()]) for t in tables]
            pages.append((page.page_number, page.height, lines, grids))
            letters += len(page.chars)
            skipped["image"] += len(page.images)
            page.close()
        body = sizes.most_common(1)[0][0] if sizes else 10.0
        for number, height, lines, grids in pages:
            where = f"page {number}"
            items: list[tuple[float, str, Any]] = [(top, "table", grid) for top, grid in grids]
            paragraph: list[dict[str, Any]] = []

            def flush(items: list[Any] = items, paragraph: list[Any] = paragraph) -> None:
                if paragraph:
                    items.append((paragraph[0]["top"], "text", list(paragraph)))
                    paragraph.clear()

            grid: list[dict[str, Any]] = []

            def flush_grid(items: list[Any] = items, grid: list[Any] = grid) -> None:
                """Lines with the same number of wide gaps are the rows of a table without rules."""
                if len(grid) > 1:
                    cells = [re.split(r" {3,}", x["text"].strip()) for x in grid]
                    items.append((grid[0]["top"], "table", cells))
                elif grid:
                    items.append((grid[0]["top"], "text", list(grid)))
                grid.clear()

            for line in lines:
                parts = len(re.split(r" {3,}", line["text"].strip()))
                if grid and parts != len(re.split(r" {3,}", grid[-1]["text"].strip())):
                    flush_grid()
                if parts > 1:
                    flush()
                    grid.append(line)
                    continue
                edge = line["top"] < 0.08 * height or line["bottom"] > 0.92 * height
                if edge and re.fullmatch(r"[-–\s]*\d{1,4}(?:\s*/\s*\d{1,4})?[-–\s]*", line["text"]):
                    flush()
                    items.append((line["top"], "number", line))
                    continue
                if paragraph:
                    last = paragraph[-1]
                    gap = line["top"] - last["bottom"]
                    differs = abs(line["size"] - last["size"]) > 0.6
                    if gap > 0.7 * last["size"] or differs:
                        flush()
                paragraph.append(line)
            flush()
            flush_grid()
            for _, kind, item in sorted(items, key=lambda x: x[0]):
                if kind == "table":
                    out.table(item, where)
                elif kind == "number":
                    out.block("paragraph", item["text"], 0, f"{where} page number")
                else:
                    text = " ".join(x["text"].strip() for x in item)
                    text, removed = _CID.subn("�", text)
                    unknown += removed
                    big = item[0]["size"] > body + 0.8 and len(text) < 200
                    level = 1 if item[0]["size"] > body * 1.5 else 2
                    out.block("heading" if big else "paragraph", text, level if big else 0, where)
    if letters < 20:
        raise FileRefused(
            "This PDF is a scan or a picture: it has no text to read. NumberCheck cannot read "
            "scans. Use the original file, or a PDF exported from it."
        )
    not_read = []
    if skipped["image"]:
        n = skipped["image"]
        not_read.append(f"{n} image{'s' if n > 1 else ''}")
    if unknown:
        not_read.append(
            f"{unknown} character{'s' if unknown > 1 else ''} the PDF does not identify"
        )
    notices = [
        "PDF text is put back together from its position on the page. Charts drawn as shapes "
        "cannot be told apart from decoration, so they are not listed."
    ]
    return Report(
        name=name, kind="pdf", text=out.text, blocks=out.blocks, notices=notices, not_read=not_read
    )
