"""Reading one numeral: digits with separators, number words, scales, units and currencies.

Nothing here looks at the surrounding sentence. That is the finder's job.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal, NamedTuple

NumberStyle = Literal["western", "indian", "european"]

THOUSAND = Decimal(1_000)
LAKH = Decimal(100_000)
MILLION = Decimal(1_000_000)
CRORE = Decimal(10_000_000)
BILLION = Decimal(1_000_000_000)
TRILLION = Decimal(1_000_000_000_000)

SCALE_NAMES: dict[str, Decimal] = {
    "lakh crore": TRILLION,
    "lakhs crore": TRILLION,
    "thousand crore": THOUSAND * CRORE,
    "k crore": THOUSAND * CRORE,
    "k cr": THOUSAND * CRORE,
    "thousand": THOUSAND,
    "thousands": THOUSAND,
    "k": THOUSAND,
    "lakh": LAKH,
    "lakhs": LAKH,
    "lac": LAKH,
    "lacs": LAKH,
    "million": MILLION,
    "millions": MILLION,
    "mn": MILLION,
    "mln": MILLION,
    "mio": MILLION,
    "m": MILLION,
    "crore": CRORE,
    "crores": CRORE,
    "cr": CRORE,
    "crs": CRORE,
    "billion": BILLION,
    "billions": BILLION,
    "bn": BILLION,
    "bln": BILLION,
    "b": BILLION,
    "trillion": TRILLION,
    "tn": TRILLION,
    "trn": TRILLION,
}
SCALE_LABELS: dict[Decimal, str] = {
    THOUSAND: "thousand",
    LAKH: "lakh",
    MILLION: "million",
    CRORE: "crore",
    BILLION: "billion",
    TRILLION: "trillion",
}

# How a currency may be written. "$" and "Rs" are used by several countries, so they are kept
# as written and compared as a family (see `same_currency`).
CURRENCY_SYMBOLS: dict[str, str] = {
    "₹": "INR",
    "rs": "Rs",
    "rs.": "Rs",
    "re": "Rs",
    "inr": "INR",
    "us$": "USD",
    "usd": "USD",
    "$": "$",
    "a$": "AUD",
    "aud": "AUD",
    "c$": "CAD",
    "ca$": "CAD",
    "cad": "CAD",
    "s$": "SGD",
    "sgd": "SGD",
    "hk$": "HKD",
    "hkd": "HKD",
    "nz$": "NZD",
    "nzd": "NZD",
    "€": "EUR",
    "eur": "EUR",
    "£": "GBP",
    "gbp": "GBP",
    "¥": "¥",
    "jpy": "JPY",
    "cny": "CNY",
    "rmb": "CNY",
    "chf": "CHF",
    "aed": "AED",
    "sar": "SAR",
    "zar": "ZAR",
    "sek": "SEK",
    "nok": "NOK",
    "dkk": "DKK",
    "krw": "KRW",
    "₩": "KRW",
    "brl": "BRL",
    "r$": "BRL",
    "mxn": "MXN",
    "try": "TRY",
    "₺": "TRY",
    "pln": "PLN",
    "ils": "ILS",
    "₪": "ILS",
    "thb": "THB",
    "฿": "THB",
    "vnd": "VND",
    "₫": "VND",
    "php": "PHP",
    "₱": "PHP",
    "ngn": "NGN",
    "₦": "NGN",
    "idr": "IDR",
    "myr": "MYR",
    "pkr": "PKR",
    "lkr": "LKR",
    "npr": "NPR",
    "bdt": "BDT",
}
CURRENCY_WORDS: dict[str, str] = {
    "rupee": "Rs",
    "rupees": "Rs",
    "dollar": "$",
    "dollars": "$",
    "euro": "EUR",
    "euros": "EUR",
    "pound": "GBP",
    "pounds": "GBP",
    "yen": "JPY",
    "yuan": "CNY",
    "dirham": "AED",
    "dirhams": "AED",
    "francs": "CHF",
}
CURRENCY_FAMILIES: dict[str, frozenset[str]] = {
    "$": frozenset({"$", "USD", "AUD", "CAD", "SGD", "HKD", "NZD"}),
    "Rs": frozenset({"Rs", "INR", "PKR", "LKR", "NPR"}),
    "¥": frozenset({"¥", "JPY", "CNY"}),
}
ISO_CURRENCIES = frozenset(c for c in CURRENCY_SYMBOLS.values() if len(c) == 3)
CURRENCY_SIGNS: dict[str, str] = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "AUD": "A$",
    "CAD": "C$",
    "SGD": "S$",
    "$": "$",
    "Rs": "Rs ",
    "¥": "¥",
}


def same_currency(a: str, b: str) -> bool:
    """Whether two currencies can be the same one: "$" fits USD, but USD does not fit CAD."""
    return a == b or b in CURRENCY_FAMILIES.get(a, ()) or a in CURRENCY_FAMILIES.get(b, ())


def currency_code(text: str) -> str:
    """The currency for a symbol, code or word, or an empty string."""
    key = text.strip().lower()
    return CURRENCY_SYMBOLS.get(key) or CURRENCY_WORDS.get(key) or ""


class Numeral(NamedTuple):
    value: Decimal | None
    decimals: int
    problem: str = ""  # why the value is not known
    code: bool = False  # digits that name something, such as 007 or 4.2.1


EUROPEAN_HINT = (
    "This looks like the European number style (1.234,56). "
    "Set the number style to European if that is how the report is written."
)
ODD_GROUPING = "The commas or dots are not where a known number style puts them."

_PLAIN = re.compile(r"\d+")
_DOT_DECIMAL = re.compile(r"\d*\.(\d+)")
_WESTERN = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.(\d+))?")
_INDIAN = re.compile(r"\d{1,2}(?:,\d{2})+,\d{3}(?:\.(\d+))?")
_SPACED = re.compile(r"\d{1,3}(?:([\u00a0\u202f\u2009'’])\d{3})(?:\1\d{3})*(?:[.,](\d+))?")
_EURO = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,(\d+))?")
_EURO_PLAIN = re.compile(r"\d+,(\d+)")
_LOOKS_EUROPEAN = re.compile(r"\d{1,3}(?:\.\d{3}){2,}|\d{1,3}(?:\.\d{3})+,\d+|\d+,\d{1,2}")
_DOTTED_CODE = re.compile(r"\d{1,4}(?:\.\d{1,4}){2,}")


def read_numeral(text: str, style: NumberStyle = "western") -> Numeral:
    """Read digits with separators. `value` is None when the reading would be a guess."""
    if _PLAIN.fullmatch(text):
        if len(text) > 1 and text[0] == "0":
            return Numeral(None, 0, "A number that starts with zero is a code.", code=True)
        return Numeral(Decimal(text), 0)
    if m := _SPACED.fullmatch(text):
        frac = m.group(2) or ""
        digits = re.sub(r"\D", "", text)
        return Numeral(Decimal(digits).scaleb(-len(frac)), len(frac))
    if style == "european":
        if m := (_EURO.fullmatch(text) or _EURO_PLAIN.fullmatch(text)):
            frac = m.group(1) or ""
            return Numeral(Decimal(text.replace(".", "").replace(",", ".")), len(frac))
    else:
        if m := _DOT_DECIMAL.fullmatch(text):
            return Numeral(Decimal(text), len(m.group(1)))
        if m := (_WESTERN.fullmatch(text) or _INDIAN.fullmatch(text)):
            return Numeral(Decimal(text.replace(",", "")), len(m.group(1) or ""))
        if _LOOKS_EUROPEAN.fullmatch(text):
            return Numeral(None, 0, EUROPEAN_HINT)
    if _DOTTED_CODE.fullmatch(text):
        return Numeral(None, 0, "Digits with several dots are a section or version number.", True)
    return Numeral(None, 0, ODD_GROUPING)


# Number words -----------------------------------------------------------------------------

_UNITS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
UNIT_WORDS: dict[str, int] = {w: i for i, w in enumerate(_UNITS)}
TEN_WORDS: dict[str, int] = {w: 20 + 10 * i for i, w in enumerate(_TENS)}
BIG_WORDS: dict[str, Decimal] = {
    "thousand": THOUSAND,
    "lakh": LAKH,
    "million": MILLION,
    "crore": CRORE,
    "billion": BILLION,
    "trillion": TRILLION,
}

_unit = "|".join(sorted(_UNITS, key=len, reverse=True))
_ten = "|".join(_TENS)
_small = rf"(?:(?:{_ten})(?:[\s-]+(?:{'|'.join(_UNITS[1:10])}))?|{_unit})"
_hundred = rf"(?:(?:{_small}|an?)\s+hundred(?:\s+(?:and\s+)?{_small})?|hundred(?:\s+and\s+{_small})?|{_small})"
_big = rf"(?:(?:thousand|lakh)\s+crore|{'|'.join(BIG_WORDS)})"
BIG_NUMBER = _big
# "one hundred and ten", "two lakh forty thousand", "a million", "hundred crore"
NUMBER_WORDS = re.compile(
    rf"\b(?:{_hundred}|an?(?=\s+{_big}\b))(?:\s+{_big}\b"
    rf"(?:\s+(?:and\s+)?{_hundred}(?:\s+{_big}\b)?){{0,6}})?(?![\w])",
    re.IGNORECASE,
)
SMALL_NUMBER = _small


class WordNumber(NamedTuple):
    value: Decimal
    scale: Decimal
    scale_word: str
    number_end: int  # where the words for the value end and the scale word starts


def read_words(text: str) -> WordNumber:
    """Read a match of NUMBER_WORDS. "five lakh" is 5 with a scale, as "5 lakh" would be;
    "two lakh forty thousand" is one plain number, 240000."""
    words = [(m.group().lower(), m.end()) for m in re.finditer(r"[A-Za-z]+", text)]
    head = [w for w, _ in words]
    scale = Decimal(1)
    while head and head[-1] in BIG_WORDS:
        scale *= BIG_WORDS[head.pop()]
    if head and scale != 1 and not any(w in BIG_WORDS for w in head):
        scale_word = " ".join(w for w, _ in words[len(head) :])
        return WordNumber(_small_value(head), scale, scale_word, words[len(head) - 1][1])
    total = chunk = Decimal(0)
    group: list[str] = []
    for word, _ in words:
        if word not in BIG_WORDS:
            group.append(word)
        elif group:
            total, chunk, group = total + chunk, _small_value(group) * BIG_WORDS[word], []
        else:
            chunk = (chunk or 1) * BIG_WORDS[word]  # "five thousand crore", "lakh crore"
    return WordNumber(total + chunk + _small_value(group), Decimal(1), "", len(text))


def one_number(text: str) -> int:
    """Where the first number in a match of NUMBER_WORDS ends. "Two lakh and three thousand" is one
    number, "two lakh and five crore" are two."""
    below = Decimal(0)
    for m in re.finditer(
        rf"(?P<gap>\s+(?:and\s+)?)?{_hundred}(?:\s+(?P<big>{_big}))?\b", text, re.I
    ):
        scale = Decimal(1)
        for word in (m.group("big") or "").lower().split():
            scale *= BIG_WORDS[word]
        if below and scale >= below:
            return m.start()
        below = scale
    return len(text)


def _small_value(words: list[str]) -> Decimal:
    total = 0
    for word in words:
        if word in UNIT_WORDS:
            total += UNIT_WORDS[word]
        elif word in TEN_WORDS:
            total += TEN_WORDS[word]
        elif word == "hundred":
            total = max(total, 1) * 100
        elif word in ("a", "an"):
            total += 1
    return Decimal(total)


VULGAR_FRACTIONS: dict[str, tuple[int, int]] = {
    "½": (1, 2),
    "⅓": (1, 3),
    "⅔": (2, 3),
    "¼": (1, 4),
    "¾": (3, 4),
    "⅕": (1, 5),
    "⅖": (2, 5),
    "⅗": (3, 5),
    "⅘": (4, 5),
    "⅙": (1, 6),
    "⅚": (5, 6),
    "⅛": (1, 8),
    "⅜": (3, 8),
    "⅝": (5, 8),
    "⅞": (7, 8),
}


# Units named in a table header or a caption, such as "(₹ lakh)" ---------------------------


class HeaderUnit(NamedTuple):
    currency: str = ""
    scale: Decimal = Decimal(1)
    scale_word: str = ""
    unit: Literal["", "percent", "points", "bps"] = ""

    @property
    def empty(self) -> bool:
        return self == HeaderUnit()


_cur = "|".join(sorted((re.escape(c) for c in CURRENCY_SYMBOLS), key=len, reverse=True))
_cur_word = "|".join(sorted(CURRENCY_WORDS, key=len, reverse=True))
_scale = "|".join(sorted((s.replace(" ", r"\s+") for s in SCALE_NAMES), key=len, reverse=True))
_HEADER_MONEY = re.compile(
    rf"(?<![A-Za-z])(?P<cur>{_cur}|{_cur_word})(?P<sep>\.?\s*(?:in\s+)?)(?:(?P<scale>{_scale})\b|['’]?(?P<zeros>000s?)\b)?",
    re.IGNORECASE,
)
_HEADER_SCALE = re.compile(
    rf"\(\s*(?:in\s+)?(?P<scale>{_scale})\s*\)|\b(?:in|figures in)\s+(?P<scale2>thousands?|lakhs?|lacs?|millions?|crores?|billions?)\b"
    rf"|\((?:in\s+)?['’]?(?P<zeros>000s?)\)",
    re.IGNORECASE,
)


def header_unit(text: str) -> HeaderUnit:
    """The unit a header gives to the cells under it: "(₹ lakh)", "USD m", "in crores", "%"."""
    if re.search(r"\bbps\b|\bbasis\s+points?\b", text, re.IGNORECASE):
        return HeaderUnit(unit="bps")
    if re.search(
        r"(?:%|\bpercentage|\bper\s?cent|\bpct)[\s-]*(?:points?|pts?)\b|\bpp\b|\bppts?\b|\bp\.p\.",
        text,
        re.IGNORECASE,
    ):
        return HeaderUnit(unit="points")
    if re.search(r"%|\bper\s?cent\b|\bpct\b|\bpercentage\b", text, re.IGNORECASE):
        return HeaderUnit(unit="percent")
    for m in _HEADER_MONEY.finditer(text):
        word = m.group("cur")
        after = text[m.end("cur") : m.end("cur") + 1]
        # a code or word must stand alone and be written as one: "try" and "re" are also words
        if word[-1].isalpha() and (
            (after.isalnum() and not m.group("zeros"))
            or (len(word) <= 3 and not (word.isupper() or word in ("Rs", "Re")))
        ):
            continue
        scale_word = re.sub(r"\s+", " ", (m.group("scale") or "").lower())
        scale = SCALE_NAMES.get(scale_word, Decimal(1))
        if m.group("zeros"):
            scale, scale_word = THOUSAND, "thousand"
        if scale == 1 and (s := _HEADER_SCALE.search(text)):
            scale, scale_word = _header_scale(s)
        return HeaderUnit(currency_code(word), scale, scale_word)
    if s := _HEADER_SCALE.search(text):
        scale, scale_word = _header_scale(s)
        return HeaderUnit("", scale, scale_word)
    return HeaderUnit()


def _header_scale(match: re.Match[str]) -> tuple[Decimal, str]:
    if match.group("zeros"):
        return THOUSAND, "thousand"
    word = re.sub(r"\s+", " ", (match.group("scale") or match.group("scale2")).lower())
    return SCALE_NAMES[word], word
