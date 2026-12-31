"""What Excel shows around a number: the percent sign, the currency or the unit that a cell's
number format adds. The value alone, such as 0.359, does not say that people see 35.9%."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal
from typing import Any, NamedTuple

from .numerals import SCALE_NAMES, currency_code
from .xml_parts import Package, attr, child, local

LOCAL = "the computer's own currency"
# formats that a file may use without spelling them out; the currency depends on the computer
_BUILT_IN = {"9": "0%", "10": "0.00%"}
_BUILT_IN_MONEY = frozenset({"5", "6", "7", "8", "42", "44"})
_PIECE = re.compile(
    r'\[\$(?P<sign>[^\]-]*)[^\]]*\]|\[[^\]]*\]|"(?P<quoted>[^"]*)"|\\(?P<escaped>.)|[_*].|(?P<plain>.)',
    re.DOTALL,
)


class Shown(NamedTuple):
    percent: bool = False  # shown times 100, with a %
    percent_sign: bool = False  # a % that is only written behind the number: 35.9 is 35.9%
    currency: str = ""
    scale: Decimal = Decimal(1)  # from a word, as in 4.57 lakh
    divided: Decimal = Decimal(1)  # the format #,##0, shows 1200 thousand as 1,200
    unit: str = ""  # other words, such as kg, or Dr and Cr


def read_format(code: str) -> Shown:
    """A number format, by its first section, which is the one for positive numbers."""
    plain = words = sign = ""
    for m in _PIECE.finditer(code[:500]):
        if m.group("plain") == ";":
            break
        sign = sign or (m.group("sign") or "").strip()
        words += m.group("quoted") or m.group("escaped") or " "
        plain += m.group("plain") or ""
    texts = [w for w in words.split() if any(ch.isalnum() or ch in "₹$€£¥%" for ch in w)]
    texts += re.findall(r"[₹$€£¥]", plain)
    if len(sign) > 4 or not all(ch == "." or unicodedata.category(ch)[0] in "LS" for ch in sign):
        sign = ""  # a currency sign from a file is untrusted, and it is shown and sent
    currency = currency_code(sign) or sign or next(filter(None, map(currency_code, texts)), "")
    digits = re.sub(r"[^0#?.,]", "", plain)
    commas = re.search(r"(,+)(?=\.|$)", digits)
    divided = Decimal(1000) ** len(commas.group(1)) if commas and re.search("[0#?]", digits) else 1
    scale, unit = Decimal(1), []
    for text in texts:
        found = SCALE_NAMES.get(text.lower())
        # one letter can be a unit too, as in 5 m, and Cr is also short for credit
        if found and ((len(text) > 1 and text.lower() != "cr") or found == divided):
            scale = found
        elif not currency_code(text) and any(ch.isalpha() for ch in text):
            unit.append(text)
    return Shown(
        percent="%" in plain,
        percent_sign="%" in words,
        currency=currency,
        scale=scale,
        divided=Decimal(divided),
        unit=" ".join(unit)[:20],
    )


def _children(root: Any, name: str) -> list[Any]:
    part = child(root, name)
    return [] if part is None else list(part)


def cell_formats(package: Package, main: str) -> dict[str, Shown]:
    """What each cell style adds to a number, by the number that cells use for their style.
    Styles that add nothing are left out."""
    part = next((t for _, kind, t in package.relations(main) if kind == "styles"), "")
    if part not in package.names:
        return {}
    root = package.xml(part)
    codes = dict(_BUILT_IN)
    for element in _children(root, "numFmts"):
        codes[attr(element, "numFmtId") or ""] = attr(element, "formatCode") or ""
    known: dict[str, Shown] = {}
    out: dict[str, Shown] = {}
    for i, element in enumerate(e for e in _children(root, "cellXfs") if local(e) == "xf"):
        id = attr(element, "numFmtId") or "0"
        if id not in known:
            if id not in codes and id in _BUILT_IN_MONEY:
                known[id] = Shown(currency=LOCAL)
            else:
                known[id] = read_format(codes.get(id, ""))
        if known[id] != Shown():
            out[str(i)] = known[id]
    return out
