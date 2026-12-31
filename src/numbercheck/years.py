"""Telling a year from an amount: "in 2025" names a year, "1987 chairs" is a figure.

A number from 1900 to 2099 is a year only when something says so: a word of time before it, or the
years that the report names elsewhere. When that can't be decided it is a figure with a doubt, so
that it is hidden from Claude and not skipped.
"""

from __future__ import annotations

import re

from .document import Report

YEAR = r"(?:19|20)\d{2}"
# A full stop can belong to "Aug.", but after "August" it ends the sentence: "in August. 22 orders"
MONTH = (
    r"(?:(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"MAY)|(?:Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sept?|Oct|Nov|Dec|JAN|FEB|MAR|APR|JUN|JUL|AUG|SEP|OCT|"
    r"NOV|DEC)\.?)"
)

COUNT_NOUNS = (
    "units|customers?|invoices?|orders?|employees|people|persons|items?|stores?|shops|tickets?|"
    "subscribers|users|clients|products?|days|weeks|months|hours|minutes|shipments?|deliveries|"
    "transactions?|accounts?|seats|licen[cs]es|pieces|cases|calls|visits?|visitors|members|staff|"
    "vehicles|cars|tonnes|tons|kg|litres|liters|rooms|beds|patients|students|claims|policies|"
    "suppliers|vendors|branches|outlets|sites|regions|countries|respondents|responses|"
    "complaints|returns|downloads|sessions|leads|deals|contracts|projects|devices|machines|"
    "sales\\s+orders|records|rows|entries|line\\s+items|headcount|new\\b|active|paid|cancelled"
)
_COUNT_NEXT = re.compile(rf"\s+(?:{COUNT_NOUNS})\b", re.IGNORECASE)
COUNT_LABEL = re.compile(
    rf"\b(?:{COUNT_NOUNS}|count|number\s+of|no\.\s+of|#|quantity|qty|volume)\b", re.IGNORECASE
)
# Words that end in "s" and are no noun in the plural, or that end the look for one
_NO_NOUN = (
    r"(?:was|is|has|does|its|his|hers|ours|theirs|this|as|us|less|plus|minus|versus|vs|across|always|"
    r"perhaps|besides|towards|thus|yes|shows|marks|remains|looks|brings|includes|ends|starts|begins|"
    r"follows|seems|sees|holds|continues|runs|covers|means|gives|says|explains|describes|applies|adds|"
    r"compares|lists|sets|contains|"
    r"were|are|be|been|had|have|having|will|would|could|should|can|may|might|must|did|do|not|no|and|or|"
    r"but|in|on|of|to|for|from|by|with|at|than|that|these|those|which|who|it|he|she|we|they|their|our|"
    r"your|my|the|a|an|also|when|while|where|because|so|then|after|before|until|since|during|about|"
    r"over|under|above|below|up|down|more|per|into|out|off|if|began|ended|saw|brought|rose|fell|grew|"
    r"came|went|made|gave|took|became|started|closed|opened|marked)"
)
_PLURAL_NEXT = re.compile(rf"(?:\s+(?!{_NO_NOUN}\b)[a-z][a-z'’-]*)?\s+(?!{_NO_NOUN}\b)[a-z]+s\b")
# "2025 sales" are the sales of a year
_YEAR_NOUN = re.compile(
    r"\s+(?:[a-z]+\s+)?(?:sales|results|figures|revenues|earnings|profits|costs|expenses|targets|levels|"
    r"numbers|prices|totals|financials|margins|budgets|plans|forecasts|goals|taxes|wages|salaries|"
    r"reports|statements|highlights|trends|estimates|averages|rates|holidays|accounts)\b"
)


def counts(text: str, end: int, stop: int | None = None) -> bool:
    """Whether the number that ends here counts something: "45 orders", "1987 wooden chairs"."""
    stop = len(text) if stop is None else stop
    if _COUNT_NEXT.match(text, end, stop):
        return True
    return bool(_PLURAL_NEXT.match(text, end, stop)) and not _YEAR_NOUN.match(text, end, stop)


