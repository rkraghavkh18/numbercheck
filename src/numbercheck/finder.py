"""Finding every number in a report. Code does this, never Claude.

Each block of text (a paragraph, or one table cell) is scanned in passes. A pass claims the
characters it understood, and later passes only look at what is left:

  1. things that contain digits but are not figures: dates, periods, section numbers, ids
  2. claims in words, such as "doubled" or "a third"
  3. numerals, with their sign, currency, scale and unit
  4. number words, such as "twenty-five"
  5. a sweep for any digit or word such as "crores" nobody claimed, which is listed as not read

So a number is always one of: a figure, a listed non-figure with a reason, or listed as unread.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Iterator
from decimal import Decimal
from itertools import pairwise
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel

from .document import Block, Report, Span
from .hedges import Hedge, soften
from .numerals import (
    BIG_NUMBER,
    CURRENCY_SYMBOLS,
    CURRENCY_WORDS,
    LAKH,
    MILLION,
    NUMBER_WORDS,
    SCALE_NAMES,
    SMALL_NUMBER,
    THOUSAND,
    TRILLION,
    VULGAR_FRACTIONS,
    HeaderUnit,
    NumberStyle,
    WordNumber,
    currency_code,
    header_unit,
    one_number,
    read_numeral,
    read_words,
)
from .seen import SeenText
from .years import COUNT_LABEL, COUNT_NOUNS, MONTH, YEAR, counts, is_year, named_years

Unit = Literal["", "percent", "points", "bps", "multiple"]


class Figure(BaseModel):
    """One number that makes a claim. `value` is as printed: 4.57 for "₹4.57 crore"."""

    id: str = ""
    start: int
    end: int
    text: str  # exactly as in the report, with its sign, currency and unit
    plain: str = ""  # where `text` isn't one numeral with a minus or brackets: as if it were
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
    hedge_unsure: bool = False  # the word may also do something else, as in "above ₹3 crore in Q1"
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

_DAY = r"(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?"
_END = r"(?![\w%]|[.,]\d)"
_DASH = r"[-–—−‐‑]"
_UNIT_NEXT = (
    r"\s*(?:%|per\s?cent|lakh|crore|million|billion|thousand|cr\b|bn\b|mn\b|basis|percentage)"
)
_VAGUE = "dozens|hundreds|thousands|lakhs|millions|crores|billions"
_PARTS = (  # of a document, in the singular and in the plural
    r"section|sec\.|table|figure|fig\.|chart|exhibit|page|p\.|chapter|note|appendix|annex(?:ure)?|clause|"
    r"article|item|step|slide|sheet|footnote|schedule|paragraph|para\.?|part|phase|version|ver\.|v\.?(?=\d)",
    r"sections|tables|figures|charts|exhibits|pages|pp\.|chapters|notes|appendices|annex(?:ure)?s|clauses|"
    r"articles|items|steps|slides|sheets|footnotes|schedules|paragraphs|paras|parts|phases",
)
_PART_NUMBER = r"\d{1,3}(?:\.\d{1,3})*[a-z]?"

# Digits that are not figures. Each pattern may use the named group "n" for the part to list;
# without it the whole match is listed. "y" is a year at the end, which may be an amount instead.
_NOT_FIGURES: list[tuple[str, re.Pattern[str]]] = [
    ("part of a web address", re.compile(r"\b(?:https?://|www\.)[^\s<>|)\]]+", re.IGNORECASE)),
    (
        "part of an e-mail address",
        re.compile(r"(?<![\w.+-])[\w.+-]{1,100}@[\w-]{1,100}\.[\w.-]{1,100}(?<=\w)"),
    ),
    ("part of an HTML tag", re.compile(r"</?[A-Za-z][^<>]*>")),
    (
        "part of a file name",
        re.compile(
            r"(?<![\w./\\-])[\w./\\-]{1,150}\.(?:csv|xlsx?|docx?|pdf|md|txt|json|ya?ml|html?|png|jpe?g|pptx?|zip)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<![\w.,/-]){YEAR}[-/.](?:0?[1-9]|1[0-2])[-/.](?:0?[1-9]|[12]\d|3[01])(?:[T ]\d{{2}}:\d{{2}}(?::\d{{2}})?Z?)?(?![\w/-]|[.,]\d)"
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<![\w.,/-])(?:0?[1-9]|[12]\d|3[01])([/.-])(?:0?[1-9]|[12]\d|3[01])\1(?:{YEAR}|\d{{2}})(?![\w/-]|[.,]\d)"
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<![\w.,%$₹€£-])(?:{_DAY}\s*(?:{_DASH}|to|and|&)\s*)?{_DAY}[\s-]+(?:of\s+)?{MONTH}"
            rf"(?:[\s,-]+(?P<dated>{YEAR})|[\s-]*['’]\d{{2}}|-\d{{2}})?{_END}"
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<!\w){MONTH}\s+{_DAY}(?:\s*(?:{_DASH}|to|and|&)\s*{_DAY})?(?:,?\s+(?P<y>{YEAR})){_END}"
        ),
    ),
    (
        "a date",
        re.compile(
            rf"(?<!\w){MONTH}\s+(?P<day>{_DAY})(?:\s*{_DASH}\s*{_DAY})?(?![\w%]|[.,]\d|{_UNIT_NEXT})"
        ),
    ),
    (
        "a month",
        re.compile(rf"(?<!\w){MONTH}(?:,?\s+(?P<y>{YEAR})|\s*['’]\d{{2}}|-\d{{2}}|-{YEAR}){_END}"),
    ),
    (
        "a period",
        re.compile(
            r"(?<![\w.,])(?:Q[1-4]|H[12]|[1-4]Q|[12]H|M(?:0?[1-9]|1[0-2])|W(?:0?[1-9]|[1-4]\d|5[0-3]))"
            rf"(?:[\s,/-]*(?:of\s+)?(?:(?:FY|CY|AY)\s*['’]?(?:(?P<fy>{YEAR})|(?P<short>\d{{2}}))|(?P<y>{YEAR})|['’]\d{{2}}))?"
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
            rf"\b(?:(?:FY|CY|AY|F\.Y\.)\s*[-'’]?\s*(?:(?P<fy>{YEAR})|(?P<short>\d{{2}}))"
            rf"|(?:fiscal(?:\s+year)?|(?:financial|calendar)\s+year)\s*(?:[-'’]?\s*(?P<y>{YEAR})"
            r"|['’]\d{2}|(?P<words>\d{2})))(?![\w%]|[.,]\d)",
            re.IGNORECASE,
        ),
    ),
    (
        "a year",
        re.compile(rf"(?<![\w.,$₹€£-])(?P<y>{YEAR})(?=\s*[-/–—]\s*\d)"),
    ),
    ("a year", re.compile(r"(?<=\s)['’]\d{2}(?![\w%'’]|[.,]\d)")),
    (
        "a time",
        re.compile(
            r"(?<![\w.,:])(?:(?:[01]?\d|2[0-4]):[0-5]\d(?::[0-5]\d)?(?:\s*[ap]\.?m\b\.?)?|(?:0?\d|1[0-2])(?:\.\d{2})?\s?(?:am|pm|a\.m\.|p\.m\.))(?![\w:])",
            re.IGNORECASE,
        ),
    ),
    ("the phrase 24/7", re.compile(r"(?<![\w./-])24\s?[/x]\s?7(?:[/x]365)?(?![\w/])")),
    (
        # eight digits or more, or without any space ten: "+15000" is a change
        "a phone number",
        re.compile(
            r"(?<![\w.,])\+(?=(?:\d[\s()-]{0,2}){8})(?=\d{10}|\d+[\s()-])"
            r"\d{1,3}[\s-]?\(?\d{2,5}\)?(?:[\s-]?\d{2,5}){1,4}(?!\w)"
        ),
    ),
    (
        "a reference to a part of the document",
        re.compile(
            rf"\b(?:(?:{_PARTS[0]})|(?P<plural>{_PARTS[1]}))\s*(?:no\.?\s*)?(?P<n>{_PART_NUMBER})"
            rf"(?![\w%]|[.,]\d|{_UNIT_NEXT}|\s*(?:{COUNT_NOUNS})\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "a week, month or quarter number",
        re.compile(
            r"(?<!last )(?<!next )(?<!this )(?<!that )(?<!the )(?<!each )(?<!every )(?<!per )(?<!past )"
            r"(?<!previous )(?<!prior )(?<!current )(?<!same )(?<!a )(?<!one )(?<!fiscal )(?<!financial )(?<!calendar )(?<!whole )(?<!full )"
            r"\b(?:quarter(?=\s+[1-4]\b)|week(?=\s+[1-5]?\d\b)|month(?=\s+(?:0?[1-9]|1[0-2])\b)|day|year)"
            r"\s+(?P<n>\d{1,2})(?![\w%]|[.,/]\d)",
            re.IGNORECASE,
        ),
    ),
    ("an ordinal", re.compile(r"(?<![\w.,-])\d+(?:st|nd|rd|th)\b", re.IGNORECASE)),
    (
        "part of a name or code",
        re.compile(
            r"(?<![\w.])(?=[\w/-]{0,80}\d)[A-Z][A-Za-z0-9]{0,40}(?:[-/_][A-Za-z0-9]{1,40}){1,20}"
            rf"(?![\w%]|[.,]\d|(?i:{_UNIT_NEXT}))"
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
            rf"\b(?:tens|scores|{_VAGUE})\s+of\b(?!\s+(?:rupees|dollars|euros|pounds)\s+in\b)(?:\s+(?:{_VAGUE})\b(?:\s+of\b)?)*"
            r"|\b(?:(?:a\s+)?few|several|many|(?:a\s+)?couple\s+of)\s+(?:hundred|thousand|lakh|million|crore|billion|dozen)s?\b",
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
    (
        "a word for three months",
        re.compile(
            r"\b(?P<b>(?:once|twice|times|every|in|within|after)\s+)?(?P<n>a\s+quarter)\b"
            r"(?(b)(?!\s+of\b)|(?=\s+(?:ago|earlier|later|before|after|long|end|of\s+(?:growth|decline|the\s+year|a\s+year))\b))",
            re.IGNORECASE,
        ),
    ),
]
_MORE_PARTS = re.compile(
    rf"(?P<join>\s*(?:,\s*(?:and\s+)?|\band\b|&|\bto\b|\bor\b|{_DASH}|\bof\b|/)\s*)(?P<n>{_PART_NUMBER}){_END}",
    re.IGNORECASE,
)
_SECOND_YEAR = re.compile(rf"(?P<join>\s*[-/–—]\s*)(?P<y>{YEAR}|\d{{2}})(?![\w%/-]|[.,]\d)")
_DATE_BEFORE = re.compile(
    r"\b(?:on|by|until|till|since|from|to|after|before|dated|through|and|between|ended|ending|of)\s+$|[-–(]\s*$",
    re.IGNORECASE,
)
_LIST_NUMBER = re.compile(r"\s*\(?(?P<n>\d{1,3})[.)](?=\s)")
_HEADING_NUMBER = re.compile(r"\s*(?P<n>\d{1,2}(?:\.\d{1,2}){1,4}\.?|\d{1,2}[.)])(?=\s+\S)")
_HEADING_PLAIN = re.compile(r"\s*(?P<n>\d{1,2})(?=\s+[A-Z])")
_LOWER_NEXT = re.compile(r"\s+(?:[a-z]|%)")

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
# ₹4 crore 56 lakh is one amount. With "and" or a comma it may be two.
_REST = re.compile(
    r"(?P<join>\s+|\s*,\s*|\s+and\s+)(?P<rest>\d{1,3}(?:\.\d+)?)\s*(?P<word>lakhs?|lacs?|thousand)\b",
    re.IGNORECASE,
)
_MORE_OR_LESS = re.compile(
    r"\s+(?:less|more|lower|higher|below|above|over|under|short|better|worse)\b", re.I
)
_UNIT_AFTER = re.compile(
    r"[\s\u00a0]*(?:"
    r"(?P<points>(?:%|per\s?cent(?:age)?|percentage)[\s-]*(?:points?|pts?)\b|ppts?\b|pps?\b|p\.p\.)"
    r"|(?P<bps>bps\b|bp\b|basis[\s-]points?\b)"
    r"|(?P<percent>%|percent\b|per\s?cent\b|pct\b)"
    r"|(?P<plain_points>points?\b|pts\b)"
    r"|(?P<multiple>times\b|[x×](?![\w])(?!\s*\d|-\w))"
    r")"
    r"|-?(?P<fold>fold)\b|-(?P<points2>percentage[\s-]points?\b)|-(?P<bps2>basis[\s-]points?\b)|-(?P<percent2>per\s?cent\b|percent\b)",
    re.IGNORECASE,
)
_MEASURE = re.compile(
    r"(?:kg|g|mg|km|m|cm|mm|ml|l|t|kwh|mwh|gwh|kw|mw|gw|gb|tb|mb|kb|hrs?|h|mins?|secs?|s|yrs?|sqft|sq|ft|in|"
    r"days?|weeks?|months?|years?|hours?|[a-z]{4,})\b"
)
_BLOB = re.compile(
    r"\d{1,3}(?:[\u00a0\u202f\u2009]\d{3})+(?!\d)(?:[.,]\d+)?|\d+(?:[.,'’]\d+)*|(?<![\w.])\.\d+"
)
_FRACTION = re.compile(r"(?<![\w./,-])(\d{1,4})\s?[/⁄]\s?(\d{1,4})(?![\w/]|[.,]\d)")
_RATIO = re.compile(
    r"(?<![\w.,:/])(?P<a>\d{1,3}(?:\.\d{1,2})?)\s?:\s?(?P<b>\d{1,3}(?:\.\d{1,2})?)(?:\s?:\s?(?P<c>\d{1,3}(?:\.\d{1,2})?))?"
    r"(?![\w:%]|[.,]\d)"
)
_RATIO_WORD = re.compile(
    r"\b(?:ratio|split|mix|proportion|share|divided|odds)\b[^.;]*$", re.IGNORECASE
)
_VULGAR = re.compile(
    r"(?:(?<!\d)(?P<whole>\d{1,9})[\s\u00a0]?)?(?P<glyph>[" + "".join(VULGAR_FRACTIONS) + "])"
)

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
# "a quarter" is a share here, and could be three months anywhere else
_SHARE_BEFORE = re.compile(
    r"\b(?:by|over|under|about|around|nearly|almost|roughly|approximately|than|only|just|least|most|to|"
    r"account(?:s|ed|ing)?\s+for|ma[dk]es?\s+up|represent(?:s|ed|ing)?|contribut(?:es?|ed|ing))\s+$"
    r"|(?:^|[.!?;:])\s*$",
    re.IGNORECASE,
)
_SHARE_WORD = re.compile(
    rf"\b(?P<count>one|two|three|four|five|six|seven|eight|nine|a|an)[\s-]+(?P<part>thirds?|fourths?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?){_AFTER_SHARE}"
    r"|\b(?P<qcount>one|three|a)[\s-]+(?P<quarter>quarters?)(?=\s+of\b(?!\s+(?:growth|decline|the\s+year|a\s+year)))"
    r"|\b(?P<alone>a\s+quarter|(?:one|three)-quarters?)\b(?!\s+of\b)"
    r"|\b(?P<three>three\s+quarters)(?=\s*[.,;)]|\s+(?:came|went|was|were|from)\b)"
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
_SHARES = {"half": Decimal("0.5"), "quarter": Decimal("0.25"), "three": Decimal("0.75")}
# "half a million", "a quarter of a crore"
_PART_OF_BIG = re.compile(
    r"(?<!first )(?<!second )(?<!last )(?<!this )(?<!next )(?<!other )"
    r"\b(?P<share>(?:(?:one|a)[\s-]+)?(?P<half>half)(?:[\s-]an?)?"
    r"|(?:(?:one|a|(?P<three>three))[\s-]+)?quarters?(?:\s+of\s+an?)?)"
    rf"[\s-]+(?P<big>{BIG_NUMBER})\b",
    re.IGNORECASE,
)
# "one and a half crore", "2 and a half times", "a million and a half"
_AND_A_HALF = re.compile(
    rf"\b(?P<whole>{SMALL_NUMBER}|(?<![\d.,])\d{{1,3}}|an?(?=\s+{BIG_NUMBER}\b))(?:\s+(?P<big>{BIG_NUMBER}))?"
    r"[\s-]+and[\s-]+(?:(?:a|one)[\s-]+(?P<share>half|quarter)|(?P<three>three)[\s-]+quarters)\b(?!\s+of\b)",
    re.IGNORECASE,
)
_DOZEN = re.compile(
    rf"\b(?P<half>half\s+a\s+)?(?:(?P<count>an?|{SMALL_NUMBER}|(?<![\d.,])\d{{1,3}})\s+)?dozen\b",
    re.IGNORECASE,
)
# "crossed a lakh" is in NUMBER_WORDS; this is "crossed lakh" and "the million mark"
_BARE_BIG = re.compile(
    rf"\b(?:cross(?:ed|es|ing)?|reach(?:ed|es|ing)?|touch(?:ed|es|ing)?|topp(?:ed|ing)|exceed(?:ed|s|ing)?|over|above|under|"
    rf"below|nearly|almost|about|around|than|the(?=\s+{BIG_NUMBER}\s+(?:mark|milestone)\b))\s+(?P<n>{BIG_NUMBER})\b",
    re.IGNORECASE,
)
# Number words that no pass read. In "₹ crores" and "figures in lakhs" they only name a unit.
_LEFT_OVER = re.compile(
    r"(?<!\bin )(?<!\bper )(?<!\bthe )(?<![₹$€£(/] )(?<![₹$€£(/])(?<!: )(?<!\bRs )(?<!\bRs\. )(?<!\b(?-i:[A-Z]{3}) )"
    rf"\b(?:hundred|{_VAGUE})\b(?!\s*\))",
    re.IGNORECASE,
)
_EXPONENT = re.compile(r"(?<![\w.,])(?:\d+[.,]\d+[eE][-+−]?|\d+[eE][-+−])\d{1,3}(?![\w])")
_NUMBER_WORD_BEFORE = re.compile(rf"\b(?:{SMALL_NUMBER}|hundred|{BIG_NUMBER})\s*$", re.IGNORECASE)

# A letter that the file doesn't identify, or a sign from a special font. It could be a minus or
# another digit.
_UNKNOWN_BEFORE = re.compile(r"[\ufffd\ue000-\uf8ff][.,]?$")
_UNKNOWN_AFTER = re.compile(r"[.,]?[\ufffd\ue000-\uf8ff]")
_MINUS = "-−–‐‑－"
# "45,000- in Q2". Not "30- and 60-day terms" and no range over a line break.
_DASH_AFTER = re.compile(r"[-−–](?=[\s.,;:)]|$)(?!,?\s+(?:(?:and|or|to)\b|[\d₹$€£]))")
_DOWN = "▼▾▿↓⬇🔻"
_UP = "▲▴▵↑⬆🔺+"
_SIGN_BEFORE = re.compile(
    rf"(?P<sign>[{_MINUS}—{_DOWN}{_UP}]\ufe0f?|\b(?:minus|negative)\b(?=\s))(?P<gap>\s{{0,3}})$",
    re.IGNORECASE,
)
_EITHER_WAY = re.compile(r"(?:±|\+\s?/\s?[-−–])\s*$")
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

Place = Literal["text", "title", "label", "cell"]  # a title is a heading or the head of a table
MARKS_INSIDE = "Formatting marks stand inside this number, so a reader may see another one."
TURNED = (
    "Characters that turn the reading direction around stand at this number, so a reader may see "
    "other digits."
)
_SIGN_DOUBT = "The line before this number could be a minus sign or a dash."
COULD_BE_YEAR = "This could also be a year."


class _Scan:
    def __init__(
        self,
        report: Report,
        block: int,
        span: Span,
        style: NumberStyle,
        years: frozenset[int] = frozenset(),
        place: Place = "text",
        cell_of_years: bool = False,
    ) -> None:
        self.report = report
        self.block = block
        self.style = style
        self.years = years
        self.place = place
        self.cell_of_years = cell_of_years  # its row or column is about years
        self.clean = SeenText(report, span)
        self.text = self.clean.text
        self.taken = bytearray(len(self.text))  # 1 for something listed, 2 for a figure
        self.local: list[tuple[int, int, Figure]] = []
        self.not_figures: list[NotFigure] = []
        self.unread: list[NotFigure] = []

    # bookkeeping

    def free(self, start: int, end: int) -> bool:
        return start < end and not any(self.taken[start:end])

    def take(self, start: int, end: int, by: int) -> None:
        self.taken[start:end] = bytes([by]) * (end - start)

    def before(self, at: int, size: int = 80) -> str:
        return self.text[max(0, at - size) : at]

    def not_figure(self, start: int, end: int, reason: str, unread: bool = False) -> None:
        self.take(start, end, 1)
        self.list_raw(self.clean.span(start, end), reason, unread)

    def list_raw(self, span: Span, reason: str, unread: bool = False) -> None:
        item = NotFigure(
            start=span.start,
            end=span.end,
            text=self.report.text[span.start : span.end],
            reason=reason,
        )
        (self.unread if unread else self.not_figures).append(item)

    def figure(
        self,
        start: int,
        end: int,
        hide: list[tuple[int, int]],
        plain: str = "",
        doubts: list[str] | None = None,
        **fields: Any,
    ) -> Figure:
        doubts = list(doubts or [])
        if any(i in self.clean.joined for i in range(start + 1, end)):
            doubts.append(MARKS_INSIDE)
        if any(i in self.clean.turned for i in range(start, end)):
            doubts.append(TURNED)
        softened = soften(self.words_before(start), self.text[end : end + 60])
        self.take(start, end, 2)
        span = self.clean.span(start, end)
        text = self.report.text[span.start : span.end]
        plain = plain or self.text[start:end]
        item = Figure.model_validate(
            {
                "start": span.start,
                "end": span.end,
                "text": text,
                "plain": "" if plain in (text, re.sub(r"[-−–‐‑()]", "", text)) else plain,
                "hide": sorted(self.clean.span(a, b) for a, b in hide),
                "block": self.block,
                "doubts": doubts,
                "hedge": softened.hedge,
                "hedge_word": softened.word,
                "hedge_unsure": softened.unsure,
                **fields,
            }
        )
        self.local.append((start, end, item))
        return item

    def words_before(self, at: int) -> str:
        """The text before a number, with the digits of dates and the like covered."""
        start = max(0, at - 80)
        return "".join(
            "#" if self.taken[i] == 1 and (ch.isdigit() or ch in "<>") else ch
            for i, ch in enumerate(self.text[start:at], start)
        )

    # passes

    def run(self, numbering: re.Pattern[str] | None = None) -> None:
        if numbering and (m := numbering.match(self.text)):
            self.not_figure(m.start("n"), m.end("n"), "numbering")
        for reason, pattern in _NOT_FIGURES:
            for m in pattern.finditer(self.text):
                start, end = self.listed(reason, m)
                if self.free(start, end) and (
                    any(c.isnumeric() for c in self.text[start:end])
                    or reason.startswith(("a word", "a phrase", "too vague"))
                ):
                    self.not_figure(start, end, reason)
        self.shares_of_big()
        self.claims()
        self.fractions()
        for m in _EXPONENT.finditer(self.text):
            if self.free(m.start(), m.end()):
                problem = "A number with an exponent, such as 3.3e6, is not read."
                self.figure(m.start(), m.end(), [m.span()], value=None, problem=problem)
        for m in _BLOB.finditer(self.text):
            if self.free(m.start(), m.end()):
                self.numeral(m.start(), m.end())
        self.words()
        self.sweep()
        self.local.sort(key=lambda item: item[0])
        self.ranges()

    # digits that are not figures

    def listed(self, reason: str, m: re.Match[str]) -> tuple[int, int]:
        """The part of a match that is not a figure. "In Q2 2050 units were sold" holds a period
        and an amount, and so does "Table 3, 45 chairs". Empty when nothing is left."""
        groups = {k: v for k, v in m.groupdict().items() if v is not None}
        start, end = m.span("n") if "n" in groups else m.span()
        if "fy" in groups:
            return start, self.second_year(end, int(groups["fy"]))
        if "y" in groups or "dated" in groups:
            name = "y" if "y" in groups else "dated"
            year = int(groups[name])
            unsure = self.years or name == "y"  # "12 May 2026" is a whole date
            if unsure and counts(self.text, end) and not self.near(year, 2):
                kept = self.text[start : m.start(name)].rstrip(" ,-'’/")
                return start, start + len(kept)
            last = self.second_year(end, year)
            if reason == "a year" and end - start == 4 and last == end:
                return start, start  # one year with a dash after it: see numeral
            return start, last
        if "short" in groups:
            year = 2000 + int(groups["short"])
            if " " in m.group() and counts(self.text, end) and not self.near(year, 2):
                return start, start  # "this FY 45 stores opened"
            return start, self.second_year(end, year)
        if "words" in groups and not self.near(2000 + int(groups["words"]), 2):
            return start, start  # "during the financial year 45 stores opened"
        if "day" in groups and counts(self.text, end):
            if not _DATE_BEFORE.search(self.before(start)):
                return start, start  # "in May 12 bookings were cancelled"
        if reason.startswith("a reference") and counts(self.text, end):
            if m.group()[0].islower() or reason == "a reference number":
                return start, start  # "please note 45 chairs were late"
        if reason.startswith("a reference to"):
            return start, self.more_parts(m)
        if reason == "part of a name or code" and re.fullmatch(r"[A-Z][a-z]+-\d+", m.group()):
            if counts(self.text, end):
                return start, start  # "North-45 units, South-30 units"
        if reason == "a time" and _RATIO_WORD.search(self.before(start)):
            return start, start
        return start, end

    def near(self, year: int, room: int) -> bool:
        return any(abs(year - y) <= room for y in self.years)

    def second_year(self, end: int, year: int) -> int:
        """Where "2025-26" ends. In "2025 – 45 stores opened" the year ends before the dash."""
        m = _SECOND_YEAR.match(self.text, end)
        if not m:
            return end
        later = int(m.group("y")) % 100 - year % 100
        glued = m.group("join").strip() == m.group("join")
        room = 10 if glued or len(m.group("y")) == 4 else 1
        return m.end() if 0 < later <= room and not counts(self.text, m.end()) else end

    def more_parts(self, m: re.Match[str]) -> int:
        """Where "Tables 3, 4 and 5" ends. "In Table 3, 45 chairs" has only one number of a part."""
        end, number = m.end("n"), m.group("n")
        plural = m.group("plural") is not None
        while more := _MORE_PARTS.match(self.text, end):
            join, following = more.group("join"), more.group("n")
            glued = re.fullmatch(_DASH + "|/", join) is not None
            of = "of" in join and m.group().lower()[:4] in ("page", "slid", "shee", "step", "part")
            ends = [int(re.sub(r"\D", "", x)) for x in (number, following)]
            if not (plural or glued or of or ends[1] == ends[0] + 1) or counts(
                self.text, more.end()
            ):
                break
            end, number = more.end(), following
            if "and" in join or "&" in join:
                break  # the last one of a list
        return end

    # claims in words and fractions

    def shares_of_big(self) -> None:
        """ "Half a million" and "one and a half crore" are one number each."""
        for m in _AND_A_HALF.finditer(self.text):
            if self.free(*m.span()):
                whole = m.group("whole")
                value = Decimal(whole) if whole.isdigit() else read_words(whole).value
                part = "three" if m.group("three") else m.group("share").lower()
                self.part_number(m, m.start(), value + _SHARES[part], m.group("big") or "", m.end())
        for m in _PART_OF_BIG.finditer(self.text):
            if self.free(*m.span()):
                part = "three" if m.group("three") else "half" if m.group("half") else "quarter"
                self.part_number(m, m.start(), _SHARES[part], m.group("big"), m.end("share"))

    def part_number(
        self, m: re.Match[str], start: int, value: Decimal, big: str, hide_end: int
    ) -> None:
        end = m.end()
        fields: dict[str, Any] = {}
        if big:
            scale = Decimal(1)
            for word in big.lower().split():
                scale *= SCALE_NAMES[word]
            fields = {"scale": scale, "scale_word": " ".join(big.lower().split())}
        currency_start, currency = self.currency(start)
        if not big:
            end, fields = self.suffix(end, currency)
        elif not currency:
            end, currency = self.currency_after(end)
        exponent = value.as_tuple().exponent
        rest = self.text[m.end() : end] if not big else f" {big}{self.text[m.end() : end]}"
        fields = {"currency": currency, **fields}
        self.figure(
            currency_start,
            end,
            [(start, min(hide_end, end))],
            plain=f"{self.text[currency_start:start]}{value}{rest}",
            value=value,
            decimals=-exponent if isinstance(exponent, int) else 0,
            **fields,
        )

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
            elif m.group("three"):
                if not _SHARE_BEFORE.search(self.before(m.start())):
                    continue  # "in the last three quarters"
                value = _SHARES["three"]
                doubts.append("“Quarters” could also mean periods of three months.")
            elif m.group("alone"):
                value = _SHARES["three" if m.group()[0] in "tT" else "quarter"]
                if "-" not in m.group() and not _SHARE_BEFORE.search(self.before(m.start())):
                    doubts.append("“A quarter” could also mean three months.")
            else:
                part = (m.group("part") or m.group("quarter")).lower().rstrip("s")
                count = _SMALL_COUNTS[(m.group("count") or m.group("qcount")).lower()]
                value = Decimal(count) / Decimal(_SHARE_PARTS[part])
                if m.group("quarter") and count > 1:
                    doubts.append("“Quarters” could also mean periods of three months.")
            self.claim(m.start(), m.end(), value, "share", doubts)
        for m in _DOZEN.finditer(self.text):
            if self.free(*m.span()):
                word = (m.group("count") or "one").lower()
                count = int(word) if word.isdigit() else int(read_words(word).value)
                value = Decimal(6 if m.group("half") else 12 * count)
                self.figure(m.start(), m.end(), [m.span()], value=value, kind="words")

    def claim(
        self, start: int, end: int, value: Decimal, claim: str, doubts: list[str] | None = None
    ) -> None:
        self.figure(
            start, end, [(start, end)], value=value, kind="claim", claim=claim, doubts=doubts
        )

    def fractions(self) -> None:
        for m in _RATIO.finditer(self.text):
            parts = [Decimal(x) for x in m.groups() if x]
            if not self.free(*m.span()):
                continue
            fields: dict[str, Any] = {"unit": "percent"}  # a split of 60:40 is 60% and 40%
            if sum(parts) != 100:
                problem = f"NumberCheck can't recalculate a ratio such as {m.group()} yet."
                fields = {"value": None, "problem": problem}
            for name in ("a", "b", "c"):
                if text := m.group(name):
                    decimals = len(text.partition(".")[2])
                    given = {"value": Decimal(text), "decimals": decimals, **fields}
                    self.figure(m.start(name), m.end(name), [m.span(name)], **given)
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
                fields = {"value": value, "decimals": decimals}
            elif extra.get("unit") or extra.get("scale") or currency_before:
                fields = {"value": part, "decimals": 2}
            else:
                fields = {"value": part, "kind": "claim", "claim": "share"}
            start, currency = self.currency(m.start())
            if currency:
                extra["currency"] = currency
            self.figure(start, end, [m.span()], **{**fields, **extra})
        for m in _FRACTION.finditer(self.text):
            if not self.free(*m.span()):
                continue
            top, bottom = int(m.group(1)), int(m.group(2))
            if bottom < 2 or m.group(1)[0] == "0" or m.group(2)[0] == "0":
                continue
            end, extra = self.suffix(m.end(), "")
            doubts = list(extra.pop("doubts", []))
            if top > bottom:
                doubts.append("This could also be a date or a code.")
            self.figure(
                m.start(),
                end,
                [m.span()],
                value=Decimal(top) / Decimal(bottom),
                kind="fraction",
                denominator=bottom,
                doubts=doubts,
                **extra,
            )

    # what stands before and after a numeral

    def currency(self, at: int) -> tuple[int, str]:
        """The currency written just before a position, and where it starts."""
        window = self.text[max(0, at - 8) : at]
        m = _CURRENCY_BEFORE.search(window)
        if not m:
            return at, ""
        start = at - (len(window) - m.start())
        code = currency_code(m.group().strip())
        return (start, code) if code and self.free(start, at) else (at, "")

    def currency_after(self, at: int) -> tuple[int, str]:
        """Where the currency written after a number ends, and which one it is."""
        m = _CURRENCY_AFTER.match(self.text, at)
        if not m or not self.free(m.start("cur"), m.end()):
            return at, ""
        return m.end(), currency_code(m.group("cur"))

    def suffix(self, at: int, currency: str) -> tuple[int, dict[str, Any]]:
        """The scale, unit and currency written after a numeral."""
        out: dict[str, Any] = {}
        doubts: list[str] = []
        end = at
        m = _SCALE_AFTER.match(self.text, at)
        if m and self.free(m.start("word"), m.end()):  # "450 CR-2032 batteries" has a code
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
            elif not spaced and (letter == "m" or self.letter_is_scale(at, letter)):
                out |= {"scale": scale, "scale_word": letter}
                named, other = {
                    "m": ("million", "metres or minutes"), "MM": ("million", "millimetres"),
                    "L": ("lakh", "litres"), "B": ("billion", "a name or a code"),
                    "T": ("trillion", "tonnes"),
                }[letter]  # fmt: skip
                if letter != "B" or "." not in self.before(at, 3):
                    doubts.append(f"“{letter}” was read as {named}. It could also mean {other}.")
                end = m.end()
        if end == at:
            m = _UNIT_AFTER.match(self.text, at)
            if m and self.free(at, m.end()):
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
        if not currency and "unit" not in out:
            end, code = self.currency_after(end)
            out |= {"currency": code} if code else {}
        if (currency or "currency" in out) and self.text.startswith("/-", end):
            end += 2  # ₹45,000/-
        if doubts:
            out["doubts"] = doubts
        return end, out

    def letter_is_scale(self, at: int, letter: str) -> bool:
        """ "1.2B views" and "3L orders", but not "Flat 2B"."""
        if letter not in ("MM", "L", "B", "T"):
            return False
        m = re.search(r"(?:([A-Za-z]+)\s+)?([\d.,]+)$", self.before(at))
        named = m is not None and "." not in m.group(2) and (m.group(1) or "")[:1].isupper()
        return not named or counts(self.text, at + len(letter))

    def sign(self, at: int, sure: bool) -> tuple[int, bool, str]:
        """The sign before a number that starts at `at`: where the sign starts, whether it is a
        minus, and a doubt when it could be something else. `sure` when a unit or a currency shows
        that "negative" speaks about this number."""
        before = self.before(at)
        if _EITHER_WAY.search(before):
            return at, False, "The report gives this as a margin to both sides."
        m = _SIGN_BEFORE.search(before)
        if not m or not self.free(at - len(m.group()), at):
            return at, False, ""
        sign, gap = m.group("sign")[0], m.group("gap")
        start = at - len(m.group())
        lead = before[: m.start()]
        joined = lead[-1:] and not lead[-1:].isspace()
        lead = lead.rstrip()
        previous = start - (m.start() - len(lead)) - 1  # where the last character before it stands
        linked = bool(lead) and _LINKING.search(lead) is not None
        opens = not lead and self.place != "text"
        if sign.isalpha():
            if linked or not lead or re.search(r"\b(?:an?|the)$", lead, re.IGNORECASE):
                return start, True, ""
            if self.taken[previous] == 2:
                return at, False, ""  # "₹5 crore minus ₹2 crore" is a sum
            if self.taken[previous] == 1 or (sign in "nN" and sure):
                return start, True, ""
            word = m.group("sign").capitalize()
            return at, False, f"“{word}” before this number may be its sign or something else."
        if sign in _DOWN:
            return start, True, ""
        if sign in _UP and sign != "+":
            return start, False, ""
        after_figure = bool(lead) and self.taken[previous] == 2
        after_period = bool(lead) and self.taken[previous] == 1 and not after_figure
        if gap:
            if sign in "+":
                return at, False, ""
            if opens or (linked and sign != "—"):
                return start, True, ""
            if sign == "−" and not after_figure:
                return (at, False, _SIGN_DOUBT) if lead else (start, True, "")
            return at, False, ""
        if sign == "—" and not opens:
            return at, False, ""
        if not lead:
            return start, sign != "+", ""
        if joined:
            if after_period and sign != "+":
                return at, False, _SIGN_DOUBT  # "Q2-5.8%"
            return (start, sign != "+", "") if lead[-1] in "(|:=/,[“\"'" else (at, False, "")
        if after_figure and lead[-1].isdigit() and sign in "-–":
            return at, False, ""  # "10 -12%" is a range
        return start, sign != "+", ""

    def in_brackets(self, a: int, b: int) -> int:
        """What brackets directly around the digits mean: 1 for a minus, as accountants write it,
        2 for a number that is said twice, as in "five (5) crore", 0 for anything else."""
        if self.text[a - 1 : a] != "(" or self.text[b : b + 1] != ")" or not a:
            return 0
        if self.currency(a - 1)[1]:
            return 1  # ₹(55,800)
        unit = re.compile(r"\s*(?:%|bps|basis\s+point|pp|percentage|per\s?cent)", re.IGNORECASE)
        if "scale" not in self.suffix(b + 1, "")[1] and not unit.match(self.text, b + 1):
            return 0
        return 2 if _NUMBER_WORD_BEFORE.search(self.before(a - 1)) else 1

    # one numeral

    def numeral(self, a: int, b: int) -> None:
        text = self.text
        digits = text[a:b]
        if re.fullmatch(rf"{YEAR}(?:,{YEAR})+", digits):
            for i in range(a, b, 5):
                self.not_figure(i, i + 4, "a year")
            return
        doubts: list[str] = []
        signs: list[tuple[int, int]] = []  # what is no part of the bare figure
        start, stop = a, b
        negative = False
        if around := self.in_brackets(a, b):
            start, stop = a - 1, b + 1
            signs = [(a - 1, a), (b, b + 1)]
            negative = around == 1
        elif a and text[a - 1] in _MINUS and self.currency(a - 1)[1]:
            start, negative = a - 1, True
            signs = [(a - 1, a)]
        start, currency = self.currency(start)
        end, extra = self.suffix(stop, currency)
        currency = str(extra.pop("currency", currency))
        doubts += list(extra.pop("doubts", []))
        at, minus, doubt = self.sign(start, bool(currency or extra or "." in digits))
        signed = at < start
        if signed:
            signs.append((at, start))
            start, negative = at, negative or minus
        plain = not currency and not extra and not signed and not negative
        if doubt:
            doubts.append(doubt)

        # digits inside a word or a code
        left, right = text[start - 1 : start], text[end : end + 1]
        if plain and left and (left.isalpha() or left == "_"):
            self.not_figure(a, b, "part of a name or code")
            return
        if right and (right.isalpha() or right == "_") and end == b and not _MEASURE.match(text, b):
            self.not_figure(a, b, "part of a name or code")
            return
        read = read_numeral(digits, self.style)
        if _UNKNOWN_BEFORE.search(text[max(0, start - 2) : start]) or _UNKNOWN_AFTER.match(
            text, end
        ):
            read = read._replace(value=None, problem="A character beside it could not be read.")
        if read.code and plain:
            self.not_figure(a, b, "a code" if digits[0] == "0" else "a section or version number")
            return
        if plain and not around and re.fullmatch(YEAR, digits):
            year = self.year(a, b)
            if year:
                self.not_figure(a, b, "a year")
                return
            if year is None:
                doubts.append(COULD_BE_YEAR)
        value, decimals = read.value, read.decimals

        # brackets and a trailing minus, as accountants write negatives
        if text[start - 1 : start] == "(" and text[end : end + 1] == ")" and start and not around:
            after, outside = self.suffix(end + 1, currency)
            more = "scale" in outside or outside.get("unit") in ("percent", "bps")
            if not extra and more:  # (₹4.5) crore
                extra, doubts = outside, [*doubts, *outside.pop("doubts", [])]
            if (more and extra is outside) or _LINKING.search(self.before(start - 1)):
                signs += [(start - 1, start), (end, end + 1)]
                negative = True
                start, end = start - 1, after if extra is outside else end + 1
        elif (
            len(text) < 100
            and text[end:].strip() in ("-", "−", *_DOWN)
            and not text[:start].strip()
        ):
            sign_at = end + len(text[end:]) - len(text[end:].lstrip())
            negative = True
            signs.append((sign_at, sign_at + 1))
            end = sign_at + 1
        elif _DASH_AFTER.match(text, end) or (self.place == "cell" and text[end:].strip() == "–"):
            doubts.append("The dash after this number could be a minus.")
        hide = [(a, b), *(signs if negative or signed else [])]
        bare = "".join(
            ch
            for i, ch in enumerate(text[start:end], start)
            if not any(x <= i < y for x, y in signs)
        )

        # ₹4 crore 56 lakh is one amount
        while (value is not None and extra.get("scale_word")) and (
            rest := self.rest(end, Decimal(str(extra["scale"])), decimals)
        ):
            scale, word, amount, end, sure = rest
            value = value * Decimal(str(extra["scale"])) / scale + amount
            exponent = amount.as_tuple().exponent
            decimals = max(0, -exponent) if isinstance(exponent, int) else 0
            extra |= {"scale": scale, "scale_word": word}
            hide = [(x, y) for x, y in hide if x != a] + [(a, end)]
            bare = f"{text[start:a].strip('(-−')}{value} {word}"
            if not sure:
                doubts.append("This was read as one amount. It could also be two.")

        if value is not None and negative:
            value = -value
        self.figure(
            start,
            end,
            hide,
            plain=bare.strip(),
            value=value,
            problem=read.problem,
            decimals=decimals,
            currency=currency,
            doubts=doubts,
            **extra,
        )

    def year(self, a: int, b: int) -> bool | None:
        """Whether a number from 1900 to 2099 names a year. None when that can't be decided."""
        year = int(self.text[a:b])
        alone = self.text.strip() == self.text[a:b]
        if self.place == "cell" and alone:
            return self.cell_of_years
        if self.place in ("title", "label") and not counts(self.text, b):
            return True
        return is_year(self.words_before(a), self.text[b : b + 80], year, self.years)

    def rest(
        self, end: int, above: Decimal, decimals: int
    ) -> tuple[Decimal, str, Decimal, int, bool] | None:
        """The second part of "₹4 crore 56 lakh": its scale, the word for it, the amount, where it
        ends, and whether the two are surely one amount."""
        m = _REST.match(self.text, end)
        if not m or decimals:
            return None  # ₹1.85 crore, 15 lakh
        word = "thousand" if m.group("word").lower() == "thousand" else "lakh"
        scale, amount = SCALE_NAMES[word], Decimal(m.group("rest"))
        if amount * scale >= above:
            return None
        sure = not m.group("join").strip()
        alone = re.match(r"\s*(?:[.;:!?)|]|$)", self.text[m.end() :]) is not None
        if (
            counts(self.text, m.end())
            or _MORE_OR_LESS.match(self.text, m.end())
            or not (sure or alone)
        ):
            return None
        return scale, word, amount, m.end(), sure

    # numbers in words

    def words(self) -> None:
        end = 0
        while m := NUMBER_WORDS.search(self.text, end):
            start, end = m.start(), m.start() + one_number(m.group())
            text = self.text[start:end]
            if text.lower() in ("a", "an") or re.search(r"\bper\s+$", self.before(start)):
                continue
            if self.free(start, end):
                word = read_words(text)
                self.word_figure(start, end, start + word.number_end, word)
        for m in _BARE_BIG.finditer(self.text):
            if self.free(*m.span("n")):
                word = read_words(m.group("n"))
                self.word_figure(m.start("n"), m.end("n"), m.end("n"), word)

    def word_figure(self, start: int, end: int, hide_end: int, word: WordNumber) -> None:
        fields: dict[str, Any] = {}
        if word.scale != 1:
            fields = {"scale": word.scale, "scale_word": word.scale_word}
        end, currency = self.currency_after(end)
        if not currency and word.scale == 1:
            end, fields = self.suffix(end, "")
            currency = str(fields.pop("currency", ""))
        doubts = list(fields.pop("doubts", []))
        hide = [(start, hide_end)]
        value = word.value
        at, negative, doubt = self.sign(start, bool(currency or fields))
        if at < start:
            hide.append((at, start))
            value = -value if negative else value
        if doubt:
            doubts.append(doubt)
        self.figure(
            at, end, hide, plain=self.text[start:end], value=value, kind="words", currency=currency,
            doubts=doubts, **fields,
        )  # fmt: skip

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
        if self.place != "title":
            for m in _LEFT_OVER.finditer(self.text):
                if self.free(*m.span()):
                    self.not_figure(*m.span(), "a word that stands for a number", unread=True)
        self.written_as_codes()

    def written_as_codes(self) -> None:
        """The digits in "&#8377;" are no number, but every digit has to be accounted for."""
        listed = [Span(x.start, x.end) for x in [*self.not_figures, *self.unread]]
        for code in self.clean.codes:
            inside = next((f for _, _, f in self.local if f.start <= code.start < f.end), None)
            if inside is None:
                if not any(x.start <= code.start < x.end for x in listed):
                    self.list_raw(code, "a character written as a code")
            elif not any(x.start <= code.start < x.end for x in inside.hide):
                inside.hide = sorted([*inside.hide, code])

    def ranges(self) -> None:
        # from the end, so that in "18, 19 and 20%" the unit gets to the first number too
        for i in range(len(self.local) - 2, -1, -1):
            (a_start, a_end, low), (b_start, b_end, high) = self.local[i], self.local[i + 1]
            gap = self.text[a_end:b_start]
            before = self.before(a_start)
            word = gap.strip().lower()
            if low.kind == "words" and not word and high.text.startswith("("):
                self.share(low, high)  # "five (5) crore"
                continue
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


