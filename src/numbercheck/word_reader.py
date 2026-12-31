"""Word files, read from their XML.

The usual library leaves out text in tracked insertions and content controls and includes
hidden text, so the parts are read here directly. Everything that holds text is either read or
counted under "not read": what the reading doesn't come across is counted at the end.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from typing import Any

from .document import Report, ReportBuilder, set_off
from .errors import FileRefused
from .recipe import one_line
from .xml_parts import Package, attr, child, local, switched_on

_PAGE_FIELDS = re.compile(r"^\s*(?:PAGE|NUMPAGES|SECTIONPAGES|PAGEREF|SECTION)\b", re.IGNORECASE)
_PAGE_NUMBER = re.compile(r"[\s\divxlcdmIVXLCDM.–-]*|\s*[A-Za-z]\s*")
_TOC_FIELD = re.compile(r"^\s*(?:TOC|INDEX)\b", re.IGNORECASE)
_WHITE = re.compile(r"(?:[Ff][0-9A-Fa-f]){3}")
_AROUND_RUNS = ("hyperlink", "bdo", "dir")
_EQUATIONS = ("oMath", "oMathPara")

NAMES = {
    "image": ("image", "images"),
    "chart": ("chart", "charts"),
    "diagram": ("diagram", "diagrams"),
    "drawing": ("drawing with text in it", "drawings with text in them"),
    "comment": ("comment", "comments"),
    "hidden": ("piece of hidden text", "pieces of hidden text"),
    "equation": ("equation", "equations"),
    "embedded": ("embedded file", "embedded files"),
    "linked": ("linked document", "linked documents"),
    "symbol": ("symbol from a special font", "symbols from a special font"),
    "contents": ("table of contents", "tables of contents"),
    "version": (
        "passage that the file also holds with other numbers",
        "passages that the file also holds with other numbers",
    ),
    "other": (
        "piece of text in a form that NumberCheck doesn't know",
        "pieces of text in a form that NumberCheck doesn't know",
    ),
}


def count_names(counts: Counter[str]) -> list[str]:
    return [f"{counts[k]} {NAMES[k][counts[k] > 1]}" for k in NAMES if counts[k]]


def _texts(node: Any) -> Iterator[Any]:
    """Every element that holds text, whatever it belongs to."""
    return (e for e in node.iter() if e.tag.rpartition("}")[2] == "t")


def _chosen(node: Any) -> Any:
    """A file can hold a passage twice, for newer and for older programs. This is the one read."""
    choice = child(node, "Choice")
    chosen = choice if choice is not None and len(choice) else child(node, "Fallback")
    return chosen if chosen is not None else ()


def _digits(node: Any) -> str:
    """The digits of the text in a node, without those of a second version inside it."""
    if local(node) == "t":
        return re.sub(r"\D", "", node.text or "")
    return "".join(
        _digits(x) for x in (_chosen(node) if local(node) == "AlternateContent" else node)
    )


def _coloured(shading: Any | None) -> bool:
    """Whether shading puts a colour behind the text. "auto" and white are the bare page."""
    if shading is None:
        return False
    pattern = attr(shading, "val") or "clear"
    over = attr(shading, "color") or "auto"  # the dots or lines of a pattern; auto is black
    fill = attr(shading, "fill") or "auto"
    if pattern not in ("clear", "nil") and not _WHITE.fullmatch(over):
        return True
    return fill != "auto" and not _WHITE.fullmatch(fill)


def _look(properties: Any | None, shading: str = "shd") -> dict[str, str]:
    """The properties that decide whether and where a reader sees the text. The shading of a
    paragraph is called "band", because it shows behind runs that have none."""
    out: dict[str, str] = {}
    for p in properties if properties is not None else ():
        kind = local(p)
        if kind == "vanish":
            out[kind] = "on" if switched_on(p) else ""
        elif kind == "shd":
            out[shading] = "on" if _coloured(p) else ""
        elif kind == "highlight":
            out[kind] = "" if attr(p, "val") in (None, "none", "white") else "on"
        elif kind in ("vertAlign", "position", "color", "sz"):
            out[kind] = attr(p, "val") or ""
    return out


class _Word:
    def __init__(self, package: Package) -> None:
        self.package = package
        self.main = package.main_part()
        self.out = ReportBuilder()
        self.skipped: Counter[str] = Counter()
        self.missing: list[str] = []
        self.done: set[Any] = set()  # text elements that were read, or counted as not read
        self.tracked = False
        self.unclosed = False
        self.lines: dict[Any, int] = {}  # how far most text of a paragraph is raised
        self.boxes: list[Any] = []  # text boxes found inside a paragraph, read after it
        self.fields: list[dict[str, Any]] = []
        self.looks: dict[str, dict[str, str]] = {}  # by style, with what it is based on
        self.tinted: set[str] = set()  # table styles that colour some cells
        self.usual_style = ""
        self.heading_styles: dict[str, int] = {}
        self.contents_styles: set[str] = set()
        self.in_contents = False
        self.colour_behind = False  # the text may stand on the colour of a cell or a shape
        self.unseen: list[str] = []
        self.styles()

    def styles(self) -> None:
        targets = [t for _, k, t in self.package.relations(self.main) if k == "styles"]
        if not targets or targets[0] not in self.package.names:
            return
        based: dict[str, str] = {}
        own: dict[str, dict[str, str]] = {}
        own_tint: set[str] = set()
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
            own[sid] = {**_look(child(style, "pPr"), "band"), **_look(child(style, "rPr"))}
            if any(local(e) == "shd" and _coloured(e) for e in style.iter()):
                own_tint.add(sid)
            if attr(style, "type") == "paragraph" and attr(style, "default") in ("1", "true"):
                self.usual_style = sid
        for sid in own:
            line: list[str] = []
            at = sid
            while at in own and at not in line:
                line.append(at)
                at = based.get(at, "")
            self.looks[sid] = {k: v for s in reversed(line) for k, v in own[s].items()}
            if own_tint.intersection(line):
                self.tinted.add(sid)

    # what is left out

    def passed(self, node: Any) -> None:
        """The text in here is accounted for, so it isn't counted again at the end."""
        self.done.update(_texts(node))

    def skip(self, kind: str, node: Any) -> None:
        self.skipped[kind] += 1
        self.passed(node)

    def left_over(self, part: Any) -> None:
        """Whatever text the reading didn't come across is counted, so that a kind of content
        nobody thought of can't disappear without a word."""
        left = [t for t in _texts(part) if t not in self.done and (t.text or "").strip()]
        self.skipped["other"] += len({next(t.iterancestors("{*}p", "{*}oMath"), t) for t in left})
        self.unclosed = self.unclosed or self.in_field(_TOC_FIELD)
        self.fields.clear()

    def version(self, node: Any) -> Any:
        """The version of a passage that is read. The others should have the same numbers."""
        chosen = _chosen(node)
        shown = _digits(node)
        for other in node:
            if other is not chosen:
                self.passed(other)
                if _digits(other) not in ("", shown):
                    self.skipped["version"] += 1
        return chosen

    def inside(self, node: Any) -> Iterator[Any]:
        """The content of a node, with everything opened that only wraps other content."""
        for item in node:
            kind = local(item)
            if kind == "sdt":
                content = child(item, "sdtContent")
                yield from self.inside(content) if content is not None else ()
            elif kind in ("ins", "moveTo"):
                self.tracked = True
                yield from self.inside(item)
            elif kind in ("del", "moveFrom"):
                self.tracked = True
                self.passed(item)
            elif kind in ("customXml", "smartTag"):
                yield from self.inside(item)
            elif kind == "AlternateContent":
                yield from self.inside(self.version(item))
            else:
                yield item

    # runs and text

    def look(self, run: Any, paragraph: dict[str, str]) -> dict[str, str]:
        properties = child(run, "rPr")
        if properties is None:
            return paragraph
        style = child(properties, "rStyle")
        named = self.looks.get(attr(style, "val") or "", {}) if style is not None else {}
        if named.get("vanish") == "":
            named = {k: v for k, v in named.items() if k != "vanish"}
        return {**paragraph, **named, **_look(properties)}

    def hard_to_see(self, look: dict[str, str]) -> bool:
        """White on the white page, or too small to read. Instructions meant for a program and
        not for the reader are often written like this."""
        behind = self.colour_behind or any(look.get(k) for k in ("shd", "band", "highlight"))
        size = look.get("sz", "")
        tiny = size.isdigit() and int(size) <= 4  # in half points
        return tiny or (not behind and _WHITE.fullmatch(look.get("color", "")) is not None)

    def height(self, run: Any, look: dict[str, str], paragraph: dict[str, str]) -> int:
        """1 for text raised above its line, -1 for text below it, 0 for text on the line."""
        if (align := look.get("vertAlign")) in ("superscript", "subscript"):
            return 1 if align == "superscript" else -1
        if not (own := _whole(look.get("position", ""))):
            return 0
        # A whole line can be moved, so the text is compared with the rest of its paragraph
        whole = next(run.iterancestors("{*}p"), run)
        if whole not in self.lines:
            usual: Counter[int] = Counter()
            for other in whole.iter(run.tag):
                place = _whole(self.look(other, paragraph).get("position", ""))
                usual[place] += sum(len(t.text or "") for t in _texts(other))
            self.lines[whole] = usual.most_common(1)[0][0]
        return 1 if own > self.lines[whole] else -1 if own < self.lines[whole] else 0

    def in_field(self, wanted: re.Pattern[str]) -> bool:
        return any(f["shown"] and wanted.match(f["code"]) for f in self.fields)

    def run_text(self, run: Any, paragraph: dict[str, str]) -> str:
        look = self.look(run, paragraph)
        parts: list[str] = []
        height = self.height(run, look, paragraph)
        for node in run:
            kind = local(node)
            if kind == "t":
                if len(node):  # other programs may show the text around it, or not
                    raise FileRefused("This file has something inside a piece of text, so it is not opened.")  # fmt: skip
                self.done.add(node)
                text = node.text or ""
                if self.in_field(_PAGE_FIELDS) and _PAGE_NUMBER.fullmatch(text):
                    continue
                if self.in_field(_TOC_FIELD):
                    self.contents()
                    continue
                parts.append(set_off(text, height < 0) if height else text)
            elif kind in ("tab", "ptab"):
                parts.append("\t")
            elif kind in ("br", "cr"):
                parts.append(" ")
            elif kind == "noBreakHyphen":
                parts.append("-")
            elif kind == "sym":  # it could be a minus or a digit, so it must leave a trace
                self.skipped["symbol"] += 1
                parts.append("\ufffd")
            elif kind == "fldChar":
                self.field(attr(node, "fldCharType") or "")
            elif kind == "instrText" and self.fields:
                self.fields[-1]["code"] += node.text or ""
            elif kind == "ruby":
                base = child(node, "rubyBase")
                parts.append(self.inline(base, paragraph) if base is not None else "")
            elif kind in ("drawing", "pict", "object", "AlternateContent"):
                self.graphic(node, look.get("vanish") == "on")
        text = "".join(parts)
        if not text.strip():
            return text
        if look.get("vanish") == "on":
            self.skipped["hidden"] += 1
            return ""
        if self.hard_to_see(look):
            self.unseen.append(text.strip())
        return text

    def contents(self) -> None:
        if not self.in_contents:
            self.skipped["contents"] += 1
        self.in_contents = True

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
            for part in self.version(node):
                self.graphic(part, hidden)
        elif kind == "txbxContent":
            if hidden:
                self.skip("hidden", node)
            else:
                self.boxes.append(node)
        elif kind in ("pic", "imagedata", "ms:contentPart"):  # the last is written with a pen
            self.skip("image", node)
        elif kind in ("chart", "ms:chart"):
            self.skip("chart", node)
        elif kind == "relIds":
            self.skip("diagram", node)
        elif kind in ("OLEObject", "control"):
            self.skip("embedded", node)
        elif kind == "txBody" or (kind == "textpath" and attr(node, "string")):
            self.skip("drawing", node)
        else:
            for part in node:
                self.graphic(part, hidden)

    def inline(self, node: Any, look: dict[str, str]) -> str:
        parts: list[str] = []
        for item in self.inside(node):
            kind = local(item)
            if kind == "r":
                parts.append(self.run_text(item, look))
            elif kind == "fldSimple":
                self.fields.append({"code": attr(item, "instr") or "", "shown": True})
                parts.append(self.inline(item, look))
                self.fields.pop()
            elif kind in _AROUND_RUNS and attr(item, "val") != "rtl":  # that turns 21 into 12
                parts.append(self.inline(item, look))
            else:
                self.aside(item)
        return "".join(parts)

    def aside(self, item: Any) -> None:
        """Count content that isn't text of this document."""
        kind = local(item)
        if kind in _EQUATIONS:
            self.skip("equation", item)
        elif kind == "altChunk":
            self.skip("embedded", item)
        elif kind == "subDoc":
            self.skip("linked", item)

    def paragraph(self, node: Any) -> tuple[str, int, bool]:
        """The text, the heading level (0 for none) and whether it is a list item."""
        properties = child(node, "pPr")
        style = child(properties, "pStyle") if properties is not None else None
        sid = (attr(style, "val") or "") if style is not None else self.usual_style
        look = self.looks.get(sid, {})
        level, item = 0, False
        if properties is not None:
            level = self.heading_styles.get(sid, 0)
            look = {**look, **_look(properties, "band")}
            outline = child(properties, "outlineLvl")
            if outline is not None and (value := attr(outline, "val") or "").isdigit():
                level = int(value) + 1 if int(value) < 9 else 0
            item = child(properties, "numPr") is not None and not level
        if sid in self.contents_styles:
            self.contents()
            self.inline(node, look)  # keeps the field state right
            return "", 0, False
        text = self.inline(node, look)
        if self.in_field(_PAGE_FIELDS):  # it has no end, so what it hid may not be a page number
            self.skipped["other"] += 1
            self.fields = [f for f in self.fields if not _PAGE_FIELDS.match(f["code"])]
        if text.strip():
            self.in_contents = False
        return text, level, item

    # blocks

    def body(self, node: Any, where: str = "") -> None:
        for item in self.inside(node):
            kind = local(item)
            if kind == "p":
                self.colour_behind = where.endswith("text box")
                text, level, listed = self.paragraph(item)
                name = "heading" if level else "item" if listed else "paragraph"
                self.out.block(name, text, level, where)  # type: ignore[arg-type]
                self.read_boxes(where)
            elif kind == "tbl":
                self.table(item, where, where.endswith("text box"))
            else:
                self.aside(item)

    def read_boxes(self, where: str) -> None:
        boxes, self.boxes = self.boxes, []
        for box in boxes:
            self.body(box, f"{where} text box".strip())

    def rows(self, table: Any) -> Iterator[Any]:
        for item in self.inside(table):
            if local(item) != "tr":
                continue
            properties = child(item, "trPr")
            changes = {local(x) for x in properties} if properties is not None else set()
            self.tracked = self.tracked or bool(changes & {"ins", "del"})
            if "del" in changes:
                self.passed(item)
            else:
                yield item

    def table(self, node: Any, where: str, colour: bool) -> None:
        """`colour`: whether the table stands on something that may be coloured."""
        rows: list[list[str]] = []
        wide: list[list[int]] = []
        nested: list[tuple[Any, bool]] = []
        about = child(node, "tblPr")
        if about is not None:
            style = child(about, "tblStyle")
            colour = colour or _coloured(child(about, "shd"))
            colour = colour or (style is not None and attr(style, "val") in self.tinted)
        for row in self.rows(node):
            before = _count(child(row, "trPr"), "gridBefore", 0)  # the row starts further in
            line, spans = [""] * before, [1] * before
            for cell in self.inside(row):
                if local(cell) != "tc":
                    continue
                properties = child(cell, "tcPr")
                span = _count(properties, "gridSpan", 1)
                merge = child(properties, "vMerge") if properties is not None else None
                continued = merge is not None and attr(merge, "val") in (None, "continue")
                behind = properties is not None and _coloured(child(properties, "shd"))
                self.colour_behind = colour or behind
                text = self.cell_text(cell, nested)
                line += ["" if continued and not text.strip() else text, *[""] * (span - 1)]
                spans += [span, *[1] * (span - 1)]
            rows.append(line)
            wide.append(spans)
        self.out.table(rows, where, wide if any(n > 1 for row in wide for n in row) else None)
        for inner, behind in nested:
            self.table(inner, where, behind)
        self.read_boxes(where)

    def cell_text(self, node: Any, nested: list[tuple[Any, bool]]) -> str:
        parts = []
        for item in self.inside(node):
            kind = local(item)
            if kind == "p":
                parts.append(self.paragraph(item)[0])
            elif kind == "tbl":
                nested.append((item, self.colour_behind))
            else:
                self.aside(item)
        return " ".join(p for p in parts if p.strip())

    def related(self, wanted: str) -> Iterator[Any]:
        """The parts of a kind, each once. One that isn't in the file is named."""
        targets = [t for _, kind, t in self.package.relations(self.main) if kind == wanted]
        for target in dict.fromkeys(targets):
            if target in self.package.names:
                yield self.package.xml(target)
            else:
                name = wanted if wanted.endswith("s") else f"{wanted}s"
                self.missing.append(f"some {name}, which are missing from the file")

    def read(self) -> None:
        for part in self.related("header"):
            self.body(part, "header")
            self.left_over(part)
        document = self.package.xml(self.main)
        body = child(document, "body")
        if body is not None:
            self.body(body)
        self.left_over(document)
        for wanted, where in (("footnotes", "footnote"), ("endnotes", "endnote")):
            for part in self.related(wanted):
                for note in part:
                    if attr(note, "type") in (None, "normal"):
                        self.body(note, where)
                    else:
                        self.passed(note)  # the line above the notes
                self.left_over(part)
        for part in self.related("footer"):
            self.body(part, "footer")
            self.left_over(part)
        for part in self.related("comments"):
            self.skipped["comment"] += sum(1 for c in part if local(c) == "comment")


def _whole(value: str) -> int:
    return int(value) if re.fullmatch(r"-?\d{1,4}", value) else 0


def _count(properties: Any | None, name: str, usual: int) -> int:
    found = child(properties, name) if properties is not None else None
    value = (attr(found, "val") or "") if found is not None else ""
    return min(int(value), 100) if value.isdigit() else usual


def read_word(name: str, content: bytes) -> Report:
    word = _Word(Package(content))
    word.read()
    notices = []
    if word.tracked:
        notices.append(
            "This file has tracked changes. Insertions were read as part of the text and "
            "deletions as gone."
        )
    if word.unclosed:
        notices.append(
            "The table of contents in this file has no end, so text after it may be missing."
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
        not_read=[*count_names(word.skipped), *word.missing],
    )