_PERIOD_WORD = (
    rf"(?:FY|CY|AY|Q[1-4]|[1-4]Q|H[12]|[12]H|{MONTH}|[Ii]n|[Ss]ince|[Uu]ntil|[Tt]ill|[Dd]uring|"
    r"[Yy]ear|[Ff]iscal|[Cc]alendar|[Ss]eason|[Ee]arly|[Mm]id|[Ll]ate|[Ee]nd\s+of)"
)
_AMOUNT_NEXT = r"\s*(?:%|per\s?cent|lakh|crore|million|billion|thousand|cr\b|bn\b|mn\b)"
_SAID = re.compile(
    rf"\b(?:{_PERIOD_WORD}[\s,'’-]{{0,3}}(?P<y>{YEAR})|(?:FY|CY|AY)\s?['’]?(?P<short>\d{{2}})"
    rf"|(?P<iso>{YEAR})[-/.]\d{{1,2}}[-/.]\d{{1,2}}|\d{{1,2}}[-/.]\d{{1,2}}[-/.](?P<dmy>{YEAR}))"
    rf"(?![\w%]|[.,]\d|{_AMOUNT_NEXT})"
)
_PAIR = re.compile(
    rf"(?<![\w.,$₹€£-])(?P<one>{YEAR})(?:[-/–](?P<short>\d{{2}})|\s*(?:[-/–&,]|vs\.?|versus|and|or|against|"
    rf"compared\s+(?:with|to))\s*(?P<two>{YEAR}))(?![\w%/-]|[.,]\d|{_AMOUNT_NEXT})"
)
_ALONE = re.compile(rf"(?<![\w.,$₹€£+-]){YEAR}(?![\w%/-]|[.,]\d|{_AMOUNT_NEXT})")


def named_years(report: Report) -> frozenset[int]:
    """The years that the report names for certain, such as in "Q2 2026", a date or a heading."""
    text = report.text
    named: set[int] = set()
    perhaps: list[int] = []  # "in 2025 orders": a year if another place names one near it
    for block in report.blocks:
        for m in _SAID.finditer(text, block.start, block.end):
            year = int(m.group("y") or m.group("iso") or m.group("dmy") or f"20{m.group('short')}")
            sure = re.match(r"(?:FY|CY|AY)(?:\S|\s*\d{4})", m.group())
            if counts(text, m.end(), block.end) and not sure:
                if not m.group("short"):
                    perhaps.append(year)
            else:
                named.add(year)
        for m in _PAIR.finditer(text, block.start, block.end):
            one = int(m.group("one"))
            two = int(m.group("two") or f"{one // 100}{m.group('short')}")
            room = 5 if m.group("two") else 1
            amounts = _AMOUNT_BEFORE.search(text[max(0, m.start() - 40) : m.start()])
            if 0 < abs(two - one) <= room and not (counts(text, m.end(), block.end) or amounts):
                named |= {one, two}
        spans = [block] if block.kind == "heading" else block.rows[0] if block.rows else []
        for span in spans:
            for m in _ALONE.finditer(text, span.start, span.end):
                if not counts(text, m.end(), span.end):
                    named.add(int(m.group()))
    if named:
        return frozenset(named)
    near = {y for y in perhaps if sum(abs(y - other) <= 2 for other in perhaps[:200]) > 1}
    return frozenset(near)