_ALWAYS_SHORT = re.compile(r"\b(?:Rs|No|Nos|vs|e\.g|i\.e)\.$")
_SENTENCE_END = re.compile(r"(?<![.!?])[.!?]+[\"'”’)\]*_]*(?=\s)|\n(?=[^\S\n]*[-*•]\s)")
_FILLED = re.compile(r"\S")


def sentences(text: str, start: int, end: int) -> Iterator[Span]:
    """Split a block into sentences. A dot inside a number or after "Rs" does not end one."""
    at = start
    for m in _SENTENCE_END.finditer(text, start, end):
        stop = m.end()
        last = max(at, stop - 12)
        following = _FILLED.search(text, stop, end)
        if _ABBREVIATION.search(text, last, stop):
            next_one = following.group() if following else ""
            if next_one.islower() or next_one.isdigit():
                continue
            if _ALWAYS_SHORT.search(text, last, stop):
                continue
        yield Span(at, stop)
        at = following.start() if following else end
    if at < end:
        yield Span(at, end)


def find_numbers(report: Report, style: NumberStyle = "western") -> Findings:
    figures: list[Figure] = []
    not_figures: list[NotFigure] = []
    unread: list[NotFigure] = []
    covered = 0
    last_heading = 0
    years = named_years(report)

    def collect(scan: _Scan) -> list[Figure]:
        not_figures.extend(scan.not_figures)
        unread.extend(scan.unread)
        found = [f for _, _, f in scan.local]
        figures.extend(found)
        return found

    for index, block in enumerate(report.blocks):
        # text between blocks, such as Markdown rules, should hold no digits; check anyway
        if covered < block.start:
            scan = _Scan(report, index, Span(covered, block.start), style, years)
            scan.run()
            collect(scan)
        covered = max(covered, block.end)
        if block.kind == "table":
            _table(report, index, block, style, years, collect)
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
            number = _HEADING_NUMBER.match(body)
            if number and _numbers_a_heading(body, number, last_heading):
                numbering = _HEADING_NUMBER
            elif plain and int(plain.group("n")) == last_heading + 1:
                numbering = _HEADING_PLAIN
            if numbering and (leading := re.match(r"\s*(\d{1,2})", body)):
                last_heading = int(leading.group(1))
        elif _LIST_NUMBER.match(body):
            numbering = _LIST_NUMBER
        lead = block.end - block.start - len(body)
        place: Place = "title" if block.kind == "heading" else "text"
        scan = _Scan(report, index, Span(block.start + lead, block.end), style, years, place)
        scan.run(numbering)
        found = collect(scan)
        if found:
            spans = list(sentences(report.text, block.start, block.end))
            starts = [s.start for s in spans]
            for f in found:
                f.sentence = spans[max(0, bisect_right(starts, f.start) - 1)]
    if covered < len(report.text):
        rest = Span(covered, len(report.text))
        scan = _Scan(report, max(0, len(report.blocks) - 1), rest, style, years)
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
    if turned := [f for f in figures if TURNED in f.doubts]:
        notices.append(
            "The report has characters that turn the reading direction around at "
            f"{len(turned)} number{'s' if len(turned) > 1 else ''}. What you see there can differ from "
            "what the file says."
        )
    return Findings(figures=figures, not_figures=not_figures, unread=unread, notices=notices)


