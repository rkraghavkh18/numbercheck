"""Markdown and plain text. The report's text is the file's own text, so nothing is lost:
the blocks only say what each stretch of it is."""

from __future__ import annotations

import re

from .document import Block, Report, Span
from .safety import decode_text

_FENCE = re.compile(r"\s{0,3}(```+|~~~+)")
_HEADING = re.compile(r"\s{0,3}(#{1,6})(?:\s|$)")
_ITEM = re.compile(r"\s*(?:[-*+•]|\(?(?P<n>\d{1,3})[.)])\s+")
_QUOTE = re.compile(r" {0,3}>(?: {0,3}>)* ?")
_SEPARATOR = re.compile(r"\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?")
_RULE = re.compile(r"\s{0,3}(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,}|=+|-+)")
_IMAGE = re.compile(r"!\[[^\]\n]{0,1000}\]\([^)\n]{0,1000}\)|<img\b", re.IGNORECASE)


def _cells(line: str, offset: int) -> list[Span]:
    """The cells of a Markdown table row, without the space around them."""
    cuts = [m.start() for m in re.finditer(r"(?<!\\)\|", line)]
    body_start = 0
    body_end = len(line.rstrip())
    if cuts and not line[: cuts[0]].strip():
        body_start = cuts.pop(0) + 1
    if cuts and not line[cuts[-1] + 1 :].strip():
        body_end = cuts.pop()
    edges = [body_start, *[c + 1 for c in cuts]], [*cuts, body_end]
    out = []
    for start, end in zip(*edges, strict=True):
        cell = line[start:end]
        lead = len(cell) - len(cell.lstrip())
        stop = start + len(cell.rstrip()) if cell.strip() else start
        out.append(Span(offset + min(start + lead, stop), offset + stop))
    return out


def read_text_report(name: str, kind: str, content: bytes) -> Report:
    text, notice = decode_text(content)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    notices = [notice] if notice else []
    not_read: list[str] = []
    lines: list[tuple[int, str]] = []
    quoted: list[bool] = []
    at = 0
    for line in text.split("\n"):
        # a quote is read like any other text, without its marks
        mark = _QUOTE.match(line) if kind == "md" else None
        skipped = mark.end() if mark else 0
        lines.append((at + skipped, line[skipped:]))
        quoted.append(mark is not None)
        at += len(line) + 1

    blocks: list[Block] = []
    last_number = 0  # of the last item in a numbered list

    def starts_item(line: str) -> bool:
        """Whether a line inside a paragraph starts a list. "45. Net sales were flat." after "the
        number of stores had reached" does not, as only 1 or the next number can."""
        m = _ITEM.match(line)
        return m is not None and (m.group("n") is None or int(m.group("n")) in (1, last_number + 1))

    def goes_on(j: int) -> bool:
        """Whether line j belongs to the paragraph above it."""
        line = lines[j][1]
        following = lines[j + 1][1] if j + 1 < len(lines) else ""
        return bool(
            line.strip()
            and not starts_item(line)
            and not (quoted[j] and not quoted[j - 1])
            and not (kind == "md" and (_HEADING.match(line) or _FENCE.match(line)))
            and not _RULE.fullmatch(line.rstrip())
            and not ("|" in line and "|" in following and _SEPARATOR.fullmatch(following.strip()))
        )

    def add(kind_: str, first: int, last: int, level: int = 0) -> None:
        start = lines[first][0]
        end = lines[last][0] + len(lines[last][1])
        if text[start:end].strip():
            blocks.append(
                Block.model_validate({"kind": kind_, "start": start, "end": end, "level": level})
            )

    i = 0
    while i < len(lines):
        line = lines[i][1]
        if not line.strip():
            i += 1
            continue
        if kind == "md" and (fence := _FENCE.match(line)):
            j = i + 1
            while j < len(lines) and not lines[j][1].lstrip().startswith(fence.group(1)):
                j += 1
            add("paragraph", i, min(j, len(lines) - 1))
            i = j + 1
            continue
        if kind == "md" and (h := _HEADING.match(line)):
            add("heading", i, i, len(h.group(1)))
            i += 1
            continue
        following = lines[i + 1][1] if i + 1 < len(lines) else ""
        if "|" in line and "|" in following and _SEPARATOR.fullmatch(following.strip()):
            j = i + 2
            while j < len(lines) and "|" in lines[j][1] and lines[j][1].strip():
                j += 1
            rows = [_cells(lines[k][1], lines[k][0]) for k in (i, *range(i + 2, j))]
            blocks.append(
                Block(
                    kind="table",
                    start=lines[i][0],
                    end=lines[j - 1][0] + len(lines[j - 1][1]),
                    rows=rows,
                )
            )
            i = j
            continue
        if _RULE.fullmatch(line.rstrip()):
            i += 1
            continue
        if item := _ITEM.match(line):
            last_number = int(item.group("n") or 0) or last_number
            j = i + 1
            # in plain text, a line that isn't indented goes on only in the middle of a sentence
            while (
                j < len(lines)
                and goes_on(j)
                and (kind == "md" or lines[j][1][:1].isspace() or lines[j][1][:1].islower())
            ):
                j += 1
            add("item", i, j - 1)
            i = j
            continue
        j = i + 1
        while j < len(lines) and goes_on(j):
            j += 1
        underline = lines[j][1].strip() if j < len(lines) else ""
        if kind == "md" and j == i + 1 and re.fullmatch(r"=+|-+", underline):
            add("heading", i, i, 1 if underline[0] == "=" else 2)
            j += 1
        else:
            add("paragraph", i, j - 1)
        i = j
    if kind == "md" and (images := len(_IMAGE.findall(text))):
        not_read.append(f"{images} image{'s' if images > 1 else ''}")
    return Report.model_validate(
        {
            "name": name,
            "kind": kind,
            "text": text,
            "blocks": blocks,
            "notices": notices,
            "not_read": not_read,
        }
    )