_TIMED = re.compile(
    r"(?:\b(?:in|since|until|till|during|throughout|through|before|after|early|mid|late|end|year|years|"
    r"season|summer|winter|autumn|spring|christmas|diwali|calendar|fiscal|financial|copyright|founded|"
    r"established|dated|(?:start|beginning|middle|end|rest|half|quarter|course|most|part)\s+of)|©)[\s-]+"
    r"(?:(?:early|mid|late)[\s-]+)?$",
    re.IGNORECASE,
)
_OWNED = re.compile(
    r"\b(?:the|this|that|our|its|their|his|her|my|your|last|next)\s+$", re.IGNORECASE
)
_OPENS = re.compile(
    r"(?:^|[.!?:;,(\[|“\"—–]|\b(?:and|but|while|that|whereas|although|as|so|or))\s*$", re.IGNORECASE
)
_STARTS = re.compile(r"(?:^|[.!?])\s*$")
_AFTER_A_PERIOD = re.compile(rf"(?:\b{MONTH}|[QH]#|#[QH]),?\s+$")  # its digits are covered
# What needs an amount after it
_AMOUNT_BEFORE = re.compile(
    r"\b(?:was|were|is|are|reach(?:ed|es)?|sold|sell|shipped|bought|had|have|has|made|received|total(?:s|led|ed)?|"
    r"hit|to\s+only|only|just|all|count(?:ed|s)?|got|served|delivered|equals?)\s+$|[=:]\s*$",
    re.IGNORECASE,
)
_CHANGE_BEFORE = re.compile(
    r"\b(?:rose|risen|grew|grown|increased|climbed|improved|jumped|fell|fallen|dropped|decreased|declined|"
    r"slipped|shrank|reduced|cut|went|up|down|moved)\b[^.;]{0,25}\b(?:from|to|by)\s+$",
    re.IGNORECASE,
)
_SOFTENED = re.compile(
    r"(?:\b(?:about|nearly|almost|around|roughly|approximately|approx\.?|some|up\s+to|at\s+least|at\s+most|"
    r"as\s+many\s+as|over|under|above|below|(?:less|fewer|more|higher|lower|greater)\s+than|total\s+of|"
    r"exceed(?:ed|s|ing)?|cross(?:ed|ing)?)|[~≈<>≤≥])\s*$",
    re.IGNORECASE,
)
# "up 5% over 2024", "7% less than in 2023"
_AGAINST = re.compile(
    r"(?:%|\bper\s?cent|\bpoints?|\bpp|\bbps|\btimes|\btwice|\bhalf)\s+(?:(?:up|down)\s+)?(?:over|above|below|under|"
    r"on|against|vs\.?|versus|compared\s+(?:with|to)|(?:more|less|higher|lower|better|worse)\s+than)\s+$",
    re.IGNORECASE,
)
_ONE_YEAR_DOES = re.compile(r"\s+(?:was|is|has|saw|began|brought|marked|will|ended|started)\b")


def is_year(before: str, after: str, year: int, named: frozenset[int]) -> bool | None:
    """True for a year, False for an amount and None when it can't be decided. `before` and
    `after` are the words around the number."""

    def near(room: int) -> bool:
        return any(abs(year - y) <= room for y in named)

    opens = _OPENS.search(before) is not None
    timed = _TIMED.search(before) is not None
    owned = _OWNED.search(before) is not None
    softened = _SOFTENED.search(before) is not None
    if counts(after, 0):
        if near(2) and (timed or owned):
            return True
        in_question = timed or owned or _STARTS.search(before) or _AFTER_A_PERIOD.search(before)
        if named and not near(10):
            return None if timed else False
        return None if in_question or (near(2) and opens) else False
    if _AGAINST.search(before):
        return True
    if softened:
        return None if near(10) else False
    if re.match(r"\s+(?:out\s+)?of\b", after):
        return None if timed or near(10) else False  # "1987 of them were late"
    if timed:
        return True
    if _AMOUNT_BEFORE.search(before):
        return None if near(10) else False
    if near(2) or (near(10) and not _CHANGE_BEFORE.search(before)):
        return True
    if opens and (_ONE_YEAR_DOES.match(after) or re.match(r"\s*:", after)):
        return True
    return True if (owned or opens) and _YEAR_NOUN.match(after) else None