def _numbers_a_heading(body: str, m: re.Match[str], last: int) -> bool:
    """ "4.2 Net sales" and "3) costs" have a number of a heading, "4.57 crore net sales" an amount."""
    if "." not in m.group("n").rstrip("."):
        return True
    if not _LOWER_NEXT.match(body, m.end()):
        return True
    unit = _SCALE_AFTER.match(body, m.end()) or _UNIT_AFTER.match(body, m.end())
    return not unit and int(m.group("n").split(".")[0]) in (last, last + 1)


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


_YEAR_LABEL = re.compile(
    r"\b(?:years?|periods?|seasons?|since|founded|established|opened|opening|launch(?:ed)?|built|joined|born|"
    r"vintage|fy|cy|expir(?:y|es)|due|dates?)\b",
    re.IGNORECASE,
)


class _Head(NamedTuple):
    """What the rows above the first figures say about the columns."""

    rows: int
    names: list[str]
    units: list[HeaderUnit]
    guessed: set[int]  # columns with an empty heading: the unit is that of the column to the left
    whole: list[HeaderUnit]  # units named for the whole table, the nearest first


def _only_periods(text: str) -> bool:
    """Whether every number in a cell is part of a period: "Q1 FY27", "2025", "(₹ '000)"."""
    left = re.sub(r"['’]?\b000s?\b", "", text)
    for reason, pattern in _NOT_FIGURES:
        if reason in ("a date", "a month", "a period", "a year"):
            left = pattern.sub(" ", left)
    return not re.search(r"\d", re.sub(rf"(?<![\w.,]){YEAR}(?![\w.,%])", " ", left))


