"""Finding every number in a report. Code does this, never Claude.

Each block of text (a paragraph, or one table cell) is scanned in passes. A pass claims the
characters it understood, and later passes only look at what is left:

  1. things that contain digits but are not figures: dates, periods, section numbers, ids
  2. claims in words, such as "doubled" or "a third"
  3. numerals, with their sign, currency, scale and unit
  4. number words, such as "twenty-five"
  5. a sweep for any digit nobody claimed, which is listed as not read

So a number is always one of: a figure, a listed non-figure with a reason, or listed as unread.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Callable, Iterator
from decimal import Decimal
from itertools import pairwise
from typing import Literal

from pydantic import BaseModel

from .document import Block, Report, Span
from .numerals import (
    CURRENCY_SYMBOLS,
    CURRENCY_WORDS,
    LAKH,
    MILLION,
    NUMBER_WORDS,
    SCALE_NAMES,
    THOUSAND,
    TRILLION,
    VULGAR_FRACTIONS,
    HeaderUnit,
    NumberStyle,
    currency_code,
    header_unit,
    read_numeral,
    read_words,
)

Unit = Literal["", "percent", "points", "bps", "multiple"]
Hedge = Literal["", "about", "under", "over", "at_most", "at_least"]


class Figure(BaseModel):
    """One number that makes a claim. `value` is as printed: 4.57 for "₹4.57 crore"."""

    id: str = ""
    start: int
    end: int
    text: str  # exactly as in the report, with its sign, currency and unit
    hide: list[Span]  # what is taken out before anything is sent: the digits and the sign
    value: Decimal | None
    problem: str = ""  # why the value could not be read
    decimals: int = 0
    scale: Decimal = Decimal(1)
    scale_word: str = ""
    currency: str = ""
    unit: Unit = ""
    unit_from: Literal["own", "column", "row", "table"] = "own"
    kind: Literal["number", "words", "fraction", "claim"] = "number"
    claim: Literal["", "change", "share", "times"] = ""
    denominator: int = 1  # for a fraction written with digits, such as 9/10
    hedge: Hedge = ""
    hedge_word: str = ""
    range_end: Literal["", "low", "high"] = ""
    range_with: str = ""
    doubts: list[str] = []
    block: int = 0
    sentence: Span = Span(0, 0)
    row: int = -1
    column: int = -1
    row_label: str = ""
    column_header: str = ""

    @property
    def number(self) -> Decimal | None:
        """The value with its scale applied: 45700000 for "₹4.57 crore"."""
        return None if self.value is None else self.value * self.scale


class NotFigure(BaseModel):
    id: str = ""
    start: int
    end: int
    text: str
    reason: str


class Findings(BaseModel):
    figures: list[Figure]
    not_figures: list[NotFigure]
    unread: list[NotFigure]
    notices: list[str] = []

    def by_id(self) -> dict[str, Figure]:
        return {f.id: f for f in self.figures}


# Vocabulary --------------------------------------------------------------------------------

# A full stop can belong to "Aug.", but after "August" it ends the sentence: "in August. 22 orders"
_MONTH = (
    r"(?:(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"MAY)|(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec|JAN|FEB|MAR|APR|JUN|JUL|AUG|SEP|OCT|"
    r"NOV|DEC)\.?)"
)
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_YEAR = r"(?:19|20)\d{2}"
_END = r"(?![\w%]|[.,]\d)"
_DASH = r"[-–—−‐‑]"

_COUNT_NOUNS = (
    "units|customers?|invoices?|orders?|employees|people|persons|items?|stores?|shops|tickets?|"
    "subscribers|users|clients|products?|days|weeks|months|hours|minutes|shipments?|deliveries|"
    "transactions?|accounts?|seats|licen[cs]es|pieces|cases|calls|visits?|visitors|members|staff|"
    "vehicles|cars|tonnes|tons|kg|litres|liters|rooms|beds|patients|students|claims|policies|"
    "suppliers|vendors|branches|outlets|sites|regions|countries|respondents|responses|"
    "complaints|returns|downloads|sessions|leads|deals|contracts|projects|devices|machines|"
    "sales\\s+orders|records|rows|entries|line\\s+items|headcount|new\\b|active|paid|cancelled"
)
_COUNT_NEXT = re.compile(rf"\s+(?:{_COUNT_NOUNS})\b", re.IGNORECASE)
_COUNT_LABEL = re.compile(
    rf"\b(?:{_COUNT_NOUNS}|count|number\s+of|no\.\s+of|#|quantity|qty|volume)\b", re.IGNORECASE
)

# Digits that are not figures. Each pattern may use the named group "n" for the part to list;
# without it the whole match is listed.
_NOT_FIGURES: list[tuple[str, re.Pattern[str]]] = [
    ("part of a web address", re.compile(r"\b(?:https?://|www\.)[^\s<>|)\]]+", re.IGNORECASE)),
    ("part of an e-mail address", re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+\w")),
    ("part of an HTML tag", re.compile(r"</?[A-Za-z][^<>]*>")),
    (
        "part of a file name",
        re.compile(
            r"(?<![\w/])[\w-]+(?:[\w.-]*\w)?\.(?:csv|xlsx?|docx?|pdf|md|txt|json|ya?ml|html?|png|jpe?g|pptx?|zip)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<![\w.,/-]){_YEAR}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])(?:[T ]\d{{2}}:\d{{2}}(?::\d{{2}})?Z?)?(?![\w/-]|[.,]\d)"
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<![\w.,/-])(?:0?[1-9]|[12]\d|3[01])([/.-])(?:0?[1-9]|[12]\d|3[01])\1(?:{_YEAR}|\d{{2}})(?![\w/-]|[.,]\d)"
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<![\w.,%$₹€£-])(?:{_DAY}\s*(?:{_DASH}|to|and|&)\s*)?{_DAY}[\s-]+(?:of\s+)?{_MONTH}"
            rf"(?:[\s,-]+{_YEAR}|[\s-]*['’]\d{{2}}|-\d{{2}})?{_END}"
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<!\w){_MONTH}\s+{_DAY}(?:\s*(?:{_DASH}|to|and|&)\s*{_DAY})?(?:,?\s+{_YEAR}){_END}"
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<!\w){_MONTH}\s+(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?(?:\s*{_DASH}\s*(?:0?[1-9]|[12]\d|3[01]))?"
            rf"(?![\w%]|[.,]\d|\s*(?:%|per\s?cent|lakh|crore|million|billion|thousand|cr\b|bn\b|mn\b|(?:{_COUNT_NOUNS})\b))"
        ),
    ),
    (
        "a month",
        re.compile(rf"(?<!\w){_MONTH}(?:,?\s+{_YEAR}|\s*['’]\d{{2}}|-\d{{2}}|-{_YEAR}){_END}"),
    ),
    (
        "a period",
        re.compile(
            r"(?<![\w.,])(?:Q[1-4]|H[12]|[1-4]Q|[12]H|M(?:0?[1-9]|1[0-2])|W(?:0?[1-9]|[1-4]\d|5[0-3]))"
            rf"(?:[\s,/-]*(?:of\s+)?(?:(?:FY|CY|AY)\s*['’]?(?:{_YEAR}|\d{{2}})(?:\s*[-/–]\s*(?:{_YEAR}|\d{{2}}))?|{_YEAR}(?:[-/–]\d{{2,4}})?|['’]\d{{2}}))?"
            r"(?![\w%]|[.,]\d)",
            re.IGNORECASE,
        ),
    ),
    (
        "a period",
        re.compile(r"(?<![\w.,])(?:[1-4]Q|[12]H|Q[1-4]|H[12])(?:FY)?\d{2}(?![\w%]|[.,]\d)"),
    ),
    (
        "a year",
        re.compile(
            rf"\b(?:FY|CY|AY|F\.Y\.|fiscal(?:\s+year)?|financial\s+year|calendar\s+year)\s*[-'’]?\s*(?:{_YEAR}|\d{{2}})(?:\s*[-/–]\s*(?:{_YEAR}|\d{{2}}))?(?![\w%]|[.,]\d)",
            re.IGNORECASE,
        ),
    ),
    (
        "a year",
        re.compile(rf"(?<![\w.,$₹€£-]){_YEAR}\s*[-/–—]\s*(?:{_YEAR}|\d{{2}})(?![\w%/-]|[.,]\d)"),
    ),
    ("a year", re.compile(r"(?<=\s)['’]\d{2}(?![\w%'’]|[.,]\d)")),
    (
        "a time",
        re.compile(
            r"(?<![\w.,:])(?:\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?m\b\.?)?|\d{1,2}(?:\.\d{2})?\s?(?:am|pm|a\.m\.|p\.m\.))(?![\w:])",
            re.IGNORECASE,
        ),
    ),
    ("the phrase 24/7", re.compile(r"(?<![\w./-])24\s?[/x]\s?7(?:[/x]365)?(?![\w/])")),
    (
        "a phone number",
        re.compile(r"(?<![\w.,])\+\d{1,3}[\s-]?\(?\d{2,5}\)?(?:[\s-]?\d{2,5}){1,4}(?!\w)"),
    ),
    (
        "a reference to a part of the document",
        re.compile(
            r"\b(?:sections?|sec\.|tables?|figures?|fig\.|charts?|exhibits?|pages?|pp\.|p\.|chapters?|"
            r"notes?|appendi(?:x|ces)|annex(?:ure)?s?|clauses?|articles?|items?|steps?|slides?|sheets?|"
            r"footnotes?|schedules?|paragraphs?|paras?\.?|parts?|phases?|version|ver\.|v)\s*(?:no\.?\s*)?"
            r"(?P<n>\d{1,3}(?:\.\d{1,3})*[a-z]?(?:\s*(?:-|–|to|and|&|,|of|/)\s*\d{1,3}(?:\.\d{1,3})*[a-z]?)*)"
            r"(?![\w%]|[.,]\d|\s*(?:%|per\s?cent|lakh|crore|million|billion|thousand|cr\b|bn\b|mn\b|basis|percentage|"
            rf"(?:{_COUNT_NOUNS})\b))",
            re.IGNORECASE,
        ),
    ),
    (
        "a week, month or quarter number",
        re.compile(r"\b(?:quarter|week|month|day|year)\s+(?P<n>\d{1,2})(?![\w%]|[.,/]\d)"),
    ),
    ("an ordinal", re.compile(r"(?<![\w.,-])\d+(?:st|nd|rd|th)\b", re.IGNORECASE)),
    (
        "part of a name or code",
        re.compile(
            r"(?<![\w.])(?=[\w/_-]*\d)[A-Z][A-Za-z0-9]*(?:[-/_][A-Za-z0-9]+)+(?![\w%]|[.,]\d)"
        ),
    ),
    (
        "part of a name or code",
        re.compile(r"(?<![\w.,])\d+(?:[-/]?[A-Z]{1,6}[-/]\w+|-[A-Z])(?!\w)"),
    ),
    (
        "a reference number",
        re.compile(r"(?:#|\bNo\.\s*|\bNos\.\s*|№\s*)(?P<n>\d+)(?![\w%]|[.,]\d)"),
    ),
    (
        "a footnote mark",
        re.compile(r"\[\^[^\]\s]{1,20}\]|(?<=[\w.,;:)%])\[\d{1,3}(?:\s*[,–-]\s*\d{1,3})*\]"),
    ),
    ("a footnote mark or a power", re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉]+")),
    (
        "too vague to recalculate",
        re.compile(
            r"\b(?:tens|dozens|scores|hundreds|thousands|lakhs|millions|crores|billions)\s+of\b(?!\s+(?:rupees|dollars|euros|pounds)\s+in\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "a word, not a count",
        re.compile(
            r"\b(?:no|any|every|each|some|this|that|which|the|another|number|day)[\s-]one\b"
            r"|\bone(?=\s+(?:of\s+(?:the|our|its|their)|another|day|thing|hand|side|way|such|that|would|could|should|can|may|must)\b)"
            r"|\bone(?=[\s-](?:off|offs|time|sided|stop|way)\b)|\bzero[\s-]based\b",
            re.IGNORECASE,
        ),
    ),
    (
        "a phrase, not a figure",
        re.compile(r"\b(?:double|triple|single)[\s-]digits?\b", re.IGNORECASE),
    ),
]
_LIST_NUMBER = re.compile(r"\s*\(?(?P<n>\d{1,3})[.)](?=\s)")
_HEADING_NUMBER = re.compile(r"\s*(?P<n>\d{1,2}(?:\.\d{1,2}){1,4}\.?|\d{1,2}[.)])(?=\s+\S)")
_HEADING_PLAIN = re.compile(r"\s*(?P<n>\d{1,2})(?=\s+[A-Z])")

_CURRENCY_BEFORE = re.compile(
    r"(?:(?<![A-Za-z])(?:(?:US|CA|HK|NZ|A|C|S|R)?\$|(?:Rs|RS|rs|Re)\.?|(?:"
    + "|".join(sorted(c.upper() for c in CURRENCY_SYMBOLS if c.isalpha() and len(c) == 3))
    + r"))|[₹€£¥₩₺₪฿₫₱₦])[\s\u00a0]{0,2}$"
)
_CURRENCY_AFTER = re.compile(
    r"[\s\u00a0]{0,2}(?P<cur>[₹€£¥]|(?:"
    + "|".join(sorted(c.upper() for c in CURRENCY_SYMBOLS if c.isalpha() and len(c) == 3))
    + r")\b|(?i:"
    + "|".join(sorted(CURRENCY_WORDS, key=len, reverse=True))
    + r")\b)(?!\d)"
)
_LONG_SCALES = "|".join(
    sorted((s.replace(" ", r"\s+") for s in SCALE_NAMES if len(s) > 1), key=len, reverse=True)
)
_SCALE_AFTER = re.compile(rf"(?:[\s\u00a0]*|-)(?P<word>{_LONG_SCALES})(?![A-Za-z])", re.IGNORECASE)
_LETTER_SCALE = re.compile(r"[\s\u00a0]?(?P<letter>MM|[kKmMbBLT])(?![A-Za-z0-9])")
_REST_OF_CRORE = re.compile(
    r"[\s,]+(?:and\s+)?(?P<lakh>\d{1,2}(?:\.\d+)?)\s*(?:lakhs?|lacs?)\b", re.IGNORECASE
)
_UNIT_AFTER = re.compile(
    r"[\s\u00a0]*(?:"
    r"(?P<points>(?:%|per\s?cent(?:age)?|percentage)[\s-]*(?:points?|pts?)\b|ppts?\b|pps?\b|p\.p\.)"
    r"|(?P<bps>bps\b|bp\b|basis[\s-]points?\b)"
    r"|(?P<percent>%|percent\b|per\s?cent\b|pct\b)"
    r"|(?P<plain_points>points?\b|pts\b)"
    r"|(?P<multiple>times\b|[x×](?![\w])(?!\s*\d))"
    r")"
    r"|-?(?P<fold>fold)\b|-(?P<points2>percentage[\s-]points?\b)|-(?P<bps2>basis[\s-]points?\b)|-(?P<percent2>per\s?cent\b|percent\b)",
    re.IGNORECASE,
)
_MEASURE = re.compile(
    r"(?:kg|g|mg|km|m|cm|mm|ml|l|t|kwh|mwh|gwh|kw|mw|gw|gb|tb|mb|kb|hrs?|h|mins?|secs?|s|yrs?|sqft|sq|ft|in|"
    r"days?|weeks?|months?|years?|hours?|[a-z]{4,})\b"
)
_BLOB = re.compile(
    r"\d{1,3}(?:[\u00a0\u202f\u2009]\d{3})+(?!\d)(?:[.,]\d+)?|\d+(?:[.,'’]\d+)*|(?<!\d)\.\d+"
)
_FRACTION = re.compile(r"(?<![\w./,-])(\d{1,4})\s?[/⁄]\s?(\d{1,4})(?![\w/]|[.,]\d)")
_VULGAR = re.compile(
    r"(?:(?P<whole>\d+)[\s\u00a0]?)?(?P<glyph>[" + "".join(VULGAR_FRACTIONS) + "])"
)

_HEDGES: list[tuple[Hedge, str]] = [
    (
        "at_most",
        r"up\s+to|at\s+most|no\s+more\s+than|not\s+more\s+than|a\s+maximum\s+of|as\s+much\s+as|as\s+many\s+as|≤",
    ),
    ("at_least", r"at\s+least|no\s+less\s+than|not\s+less\s+than|a\s+minimum\s+of|≥"),
    (
        "under",
        r"nearly|almost|under|less\s+than|fewer\s+than|below|lower\s+than|not\s+quite|short\s+of|<",
    ),
    (
        "over",
        r"over|more\s+than|above|greater\s+than|higher\s+than|in\s+excess\s+of|upwards\s+of|north\s+of|exceeding|>",
    ),
    (
        "about",
        r"about|around|roughly|approximately|approx\.?|circa|c\.|ca\.|some|close\s+to|near|~|≈",
    ),
]
_HEDGE_BEFORE = [
    (kind, re.compile(rf"(?:^|[\s(“\"'])(?P<w>{words})\s*(?:the\s+|an?\s+)?$", re.IGNORECASE))
    for kind, words in _HEDGES
]
# "20% more than the 480 of last year" compares with a known figure. It doesn't soften it.
_COMPARES = re.compile(r"(?:\s+than|^above|^below|^over|^under)$", re.IGNORECASE)
_AFTER_A_NUMBER = re.compile(
    r"(?:\d|%|\bper\s?cent|\bpoints?|\bpp|\bbps|\bhalf|\btwice|\btimes|\b(?:thousand|lakhs?|million|"
    r"crores?|billion|bn|cr|k|m)|\d\s+[a-z]+)\s*$",
    re.IGNORECASE,
)
_WENT_UP_TO = re.compile(
    r"\b(?:went|go|goes|going|gone|rose|risen|rising|moved?|grew|grown|is|was|are|were|came|"
    r"climbed|jumped|edged|crept|inched|back|sales|revenue|costs?)\s+up\s+to\s*$",
    re.IGNORECASE,
)
_HEDGE_AFTER: list[tuple[Hedge, re.Pattern[str]]] = [
    (
        "at_least",
        re.compile(r"\+(?![\d\w])|\s+or\s+(?:more|above|higher)\b|\s+plus\b", re.IGNORECASE),
    ),
    ("at_most", re.compile(r"\s+or\s+(?:less|fewer|under|lower)\b", re.IGNORECASE)),
    ("about", re.compile(r"\s+or\s+(?:so|thereabouts)\b|-(?:odd|ish)\b", re.IGNORECASE)),
]

_CLAIM_CHANGE: dict[str, Decimal] = {
    "doubl": Decimal(2),
    "tripl": Decimal(3),
    "trebl": Decimal(3),
    "quadrupl": Decimal(4),
    "quintupl": Decimal(5),
    "halv": Decimal("0.5"),
}
_CHANGE_WORD = re.compile(
    r"\b(?P<stem>doubl|tripl|trebl|quadrupl|quintupl|halv)(?:ed|ing)\b", re.IGNORECASE
)
_TIMES_WORD = re.compile(
    r"\b(?P<w>twice|thrice|(?:two|three|four|five|six|seven|eight|nine|ten)-?fold)\b"
    r"|\b(?P<d>double|triple|treble|quadruple)\b(?=\s+(?:the|that|those|what|its|our|their|last|Q[1-4])\b|\s*[.,;)]|$)",
    re.IGNORECASE,
)
_TIMES_VALUES = {
    "twice": 2, "thrice": 3, "twofold": 2, "threefold": 3, "fourfold": 4, "fivefold": 5,
    "sixfold": 6, "sevenfold": 7, "eightfold": 8, "ninefold": 9, "tenfold": 10,
    "double": 2, "triple": 3, "treble": 3, "quadruple": 4,
}  # fmt: skip
_AFTER_SHARE = (
    r"(?=\s*(?:[.,;:)!?]|$)|\s+(?:of|less|more|lower|higher|smaller|larger|bigger|fewer|from|in|on|since|"
    r"compared|to|and|or|over|while|as|came|was|were|is|are|went|the|by|against|versus|vs)\b)"
)
_SHARE_WORD = re.compile(
    rf"\b(?P<count>one|two|three|four|five|six|seven|eight|nine|a|an)[\s-]+(?P<part>thirds?|fourths?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?){_AFTER_SHARE}"
    r"|\b(?P<qcount>one|three|a)[\s-]+(?P<quarter>quarters?)(?=\s+of\b(?!\s+(?:growth|decline|the\s+year|a\s+year)))"
    r"|(?<!first )(?<!second )(?<!First )(?<!Second )(?<!last )(?<!latter )(?<!previous )(?<!prior )(?<!this )(?<!each )(?<!next )(?<!either )(?<!other )"
    r"\b(?P<half>(?:one[\s-]|a\s+)?half)\b(?![\s-]+(?:year|yearly|a\s+dozen|way|time|day|hour|term|life|century)\b)(?!-)",
    re.IGNORECASE,
)
_SHARE_PARTS = {
    "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9,
    "tenth": 10, "quarter": 4,
}  # fmt: skip
_SMALL_COUNTS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9,
}  # fmt: skip
_DOZEN = re.compile(r"\b(?P<half>half\s+a\s+)?(?:(?:a|one)\s+)?dozen\b(?!s)", re.IGNORECASE)

_MINUS = "-−–‐‑"
_CHANGE_VERB = re.compile(
    r"\b(?:rose|risen|grew|grown|increased|up|gained|added|climbed|improved|jumped|fell|fallen|"
    r"dropped|decreased|down|declined|lost|slipped|shrank|reduced|cut|widened|narrowed|moved|changed|"
    r"went|from|by)\b[^.;]{0,25}$",
    re.IGNORECASE,
)
_LINKING = re.compile(
    r"(?:^|[|:=\t]|\b(?:was|were|is|are|of|at|to|by|from|and|or|than|reached|totalled|totaled|"
    r"recorded|reported|posted|versus|vs\.?|against))\s*$",
    re.IGNORECASE,
)


# Reading the text ---------------------------------------------------------------------------

_INVISIBLE = {"\u00ad", "\u034f", "\u061c", "\u180e", "\ufeff", "\u2060"}
_EMPHASIS = re.compile(r"[*_`]+|~~")


class _Clean:
    """Text with invisible characters and Markdown emphasis taken out, so that "**4**.57" or a
    number with a zero-width space inside is read as a person would see it. Every position
    can be turned back into a position in the report."""

    def __init__(self, report: Report, span: Span) -> None:
        source = report.text[span.start : span.end]
        drop: set[int] = set()
        for i, ch in enumerate(source):
            if ch in _INVISIBLE or (unicodedata.category(ch) == "Cf"):
                drop.add(i)
        if report.kind == "md":
            for m in _EMPHASIS.finditer(source):
                before, after = source[m.start() - 1 : m.start()], source[m.end() : m.end() + 1]
                if m.start() and before.isdigit() and after.isdigit():
                    continue  # 5*3 is a sum, not emphasis
                if set(m.group()) == {"_"} and before.isalnum() and after.isalnum():
                    continue  # net_amount
                drop.update(range(m.start(), m.end()))
            for m in re.finditer(r"\\(?=[^\w\s])", source):
                drop.add(m.start())
        kept: list[str] = []
        self.position: list[int] = []
        for i, ch in enumerate(source):
            if i in drop:
                continue
            if ch.isdecimal():
                ch = str(unicodedata.decimal(ch))  # full-width and other scripts' digits
            elif ch in "\n\r\t\f\v":
                ch = " "
            kept.append(ch)
            self.position.append(span.start + i)
        self.text = "".join(kept)

    def span(self, start: int, end: int) -> Span:
        return Span(self.position[start], self.position[end - 1] + 1)


class _Scan:
    def __init__(self, report: Report, block: int, span: Span, style: NumberStyle) -> None:
        self.report = report
        self.block = block
        self.style = style
        self.clean = _Clean(report, span)
        self.text = self.clean.text
        self.taken = bytearray(len(self.text))
        self.local: list[tuple[int, int, Figure]] = []
        self.not_figures: list[NotFigure] = []
        self.unread: list[NotFigure] = []

    # bookkeeping

    def free(self, start: int, end: int) -> bool:
        return start < end and not any(self.taken[start:end])

    def take(self, start: int, end: int) -> None:
        self.taken[start:end] = b"\x01" * (end - start)

    def not_figure(self, start: int, end: int, reason: str, unread: bool = False) -> None:
        self.take(start, end)
        span = self.clean.span(start, end)
        item = NotFigure(
            start=span.start,
            end=span.end,
            text=self.report.text[span.start : span.end],
            reason=reason,
        )
        (self.unread if unread else self.not_figures).append(item)

    def figure(self, start: int, end: int, hide: list[tuple[int, int]], **fields: object) -> Figure:
        self.take(start, end)
        span = self.clean.span(start, end)
        item = Figure.model_validate(
            {
                "start": span.start,
                "end": span.end,
                "text": self.report.text[span.start : span.end],
                "hide": sorted(self.clean.span(a, b) for a, b in hide),
                "block": self.block,
                **fields,
            }
        )
        self.local.append((start, end, item))
        return item

    # passes

    def run(self, numbering: re.Pattern[str] | None = None) -> None:
        if numbering and (m := numbering.match(self.text)):
            self.not_figure(m.start("n"), m.end("n"), "numbering")
        for reason, pattern in _NOT_FIGURES:
            for m in pattern.finditer(self.text):
                start, end = m.span("n") if "n" in pattern.groupindex else m.span()
                if not self.free(start, end):
                    continue
                if (
                    reason == "too vague to recalculate"
                    or any(c.isdigit() for c in m.group())
                    or reason.startswith(("a word", "a phrase"))
                ):
                    self.not_figure(start, end, reason)
        self.claims()
        self.fractions()
        for m in _BLOB.finditer(self.text):
            if self.free(m.start(), m.end()):
                self.numeral(m.start(), m.end())
        self.words()
        self.sweep()
        self.local.sort(key=lambda item: item[0])
        self.ranges()

    def claims(self) -> None:
        for m in _CHANGE_WORD.finditer(self.text):
            if self.free(*m.span()):
                value = _CLAIM_CHANGE[m.group("stem").lower()]
                self.claim(m.start(), m.end(), value, "change")
        for m in _TIMES_WORD.finditer(self.text):
            if self.free(*m.span()):
                word = (m.group("w") or m.group("d")).lower().replace("-", "")
                self.claim(m.start(), m.end(), Decimal(_TIMES_VALUES[word]), "times")
        for m in _SHARE_WORD.finditer(self.text):
            if not self.free(*m.span()):
                continue
            doubts: list[str] = []
            if m.group("half"):
                value = Decimal("0.5")
            else:
                part = (m.group("part") or m.group("quarter")).lower().rstrip("s")
                count = _SMALL_COUNTS[(m.group("count") or m.group("qcount")).lower()]
                value = Decimal(count) / Decimal(_SHARE_PARTS[part])
                if m.group("quarter") and count > 1:
                    doubts.append("“Quarters” could also mean periods of three months.")
            self.claim(m.start(), m.end(), value, "share", doubts)
        for m in _DOZEN.finditer(self.text):
            if self.free(*m.span()):
                value = Decimal(6 if m.group("half") else 12)
                start, end = m.span()
                self.figure(
                    start, end, [(start, end)], value=value, kind="words", **self.hedge(start, end)
                )

    def claim(
        self, start: int, end: int, value: Decimal, claim: str, doubts: list[str] | None = None
    ) -> None:
        self.figure(
            start,
            end,
            [(start, end)],
            value=value,
            kind="claim",
            claim=claim,
            doubts=doubts or [],
            **self.hedge(start, end),
        )

    def fractions(self) -> None:
        for m in _VULGAR.finditer(self.text):
            if not self.free(*m.span()):
                continue
            top, bottom = VULGAR_FRACTIONS[m.group("glyph")]
            part = Decimal(top) / Decimal(bottom)
            currency_before = self.currency(m.start())[1]
            end, extra = self.suffix(m.end(), currency_before)
            if m.group("whole"):
                value = Decimal(m.group("whole")) + part
                exponent = part.as_tuple().exponent
                decimals = min(2, -exponent if isinstance(exponent, int) else 2)
                fields: dict[str, object] = {"value": value, "decimals": decimals}
            elif extra.get("unit") or extra.get("scale") or currency_before:
                fields = {"value": part, "decimals": 2}
            else:
                fields = {"value": part, "kind": "claim", "claim": "share"}
            start, currency = self.currency(m.start())
            if currency:
                extra["currency"] = currency
            self.figure(start, end, [m.span()], **fields, **extra, **self.hedge(start, end))
        for m in _FRACTION.finditer(self.text):
            if not self.free(*m.span()):
                continue
            top, bottom = int(m.group(1)), int(m.group(2))
            if bottom < 2 or m.group(1)[0] == "0" or m.group(2)[0] == "0":
                continue
            doubts = []
            if top > bottom:
                doubts.append("This could also be a date or a code.")
            end, extra = self.suffix(m.end(), "")
            self.figure(
                m.start(),
                end,
                [m.span()],
                value=Decimal(top) / Decimal(bottom),
                kind="fraction",
                denominator=bottom,
                doubts=doubts,
                **extra,
                **self.hedge(m.start(), end),
            )

    def currency(self, at: int) -> tuple[int, str]:
        """The currency written just before a position, and where it starts."""
        window = self.text[max(0, at - 8) : at]
        m = _CURRENCY_BEFORE.search(window)
        if not m:
            return at, ""
        start = at - (len(window) - m.start())
        code = currency_code(m.group().strip())
        return (start, code) if code and self.free(start, at) else (at, "")

    def suffix(self, at: int, currency: str) -> tuple[int, dict[str, object]]:
        """The scale, unit and currency written after a numeral."""
        out: dict[str, object] = {}
        doubts: list[str] = []
        end = at
        if m := _SCALE_AFTER.match(self.text, at):
            word = re.sub(r"\s+", " ", m.group("word").lower())
            out |= {"scale": SCALE_NAMES[word], "scale_word": word}
            end = m.end()
        elif m := _LETTER_SCALE.match(self.text, at):
            letter = m.group("letter")
            spaced = m.start("letter") > at
            scale = {
                "k": THOUSAND, "K": THOUSAND, "m": MILLION, "M": MILLION, "MM": MILLION,
                "b": SCALE_NAMES["b"], "B": SCALE_NAMES["b"], "L": LAKH, "T": TRILLION,
            }[letter]  # fmt: skip
            rupees = currency in ("INR", "Rs")
            if (currency and (letter != "L" or rupees)) or (not spaced and letter in "kKM"):
                out |= {"scale": scale, "scale_word": letter}
                end = m.end()
            elif not spaced and letter == "m":
                out |= {"scale": scale, "scale_word": letter}
                doubts.append("“m” was read as million. It could also mean metres or minutes.")
                end = m.end()
        if end == at:
            if m := _UNIT_AFTER.match(self.text, at):
                name = m.lastgroup or ""
                if name.startswith("points"):
                    out["unit"] = "points"
                elif name.startswith("bps"):
                    out["unit"] = "bps"
                elif name.startswith("percent"):
                    out["unit"] = "percent"
                elif name == "plain_points":
                    out["unit"] = "points"
                    doubts.append("“Points” was read as percentage points.")
                else:
                    out["unit"] = "multiple"
                end = m.end()
        if not currency and "unit" not in out and (m := _CURRENCY_AFTER.match(self.text, end)):
            out["currency"] = currency_code(m.group("cur"))
            end = m.end()
        if (currency or "currency" in out) and self.text.startswith("/-", end):
            end += 2  # ₹45,000/-
        if doubts:
            out["doubts"] = doubts
        return end, out

    def hedge(self, start: int, end: int) -> dict[str, object]:
        before = self.text[max(0, start - 30) : start]
        for kind, pattern in _HEDGE_BEFORE:
            if m := pattern.search(before):
                if m.group("w").lower().startswith("up") and _WENT_UP_TO.search(before):
                    continue
                if _COMPARES.search(m.group("w")) and (
                    re.search(r"\sthe\s+$", before, re.IGNORECASE)
                    or _AFTER_A_NUMBER.search(before[: m.start("w")])
                ):
                    return {}
                return {"hedge": kind, "hedge_word": m.group("w")}
        for kind, pattern in _HEDGE_AFTER:
            if m := pattern.match(self.text, end):
                return {"hedge": kind, "hedge_word": m.group().strip()}
        return {}

    def numeral(self, a: int, b: int) -> None:
        text = self.text
        digits = text[a:b]
        if re.fullmatch(rf"{_YEAR}(?:,{_YEAR})+", digits):
            for i in range(a, b, 5):
                self.not_figure(i, i + 4, "a year")
            return
        hide = [(a, b)]
        start = a
        negative = False
        if start and text[start - 1] in _MINUS and self.currency(start - 1)[1]:
            start -= 1
            negative = True
            hide.append((start, start + 1))
        start, currency = self.currency(start)
        before = text[start - 1 : start]
        signed = before != "" and before in _MINUS + "+" and self.sign_belongs(start - 1)
        if signed:
            start -= 1
            negative = before != "+"
            hide.append((start, start + 1))
        bracketed = text[start - 1 : start] == "(" and text[b : b + 1] == ")"
        end, extra = self.suffix(b + 1 if bracketed and text[b + 1 : b + 2] == "%" else b, currency)
        currency = str(extra.pop("currency", currency))
        doubts = list(extra.pop("doubts", []))  # type: ignore[call-overload]
        plain = not currency and not extra and not signed and not negative

        # digits inside a word or a code
        left, right = text[start - 1 : start], text[end : end + 1]
        if plain and left and (left.isalpha() or left == "_"):
            self.not_figure(a, b, "part of a name or code")
            return
        if right and (right.isalpha() or right == "_") and end == b and not _MEASURE.match(text, b):
            self.not_figure(a, b, "part of a name or code")
            return
        read = read_numeral(digits, self.style)
        if read.code and plain:
            self.not_figure(a, b, "a code" if digits[0] == "0" else "a section or version number")
            return
        if plain and re.fullmatch(_YEAR, digits):
            if not _COUNT_NEXT.match(text, end):
                self.not_figure(a, b, "a year")
                return
            doubts.append("This could also be a year.")
        value, decimals = read.value, read.decimals

        # ₹4 crore 56 lakh is one amount
        if value is not None and extra.get("scale_word") in ("crore", "crores", "cr"):
            if m := _REST_OF_CRORE.match(text, end):
                rest = Decimal(m.group("lakh"))
                exponent = rest.as_tuple().exponent
                value = value * 100 + rest
                decimals = max(0, -exponent) if isinstance(exponent, int) else 0
                extra |= {"scale": LAKH, "scale_word": "lakh"}
                end = m.end()
                hide = [(x, y) for x, y in hide if x != a] + [(a, end)]

        # brackets and a trailing minus, as accountants write negatives
        if text[start - 1 : start] == "(" and text[end : end + 1] == ")":
            belongs = _LINKING.search(text[: start - 1]) is not None
            if belongs and not negative:
                negative = True
                hide += [(start - 1, start), (end, end + 1)]
                start, end = start - 1, end + 1
        elif bracketed and end > b:  # (5.8)%
            negative = True
            hide += [(start - 1, start), (b, b + 1)]
            start -= 1
        elif text[end:].strip() in ("-", "−") and not text[:start].strip():
            at = end + len(text[end:]) - len(text[end:].lstrip())
            negative = True
            hide.append((at, at + 1))
            end = at + 1
        if value is not None and negative:
            value = -value
        self.figure(
            start,
            end,
            hide,
            value=value,
            problem=read.problem,
            decimals=decimals,
            currency=currency,
            doubts=doubts,
            **extra,
            **self.hedge(start, end),
        )

    def sign_belongs(self, at: int) -> bool:
        """A minus belongs to the number only when nothing it could join stands before it."""
        before = self.text[:at].rstrip()
        gap = at - len(before)
        if not before:
            return True
        if gap == 0:
            return before[-1] in "(|:=/,[“\"'"
        return not (before[-1].isdigit() and self.text[at] in "-–")

    def words(self) -> None:
        for m in NUMBER_WORDS.finditer(self.text):
            if not self.free(*m.span()):
                continue
            word = read_words(m.group())
            if m.group().lower() in ("a", "an"):
                continue
            hide_end = m.start() + word.number_end
            fields: dict[str, object] = {}
            if word.scale != 1:
                fields = {"scale": word.scale, "scale_word": word.scale_word}
            currency = ""
            end = m.end()
            if after := _CURRENCY_AFTER.match(self.text, end):
                currency = currency_code(after.group("cur"))
                end = after.end()
            elif word.scale == 1:
                end, fields = self.suffix(end, "")
                currency = str(fields.pop("currency", ""))
            self.figure(
                m.start(),
                end,
                [(m.start(), hide_end)],
                value=word.value,
                kind="words",
                currency=currency,
                **fields,
                **self.hedge(m.start(), end),
            )

    def sweep(self) -> None:
        i = 0
        while i < len(self.text):
            if self.text[i].isnumeric() and not self.taken[i]:
                j = i
                while j < len(self.text) and self.text[j].isnumeric() and not self.taken[j]:
                    j += 1
                self.not_figure(i, j, "characters that stand for a number", unread=True)
                i = j
            else:
                i += 1

    def ranges(self) -> None:
        # from the end, so that in "18, 19 and 20%" the unit gets to the first number too
        for i in range(len(self.local) - 2, -1, -1):
            (a_start, a_end, low), (b_start, b_end, high) = self.local[i], self.local[i + 1]
            gap = self.text[a_end:b_start]
            before = self.text[:a_start]
            word = gap.strip().lower()
            if low.range_end or low.kind == "claim" or high.kind in ("claim", "fraction"):
                continue
            if low.value is None or high.value is None or low.value < 0 or high.value < 0:
                continue
            if low.currency and high.unit:
                continue  # "£52,041, 12% better": an amount of money can't be a percentage too
            dash = re.fullmatch(rf"\s?{_DASH}\s?", gap) is not None
            between = word == "and" and re.search(r"\bbetween\s+$", before, re.IGNORECASE)
            same_unit = (
                (low.currency == high.currency or not low.currency or not high.currency)
                and low.unit in ("", high.unit)
                and (low.scale == 1 or low.scale == high.scale)
            )
            bare = low.unit == "" and low.scale == 1 and not low.scale_word
            lends = high.unit != "" or high.scale != 1
            is_from = re.search(r"\bfrom\s+$", before, re.IGNORECASE) is not None
            to = (
                word in ("to", "or")
                and not is_from
                and (bare or low.unit == high.unit)
                and not (_CHANGE_VERB.search(before) and (low.currency or low.unit or not lends))
            )
            if same_unit and (dash or between or to):
                shared = high.scale if bare else low.scale
                if low.value * shared <= high.value * high.scale:
                    self.share(low, high)
                    low.range_end, high.range_end = "low", "high"
                    continue
            if word == "," and not self.goes_on(i + 1, b_end):
                continue  # two numbers with a comma between them are no list
            if bare and lends and same_unit and word in ("to", "and", "or", ","):
                ratio = high.value / low.value if low.value else Decimal(0)
                if Decimal("0.02") < ratio < 50:
                    self.share(low, high)
                    if not is_from:
                        low.doubts.append(
                            "Its unit was taken from the next number in the sentence."
                        )

    def goes_on(self, last: int, end: int) -> bool:
        """Whether a list has another number after this one: "18, 19 and 20%"."""
        if last + 1 >= len(self.local):
            return False
        gap = self.text[end : self.local[last + 1][0]].strip().lower()
        return gap in (",", "and", "or", ", and", ", or")

    def share(self, low: Figure, high: Figure) -> None:
        if low.scale == 1 and not low.scale_word:
            low.scale, low.scale_word = high.scale, high.scale_word
        if not low.unit:
            low.unit = high.unit
        if not low.currency:
            low.currency = high.currency
        elif not high.currency:
            high.currency = low.currency


# Putting it together ------------------------------------------------------------------------

_ABBREVIATION = re.compile(
    r"(?:\b(?:Rs|cr|crs|approx|No|Nos|vs|e\.g|i\.e|etc|Mr|Mrs|Ms|Dr|Inc|Ltd|Co|Corp|Pvt|St|Fig|Sec|pp|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec|c|ca|a\.m|p\.m)|\b[A-Z])\.$",
    re.IGNORECASE,
)


def sentences(text: str, start: int, end: int) -> Iterator[Span]:
    """Split a block into sentences. A dot inside a number or after "Rs" does not end one."""
    at = start
    for m in re.finditer(r"[.!?]+[\"'”’)\]*_]*(?=\s)|\n(?=\s*[-*•]\s)", text[start:end]):
        stop = start + m.end()
        piece = text[at:stop]
        following = text[stop:end].lstrip()
        if _ABBREVIATION.search(piece) and following[:1].islower() | following[:1].isdigit():
            continue
        if _ABBREVIATION.search(piece) and re.search(r"\b(?:Rs|No|Nos|vs|e\.g|i\.e)\.$", piece):
            continue
        yield Span(at, stop)
        at = stop + len(text[stop:end]) - len(text[stop:end].lstrip())
    if at < end:
        yield Span(at, end)


def find_numbers(report: Report, style: NumberStyle = "western") -> Findings:
    figures: list[Figure] = []
    not_figures: list[NotFigure] = []
    unread: list[NotFigure] = []
    covered = 0
    last_heading = 0

    def collect(scan: _Scan) -> list[Figure]:
        not_figures.extend(scan.not_figures)
        unread.extend(scan.unread)
        found = [f for _, _, f in scan.local]
        figures.extend(found)
        return found

    for index, block in enumerate(report.blocks):
        # text between blocks, such as Markdown rules, should hold no digits; check anyway
        if covered < block.start:
            scan = _Scan(report, index, Span(covered, block.start), style)
            scan.run()
            collect(scan)
        covered = max(covered, block.end)
        if block.kind == "table":
            _table(report, index, block, style, collect)
            continue
        numbering: re.Pattern[str] | None = None
        body = report.text[block.start : block.end].lstrip("# ")
        if block.where.endswith("page number"):
            scan = _Scan(report, index, Span(block.start, block.end), style)
            for m in re.finditer(r"\d+", scan.text):
                scan.not_figure(m.start(), m.end(), "a page number")
            collect(scan)
            continue
        if block.kind == "heading":
            plain = _HEADING_PLAIN.match(body)
            if _HEADING_NUMBER.match(body):
                numbering = _HEADING_NUMBER
            elif plain and int(plain.group("n")) == last_heading + 1:
                numbering = _HEADING_PLAIN
            if numbering and (leading := re.match(r"\s*(\d{1,2})", body)):
                last_heading = int(leading.group(1))
        elif _LIST_NUMBER.match(body):
            numbering = _LIST_NUMBER
        lead = block.end - block.start - len(body)
        scan = _Scan(report, index, Span(block.start + lead, block.end), style)
        scan.run(numbering)
        found = collect(scan)
        if found:
            spans = list(sentences(report.text, block.start, block.end))
            starts = [s.start for s in spans]
            for f in found:
                f.sentence = spans[max(0, bisect_right(starts, f.start) - 1)]
    if covered < len(report.text):
        scan = _Scan(report, max(0, len(report.blocks) - 1), Span(covered, len(report.text)), style)
        scan.run()
        collect(scan)

    figures.sort(key=lambda f: f.start)
    for i, f in enumerate(figures, 1):
        f.id = f"n{i}"
        if f.sentence == Span(0, 0):
            f.sentence = Span(f.start, f.end)
    for first, second in pairwise(figures):
        if first.range_end == "low" and second.range_end == "high":
            first.range_with, second.range_with = second.id, first.id
    not_figures.sort(key=lambda x: x.start)
    for i, x in enumerate(not_figures, 1):
        x.id = f"x{i}"
    unread.sort(key=lambda x: x.start)
    for i, x in enumerate(unread, 1):
        x.id = f"u{i}"
    notices = []
    if european := [f for f in figures if "European" in f.problem]:
        notices.append(
            f"{len(european)} number{'s look' if len(european) > 1 else ' looks'} like the "
            f"European style, such as {european[0].text!r}. Set the number style to European "
            "if that is how the report is written."
        )
    return Findings(figures=figures, not_figures=not_figures, unread=unread, notices=notices)


_NUMBERING_HEADER = re.compile(r"\s*(?:#|no\.?|s\.?\s?no\.?|sr\.?(?:\s?no\.?)?|rank)\s*", re.I)


def _caption_unit(report: Report, index: int) -> HeaderUnit:
    """The unit named in the line or two above a table: "All figures in ₹ crore"."""
    for block in reversed(report.blocks[max(0, index - 2) : index]):
        if block.kind == "table":
            break
        text = report.part(block)
        brackets = re.findall(r"\([^()]*\)", text)
        if m := re.search(r"\b(?:all\s+)?(?:figures|amounts|values|numbers)\b[^.]*", text, re.I):
            brackets.append(m.group())
        if len(text) < 40:
            brackets.append(text)
        for piece in brackets:
            if re.search(r"\d", re.sub(r"['’]?000s?", "", piece)):
                continue
            if not (unit := header_unit(piece)).empty and (unit.currency or unit.scale != 1):
                return unit
    return HeaderUnit()


def _table(
    report: Report,
    index: int,
    block: Block,
    style: NumberStyle,
    collect: Callable[[_Scan], list[Figure]],
) -> None:
    rows = block.rows
    text = report.text
    header = [text[c.start : c.end] for c in rows[0]]
    columns = [header_unit(h) for h in header]
    corner = columns[0] if columns else HeaderUnit()
    caption = _caption_unit(report, index)
    numbered = bool(header) and _NUMBERING_HEADER.fullmatch(header[0]) is not None
    for r, row in enumerate(rows):
        label_column = 1 if numbered and len(row) > 1 else 0
        label = text[row[label_column].start : row[label_column].end] if row else ""
        for c, cell in enumerate(row):
            if cell.start == cell.end:
                continue
            scan = _Scan(report, index, cell, style)
            column_header = header[c] if c < len(header) else ""
            if numbered and c == 0 and r and scan.text.strip().rstrip(".").isdigit():
                at = len(scan.text) - len(scan.text.lstrip())
                scan.not_figure(at, at + len(scan.text.strip().rstrip(".")), "numbering")
            scan.run()
            for f in collect(scan):
                f.sentence = Span(row[0].start, row[-1].end)
                f.row, f.column, f.row_label = r, c, " ".join(label.split())
                f.column_header = " ".join(column_header.split())
                if r == 0:
                    continue
                own = (c < len(columns) and columns[c]) or HeaderUnit()
                _inherit(f, own, header_unit(label), corner, caption)


def _inherit(
    f: Figure, column: HeaderUnit, row: HeaderUnit, corner: HeaderUnit, caption: HeaderUnit
) -> None:
    """Give a cell the unit its headers name, unless the cell has a unit of its own."""
    if f.unit or f.scale != 1 or f.kind == "claim":
        return
    sources: list[tuple[Literal["column", "row", "table"], HeaderUnit]] = []
    if f.column > 0:
        sources += [("column", column), ("row", row)]
        # "Units sold" under a table headed "(₹ lakh)" is a count, not an amount
        counted = _COUNT_LABEL.search(f.row_label) or _COUNT_LABEL.search(f.column_header)
        if not counted:
            sources += [("table", corner), ("table", caption)]
    for source, unit in sources:
        if unit.empty:
            continue
        if f.currency and (unit.unit or (not unit.currency and unit.scale == 1)):
            continue
        f.unit_from = source
        f.scale, f.scale_word = unit.scale, unit.scale_word
        f.currency = f.currency or unit.currency
        f.unit = unit.unit
        return


def pieces(report: Report, findings: Findings) -> list[str]:
    """The report cut at every listed number. Joined, it is the original text again."""
    marks = sorted(
        (x.start, x.end)
        for group in (findings.figures, findings.not_figures, findings.unread)
        for x in group
    )
    out: list[str] = []
    at = 0
    for start, end in marks:
        if start < at:
            raise AssertionError("two listed numbers overlap")
        out += [report.text[at:start], report.text[start:end]]
        at = end
    return [*out, report.text[at:]]
