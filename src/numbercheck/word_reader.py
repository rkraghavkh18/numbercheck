"""Word files, read from their XML.

The usual library leaves out text in tracked insertions and content controls and includes
hidden text, so the parts are read here directly. Everything that holds text is either read or
counted under "not read".
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .document import Report, ReportBuilder
from .recipe import one_line
from .xml_parts import Package, attr, child, local, switched_on

_SUPER = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_SUB = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
_PAGE_FIELDS = re.compile(r"^\s*(?:PAGE|NUMPAGES|SECTIONPAGES|PAGEREF|SECTION)\b", re.IGNORECASE)
_TOC_FIELD = re.compile(r"^\s*(?:TOC|INDEX)\b", re.IGNORECASE)

NAMES = {
    "image": ("image", "images"),
    "chart": ("chart", "charts"),
    "diagram": ("diagram", "diagrams"),
    "comment": ("comment", "comments"),
    "hidden": ("piece of hidden text", "pieces of hidden text"),
    "equation": ("equation", "equations"),
    "embedded": ("embedded file", "embedded files"),
    "symbol": ("symbol from a special font", "symbols from a special font"),
    "contents": ("table of contents", "tables of contents"),
}


def count_names(counts: Counter[str]) -> list[str]:
    return [f"{counts[k]} {NAMES[k][counts[k] > 1]}" for k in NAMES if counts[k]]


class _Word:
    def __init__(self, package: Package) -> None:
        self.package = package
        self.main = package.main_part()
        self.out = ReportBuilder()
        self.skipped: Counter[str] = Counter()
        self.tracked = False
        self.boxes: list[Any] = []  # text boxes found inside a paragraph, read after it
        self.fields: list[dict[str, Any]] = []
        self.hidden_styles: set[str] = set()
        self.heading_styles: dict[str, int] = {}
        self.contents_styles: set[str] = set()
        self.in_contents = False
        self.on_paper = False  # directly on the page, not on the colour of a cell or a shape
        self.unseen: list[str] = []
        self.styles()

    def styles(self) -> None:
        targets = [t for _, k, t in self.package.relations(self.main) if k == "styles"]
        if not targets or targets[0] not in self.package.names:
            return
        based: dict[str, str] = {}
        own_hidden: dict[str, bool] = {}
        for style in self.package.xml(targets[0]):
            if local(style) != "style":
                continue
            sid = attr(style, "styleId") or ""
            name = child(style, "name")
            title = (attr(name, "val") or "").lower() if name is not None else ""
            if m := re.fullmatch(r"heading (\d)", title):
                self.heading_styles[sid] = int(m.group(1))
            elif title == "title":
                self.heading_styles[sid] = 1
            elif re.fullmatch(r"(?:toc \d|table of figures|index \d)", title):
                self.contents_styles.add(sid)
            if (parent := child(style, "basedOn")) is not None:
                based[sid] = attr(parent, "val") or ""
            run = child(style, "rPr")
            vanish = child(run, "vanish") if run is not None else None
            if vanish is not None:
                own_hidden[sid] = switched_on(vanish)
        for sid in set(based) | set(own_hidden):
            seen: set[str] = set()
            at = sid
            while at and at not in seen:
                seen.add(at)
                if at in own_hidden:
                    if own_hidden[at]:
                        self.hidden_styles.add(sid)
                    break
                at = based.get(at, "")

    # runs and text

    def is_hidden(self, run: Any, paragraph_hidden: bool) -> bool:
        properties = child(run, "rPr")
        if properties is None:
            return paragraph_hidden
        vanish = child(properties, "vanish")
        if vanish is not None:
            return switched_on(vanish)
        style = child(properties, "rStyle")
        if style is not None and attr(style, "val") in self.hidden_styles:
            return True
        return paragraph_hidden

    def hard_to_see(self, properties: Any) -> bool:
        """White on the white page, or too small to read. Instructions meant for a program and
        not for the reader are often written like this."""
        found = {local(p): (attr(p, "val") or "") for p in properties}
        colour = found.get("color", "")
        white = re.fullmatch(r"(?:[Ff][0-9A-Fa-f]){3}", colour) is not None
        size = found.get("sz", "")
        tiny = size.isdigit() and int(size) <= 4  # in half points
        return (white and "shd" not in found and "highlight" not in found) or tiny

    def run_text(self, run: Any, hidden: bool) -> str:
        parts: list[str] = []
        properties = child(run, "rPr")
        raised = child(properties, "vertAlign") if properties is not None else None
        position = attr(raised, "val") if raised is not None else ""
        for node in run:
            kind = local(node)
            if kind == "t":
                text = node.text or ""
                if position == "superscript":
                    text = text.translate(_SUPER)
                elif position == "subscript":
                    text = text.translate(_SUB)
                parts.append(text)
            elif kind in ("tab", "ptab"):
                parts.append("\t")
            elif kind in ("br", "cr"):
                parts.append(" ")
            elif kind == "noBreakHyphen":
                parts.append("-")
            elif kind == "sym":
                self.skipped["symbol"] += 1
            elif kind == "fldChar":
                self.field(attr(node, "fldCharType") or "")
            elif kind == "instrText" and self.fields:
                self.fields[-1]["code"] += node.text or ""
            elif kind in ("drawing", "pict", "object", "AlternateContent"):
                self.graphic(node, hidden)
        text = "".join(parts)
        if any(f["shown"] and _PAGE_FIELDS.match(f["code"]) for f in self.fields):
            return ""
        if any(f["shown"] and _TOC_FIELD.match(f["code"]) for f in self.fields):
            if not self.in_contents:
                self.skipped["contents"] += 1
            self.in_contents = True
            return ""
        if hidden and text.strip():
            self.skipped["hidden"] += 1
            return ""
        if self.on_paper and text.strip() and properties is not None:
            if self.hard_to_see(properties):
                self.unseen.append(text.strip())
        return text

    def field(self, kind: str) -> None:
        if kind == "begin":
            self.fields.append({"code": "", "shown": False})
        elif kind == "separate" and self.fields:
            self.fields[-1]["shown"] = True
        elif kind == "end" and self.fields:
            self.fields.pop()

    def graphic(self, node: Any, hidden: bool) -> None:
        """Count pictures and charts; keep text boxes for later."""
        kind = local(node)
        if kind == "AlternateContent":
            choice = child(node, "Choice")
            chosen = choice if choice is not None and len(choice) else child(node, "Fallback")
            for part in chosen if chosen is not None else ():
                self.graphic(part, hidden)
            return
        if kind == "txbxContent":
            if hidden:
                self.skipped["hidden"] += 1
            else:
                self.boxes.append(node)
            return
        if kind in ("pic", "imagedata"):
            self.skipped["image"] += 1
            return
        if kind == "chart":
            self.skipped["chart"] += 1
            return
        if kind == "relIds":
            self.skipped["diagram"] += 1
            return
        if kind == "OLEObject":
            self.skipped["embedded"] += 1
            return
        for part in node:
            self.graphic(part, hidden)

    def inline(self, node: Any, paragraph_hidden: bool) -> str:
        parts: list[str] = []
        for item in node:
            kind = local(item)
            if kind == "r":
                parts.append(self.run_text(item, self.is_hidden(item, paragraph_hidden)))
            elif kind in ("del", "moveFrom"):
                self.tracked = True
            elif kind in ("ins", "moveTo"):
                self.tracked = True
                parts.append(self.inline(item, paragraph_hidden))
            elif kind == "sdt":
                content = child(item, "sdtContent")
                if content is not None:
                    parts.append(self.inline(content, paragraph_hidden))
            elif kind == "fldSimple":
                code = attr(item, "instr") or ""
                if not _PAGE_FIELDS.match(code):
                    parts.append(self.inline(item, paragraph_hidden))
            elif kind in ("oMath", "oMathPara"):
                self.skipped["equation"] += 1
            elif kind == "AlternateContent":
                choice = child(item, "Choice")
                chosen = choice if choice is not None and len(choice) else child(item, "Fallback")
                if chosen is not None:
                    parts.append(self.inline(chosen, paragraph_hidden))
            elif kind not in ("pPr", "rPr", "sdtPr", "tcPr"):
                # hyperlinks, smart tags, custom XML and anything else that wraps runs
                parts.append(self.inline(item, paragraph_hidden))
        return "".join(parts)

    def paragraph(self, node: Any) -> tuple[str, int, bool]:
        """The text, the heading level (0 for none) and whether it is a list item."""
        properties = child(node, "pPr")
        level, item, hidden, contents = 0, False, False, False
        if properties is not None:
            style = child(properties, "pStyle")
            sid = (attr(style, "val") or "") if style is not None else ""
            level = self.heading_styles.get(sid, 0)
            hidden = sid in self.hidden_styles
            contents = sid in self.contents_styles
            if child(properties, "shd") is not None:
                self.on_paper = False
            outline = child(properties, "outlineLvl")
            if outline is not None and (value := attr(outline, "val") or "").isdigit():
                level = int(value) + 1 if int(value) < 9 else 0
            item = child(properties, "numPr") is not None and not level
        if contents:
            if not self.in_contents:
                self.skipped["contents"] += 1
            self.in_contents = True
            self.inline(node, hidden)  # keeps the field state right
            return "", 0, False
        text = self.inline(node, hidden)
        if text.strip():
            self.in_contents = False
        return text, level, item

    # blocks

    def body(self, node: Any, where: str = "") -> None:
        for item in node:
            kind = local(item)
            if kind == "p":
                self.on_paper = not where.endswith("text box")
                text, level, listed = self.paragraph(item)
                self.on_paper = False
                name = "heading" if level else "item" if listed else "paragraph"
                self.out.block(name, text, level, where)  # type: ignore[arg-type]
                self.read_boxes(where)
            elif kind == "tbl":
                self.table(item, where)
            elif kind == "sdt":
                content = child(item, "sdtContent")
                if content is not None:
                    self.body(content, where)
            elif kind in ("ins", "moveTo", "customXml", "smartTag"):
                self.tracked = self.tracked or kind in ("ins", "moveTo")
                self.body(item, where)
            elif kind in ("del", "moveFrom"):
                self.tracked = True
            elif kind == "altChunk":
                self.skipped["embedded"] += 1
            elif kind == "AlternateContent":
                choice = child(item, "Choice")
                chosen = choice if choice is not None and len(choice) else child(item, "Fallback")
                if chosen is not None:
                    self.body(chosen, where)

    def read_boxes(self, where: str) -> None:
        boxes, self.boxes = self.boxes, []
        for box in boxes:
            self.body(box, f"{where} text box".strip())

    def cells(self, row: Any) -> list[Any]:
        out = []
        for item in row:
            kind = local(item)
            if kind == "tc":
                out.append(item)
            elif kind == "sdt":
                content = child(item, "sdtContent")
                out += self.cells(content) if content is not None else []
            elif kind in ("customXml", "ins", "moveTo"):
                out += self.cells(item)
        return out

    def rows(self, table: Any) -> list[Any]:
        out = []
        for item in table:
            kind = local(item)
            if kind == "tr":
                properties = child(item, "trPr")
                if properties is not None and child(properties, "del") is not None:
                    self.tracked = True
                    continue
                if properties is not None and child(properties, "ins") is not None:
                    self.tracked = True
                out.append(item)
            elif kind == "sdt":
                content = child(item, "sdtContent")
                out += self.rows(content) if content is not None else []
            elif kind in ("customXml", "ins", "moveTo"):
                out += self.rows(item)
        return out

    def table(self, node: Any, where: str) -> None:
        rows: list[list[str]] = []
        nested: list[Any] = []
        for row in self.rows(node):
            line: list[str] = []
            for cell in self.cells(row):
                properties = child(cell, "tcPr")
                span, continued = 1, False
                if properties is not None:
                    grid = child(properties, "gridSpan")
                    if grid is not None and (attr(grid, "val") or "").isdigit():
                        span = min(int(attr(grid, "val") or 1), 100)
                    merge = child(properties, "vMerge")
                    continued = merge is not None and attr(merge, "val") in (None, "continue")
                text = self.cell_text(cell, nested)
                line += ["" if continued and not text.strip() else text, *[""] * (span - 1)]
            rows.append(line)
        self.out.table(rows, where)
        for inner in nested:
            self.table(inner, where)
        self.read_boxes(where)

    def cell_text(self, node: Any, nested: list[Any]) -> str:
        parts = []
        for item in node:
            kind = local(item)
            if kind == "p":
                parts.append(self.paragraph(item)[0])
            elif kind == "tbl":
                nested.append(item)
            elif kind == "sdt":
                content = child(item, "sdtContent")
                if content is not None:
                    parts.append(self.cell_text(content, nested))
            elif kind in ("ins", "moveTo", "customXml"):
                parts.append(self.cell_text(item, nested))
        return " ".join(p for p in parts if p.strip())

    def read(self) -> None:
        relations = self.package.relations(self.main)
        seen: set[str] = set()
        related = [(k, t) for _, k, t in relations if t in self.package.names]
        for kind, target in related:
            if kind == "header" and target not in seen:
                seen.add(target)
                self.body(self.package.xml(target), "header")
        document = self.package.xml(self.main)
        body = child(document, "body")
        if body is not None:
            self.body(body)
        for wanted, where in (("footnotes", "footnote"), ("endnotes", "endnote")):
            for kind, target in related:
                if kind != wanted or target in seen:
                    continue
                seen.add(target)
                for note in self.package.xml(target):
                    if attr(note, "type") in (None, "normal"):
                        self.body(note, where)
        for kind, target in related:
            if kind == "footer" and target not in seen:
                seen.add(target)
                self.body(self.package.xml(target), "footer")
            elif kind == "comments" and target not in seen:
                seen.add(target)
                self.skipped["comment"] += sum(
                    1 for c in self.package.xml(target) if local(c) == "comment"
                )


def read_word(name: str, content: bytes) -> Report:
    word = _Word(Package(content))
    word.read()
    notices = []
    if word.tracked:
        notices.append(
            "This file has tracked changes. Insertions were read as part of the text and "
            "deletions as gone."
        )
    if word.unseen:
        n = len(word.unseen)
        notices.append(
            f"{n} piece{'s' if n > 1 else ''} of text {'are' if n > 1 else 'is'} white or tiny, so "
            f"a reader may not see {'them. They were' if n > 1 else 'it. It was'} read like the rest: "
            f"“{one_line(' / '.join(word.unseen), 200)}”"
        )
    return Report(
        name=name,
        kind="docx",
        text=word.out.text,
        blocks=word.out.blocks,
        notices=notices,
        not_read=count_names(word.skipped),
    )