def _head(report: Report, block: Block) -> _Head:
    """The first row always belongs to it, and so do the rows after a title, under an empty corner
    or with units only, as long as no figures come."""
    cells = [[report.text[c.start : c.end] for c in row] for row in block.rows]
    rows = 1
    title = not any(cells[0][1:])  # one cell over the whole table
    for row in cells[1:]:
        filled = [c for c in row[1:] if c]
        if not filled or not all(_only_periods(c) for c in filled):
            break
        named = all(len(c) <= 16 and not header_unit(c).empty for c in filled)
        repeats = row[0] in ("", cells[rows - 1][0])
        over = cells[rows - 1]
        spanned = not all(over[1:]) or any(
            n > 1 for wide in block.wide[rows - 1 : rows] for n in wide
        )
        only_years = all(re.fullmatch(YEAR, c) for c in filled)
        under_corner = (
            not over[0] and (spanned or not only_years) and bool(re.search(r"\d", "".join(filled)))
        )
        if not (named or repeats or under_corner or (title and rows == 1)):
            break
        rows += 1
    width = max(len(row) for row in cells)
    names = [""] * width
    units = [HeaderUnit()] * width
    guessed: set[int] = set()
    for r in range(rows):
        if title and r == 0:
            continue  # it speaks for the whole table
        for c in range(width):
            at = _covering(block, r, c)
            text = " ".join(cells[r][at].split()) if at is not None else ""
            if text and text not in names[c].split(" | "):
                names[c] = f"{names[c]} | {text}" if names[c] else text
            if not (unit := header_unit(text)).empty:
                units[c] = unit
    if not title:
        for c in range(2, width):
            if len(cells[0]) > c and not cells[0][c] and units[c].empty and not units[c - 1].empty:
                units[c] = units[c - 1]
                guessed.add(c)
    whole = [header_unit(row[0]) for row in reversed(cells[:rows]) if row]
    return _Head(rows, [n.replace(" | ", " ") for n in names], units, guessed, whole)


