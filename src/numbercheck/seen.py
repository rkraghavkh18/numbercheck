"""A stretch of the report as a person sees it, for finding the numbers in it.

"**4**.57", a number with a zero-width space inside and "₹1.50&nbsp;crore" look like ordinary numbers
to a reader, so they are read as ordinary numbers. Where what a reader sees is not certain, the
place is remembered, and a figure there gets a doubt.
"""

from __future__ import annotations

import html
import re
import unicodedata

from .document import Report, Span

_INVISIBLE = {"\u034f", "\u180e"}  # the others are in the category Cf
# Characters that turn the reading direction around, up to the one that ends it
_TURN = {"\u202b", "\u202e", "\u2067"}
_OPEN = {*_TURN, "\u202a", "\u202d", "\u2066", "\u2068"}
_CLOSE = {"\u202c", "\u2069"}
_TURN_NEXT = {"\u200f", "\u061c"}  # these only move what stands beside them, such as a minus

_MARKUP = re.compile(
    r"(?P<quote>^ {0,3}>(?: {0,3}>)* ?)"
    r"|\\(?P<literal>[^\w\s])"
    r"|(?P<entity>&(?:#\d{1,7}|#[xX][0-9A-Fa-f]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});)"
    r"|(?P<tag></?(?P<name>[A-Za-z][A-Za-z0-9]*)[^<>]*>|<!--[^<>]{0,500}-->)"
    r"|(?P<emphasis>[*_`]+|~~)",
    re.MULTILINE,
)
_IN_LINE = re.compile(
    r"a|abbr|b|big|cite|code|del|em|font|i|ins|kbd|mark|q|s|small|span|strong|sub|sup|u", re.I
)
# "crore<sup>1</sup>": a short mark, not a tag that makes the rest of the text small
_SMALL_MARK = re.compile(r"[^<>]{1,8}</su[bp]>", re.IGNORECASE)
_RAISED = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
_LOWERED = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


class SeenText:
    """`text` is what a reader sees. Every position in it can be turned back into one in the
    report."""

    def __init__(self, report: Report, span: Span) -> None:
        self._source = report.text[span.start : span.end]
        self._offset = span.start
        self._line_start = span.start == 0 or report.text[span.start - 1] == "\n"
        self._kept: list[str] = []
        self._from: list[Span] = []
        self._depth: list[bool] = []  # open direction characters; True for one that turns
        self._turn_next = False
        self.joined: set[int] = set()  # where marks were taken out between two digits
        self.turned: set[int] = set()  # what a reader may see in another order
        self.codes: list[Span] = []  # characters written with digits, such as "&#8377;"
        if report.kind == "md":
            self._markdown()
        else:
            self._add(0, len(self._source))
        self.text = "".join(self._kept)

    def span(self, start: int, end: int) -> Span:
        return Span(self._from[start].start, self._from[end - 1].end)

    def _add(self, start: int, end: int, raised: str = "") -> None:
        for i in range(start, end):
            ch = self._source[i]
            if raised and ch in "0123456789":
                ch = ch.translate(_RAISED if raised == "sup" else _LOWERED)
            self._keep(ch, i, i + 1)

    def _keep(self, ch: str, start: int, end: int) -> None:
        """One character of the report. What can't be seen is left out."""
        if ch in _OPEN:
            self._depth.append(ch in _TURN)
        elif ch in _CLOSE and self._depth:
            self._depth.pop()
        elif ch in _TURN_NEXT:
            self._turn_next = True
            self.turned.add(len(self._kept) - 1)
        if ch in _INVISIBLE or unicodedata.category(ch) == "Cf":
            return
        if ch.isdecimal():
            ch = str(unicodedata.decimal(ch))  # full-width and other scripts' digits
        elif ch in "\n\r\t\f\v\x85\u2028\u2029":
            ch = " "
        if self._turn_next or True in self._depth:
            self.turned.add(len(self._kept))
            self._turn_next = False
        self._kept.append(ch)
        self._from.append(Span(self._offset + start, self._offset + end))

    def _markdown(self) -> None:
        source = self._source
        at = 0
        raised = ""
        for m in _MARKUP.finditer(source):
            start, end = m.span()
            self._add(at, start, raised)
            at = end
            between = (
                source[max(0, start - 1) : start].isdecimal() and source[end : end + 1].isdecimal()
            )
            if m.group("literal"):
                self._keep(m.group("literal"), start, end)
            elif m.group("quote"):
                if start == 0 and not self._line_start:
                    self._add(start, end)  # ">5%" in a table cell
            elif m.group("entity"):
                ch = html.unescape(m.group())
                if len(ch) == 1:
                    self._keep(ch, start, end)
                    if any(c.isdecimal() for c in m.group()):
                        self.codes.append(Span(self._offset + start, self._offset + end))
                else:
                    self._add(start, end)
            elif m.group("tag"):
                name = (m.group("name") or "").lower()
                if raised or (name in ("sub", "sup") and _SMALL_MARK.match(source, end)):
                    raised = "" if raised else name
                elif between and (not name or _IN_LINE.fullmatch(name)):
                    self.joined.add(len(self._kept))
                elif any(c.isdecimal() for c in m.group()):
                    self._add(start, end)  # its digits are listed as part of a tag
                elif name and not _IN_LINE.fullmatch(name):
                    self._keep(" ", start, end)  # a line break or a new cell
            elif between and not self._pair(m.group(), start, end):
                self._add(start, end)  # 5*3 is a sum, not emphasis
            elif between:
                self.joined.add(len(self._kept))
            elif (
                set(m.group()) == {"_"}
                and source[max(0, start - 1) : start].isalnum()
                and source[end : end + 1].isalnum()
            ):
                self._add(start, end)  # net_amount
        self._add(at, len(source), raised)

    def _pair(self, mark: str, start: int, end: int) -> bool:
        """Whether the same mark stands elsewhere too, as emphasis needs one on both sides."""
        if set(mark) == {"_"}:
            return False
        return mark in self._source[max(0, start - 200) : start] or (
            mark in self._source[end : end + 200]
        )