def _covering(block: Block, r: int, c: int) -> int | None:
    """The cell of a row that stands over a column: itself, or a wide one to the left."""
    row = block.rows[r]
    if c < len(row) and row[c].start < row[c].end:
        return c
    if r < len(block.wide):
        for i in range(min(c, len(row) - 1), -1, -1):
            if row[i].start < row[i].end:
                return i if i + block.wide[r][i] > c else None
    return c if c < len(row) else None


def _table(
    report: Report,
    index: int,
    block: Block,
    style: NumberStyle,
    years: frozenset[int],
    collect: Callable[[_Scan], list[Figure]],
) -> None:
    rows = block.rows
    text = report.text
    head = _head(report, block)
    caption = _caption_unit(report, index)
    section = ""  # "Units sold" alone in a row speaks for the rows under it
    first = text[rows[0][0].start : rows[0][0].end] if rows[0] else ""
    numbered = _NUMBERING_HEADER.fullmatch(first) is not None
    for r, row in enumerate(rows):
        label_column = 1 if numbered and len(row) > 1 else 0
        label = text[row[label_column].start : row[label_column].end] if row else ""
        in_head = r < head.rows
        if not in_head and label and all(c.start == c.end for c in row[label_column + 1 :]):
            section = label
        for c, cell in enumerate(row):
            if cell.start == cell.end:
                continue
            name = head.names[c] if c < len(head.names) else ""
            place: Place = "title" if in_head else "cell" if c > label_column else "label"
            of_years = _is_about_years(name, label, head.units[c])
            scan = _Scan(report, index, cell, style, years, place, of_years)
            if numbered and c == 0 and r and scan.text.strip().rstrip(".").isdigit():
                at = len(scan.text) - len(scan.text.lstrip())
                scan.not_figure(at, at + len(scan.text.strip().rstrip(".")), "numbering")
            scan.run()
            for f in collect(scan):
                f.sentence = Span(row[0].start, row[-1].end)
                f.row, f.column, f.row_label = r, c, " ".join(label.split())
                f.column_header = name
                if in_head:
                    continue
                whole = [header_unit(section), *head.whole, caption]
                _inherit(f, head.units[c], header_unit(label), whole, section)
                if f.unit_from == "column" and c in head.guessed:
                    f.doubts.append(
                        "The heading of this column is empty, so its unit was taken from the column "
                        "to the left."
                    )


def _is_about_years(column: str, row: str, unit: HeaderUnit) -> bool:
    if not unit.empty or COUNT_LABEL.search(column) or COUNT_LABEL.search(row):
        return False
    return _YEAR_LABEL.search(column) is not None or _YEAR_LABEL.search(row) is not None


def _inherit(
    f: Figure, column: HeaderUnit, row: HeaderUnit, whole: list[HeaderUnit], section: str
) -> None:
    """Give a cell the unit its headers name, unless the cell has a unit of its own."""
    if f.unit or f.scale != 1 or f.kind == "claim":
        return
    sources: list[tuple[Literal["column", "row", "table"], HeaderUnit]] = []
    if f.column > 0:
        sources += [("column", column), ("row", row)]
        # "Units sold" under a table headed "(₹ lakh)" is a count, not an amount
        if not any(COUNT_LABEL.search(name) for name in (f.row_label, f.column_header, section)):
            sources += [("table", unit) for unit in whole]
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
