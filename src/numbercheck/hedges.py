"""Words that soften a number, such as "about", "over" and "no fewer than".

The same words can do other things: "spread over 12 branches" and "sales went up to ₹5 crore" soften
nothing, and "higher than ₹30 lakh in Q1" may give the exact amount of Q1. Where that can't be
decided, the word is marked as unsure. Then only the exact figure is Correct (see judge.py).
"""

from __future__ import annotations

import re
from typing import Literal, NamedTuple

Hedge = Literal["", "about", "under", "over", "at_most", "at_least"]


class Softening(NamedTuple):
    hedge: Hedge = ""
    word: str = ""
    unsure: bool = False  # the word may also do something else here


_NONE = Softening()

_WORDS: list[tuple[Hedge, str]] = [
    (
        "at_most",
        r"up\s+to|at\s+(?:the\s+)?most|no\s+more\s+than|not\s+more\s+than|a\s+maximum\s+of|as\s+much\s+as|"
        r"as\s+many\s+as|≤",
    ),
    ("at_least", r"at\s+(?:the\s+)?least|no\s+less\s+than|not\s+less\s+than|a\s+minimum\s+of|≥"),
    (
        "under",
        r"(?:(?:nearly|almost)\s+(?:(?:reach|touch|cross|pass|surpass|exceed)(?:ed|es|ing)|hit|topped)|"
        r"nearly|almost)|under|less\s+than|fewer\s+than|below|lower\s+than|smaller\s+than|not\s+quite|"
        r"short\s+of|<",
    ),
    (
        "over",
        r"over|more\s+than|above|greater\s+than|higher\s+than|larger\s+than|in\s+excess\s+of|"
        r"upwards\s+of|north\s+of|beyond|exceed(?:s|ed|ing)?|cross(?:es|ed|ing)?|surpass(?:es|ed|ing)?|"
        r"topp(?:ed|ing)|>",
    ),
    (
        "about",
        r"about|around|roughly|approximately|approx\.?|circa|c\.|ca\.|some|close\s+to|near|~|≈",
    ),
]
_BEFORE = [
    (
        kind,
        re.compile(
            rf"(?:^|[\s(“\"'])(?P<w>{words})(?P<gap>\s*(?:(?:the|an?)\s+)?)$", re.IGNORECASE
        ),
    )
    for kind, words in _WORDS
]
_AFTER: list[tuple[Hedge, re.Pattern[str]]] = [
    (
        "at_least",
        re.compile(
            r"\+(?![\d\w])|\s+or\s+(?:more|above|higher|over)\b|\s+at\s+(?:the\s+)?least\b"
            r"|\s+plus\b(?!\s*[\d₹$€£¥(]|\s+(?:an?|the|another|tax(?:es)?|gst|vat|interest|costs?|fees?)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "at_most",
        re.compile(
            r"\s+or\s+(?:less|fewer|under|lower|below)\b|\s+at\s+(?:the\s+)?most\b", re.IGNORECASE
        ),
    ),
    ("about", re.compile(r"\s+or\s+(?:so|thereabouts)\b|-(?:odd|ish)\b", re.IGNORECASE)),
]

# "sales went up to ₹5 crore" and "orders added up to 104" give the figure itself
_VERB_UP = re.compile(
    r"\b(?:went|go|goes|going|gone|rose|rises?|risen|rising|moved?|grew|grown|came|comes?|climbed|"
    r"jumped|edged|crept|inched|back|sales|revenue|costs?|add(?:s|ed|ing)?|sum(?:s|med|ming)?|"
    r"tot(?:s|ted)?|total(?:s|led|ed|ling)?|bring(?:s|ing)?|brought|took|take[ns]?|taking|push(?:ed|es|ing)?)"
    r"(?:\s+(?:it|them|this|that|sales|revenue|costs?|the\s+total))?\s*$",
    re.IGNORECASE,
)
# "are now up to ₹33 lakh" may say what they are, "is up to 20%" may give a limit
_IS_UP = re.compile(
    r"\b(?:is|are|was|were|be|been|being|now|again|further|currently)\s*$", re.IGNORECASE
)

# "20% more than the 480 of last year" compares with a known figure. It doesn't soften it.
_COMPARES = re.compile(
    r"(?:\s+(?:than|as|of)|^(?:above|below|over|under|beyond|exceed\w*|cross\w*|surpass\w*|topp\w*))$",
    re.IGNORECASE,
)
_AFTER_A_NUMBER = re.compile(
    r"(?:\d|%|\bper\s?cent|\bpoints?|\bpp|\bbps|\bhalf|\btwice|\btimes|\b(?:thousand|lakhs?|million|"
    r"crores?|billion|bn|cr|k|m)|\d\s+[a-z]+)\s*$",
    re.IGNORECASE,
)
_KNOWN = re.compile(
    r"\s*,?\s*(?:(?:the|its|our|their|a)\s+)?(?:target|budget|plan|goal|forecast|guidance|estimate|"
    r"previous|prior|year[\s-]ago|record)\b",
    re.IGNORECASE,
)
_THEN = re.compile(
    r"(?:\s+[a-z]+){0,2}\s+(?:(?:in|for|of|from|during)\s+(?:the\s+)?(?:Q[1-4]\b|H[12]\b|FY|[1-4]Q|(?:19|20)\d\d|"
    r"last|previous|prior|same|Jan|Feb|Mar|Apr|May|June?|July?|Aug|Sep|Oct|Nov|Dec)"
    r"|last\s+(?:year|quarter|month|week|season)|a\s+(?:year|quarter|month)\s+(?:ago|earlier|before))",
    re.IGNORECASE,
)
_RANKS = re.compile(r"(?:higher|lower|greater|larger|smaller)\s+than|above|below", re.IGNORECASE)

# words of place, time and topic
_SPREAD = re.compile(
    r"\b(?:spread|split|divided|distributed|shared|scattered|spaced|stretched|staggered|phased|spanning)"
    r"(?:\s+(?:out|evenly|equally|thinly|widely))?\s*$",
    re.IGNORECASE,
)
_TIME_SPAN = re.compile(r"\s*-?\s*(?:hour|day|week|fortnight|month|quarter|year|decade)s?\b", re.I)
_LASTED = re.compile(r"\b(?:for|lasted|waited|takes|after|within|last|lasts)\s*$", re.IGNORECASE)
_VERB_OVER = re.compile(
    r"\b(?:t[ao]ke[ns]?|took|taking|hand(?:ed|s|ing)?|turn(?:ed|s|ing)?|carr(?:y|ied|ies|ying)|"
    r"roll(?:ed|s|ing)?|won|win|left|passed|signed|made|went|going)\s*$",
    re.IGNORECASE,
)
_UNDER_A_NAME = re.compile(
    r"(?:\s+[a-z]+)?\s+(?:heads?|headings?|categor(?:y|ies)|brands?|names?|labels?|contracts?|schemes?|"
    r"agreements?|sections?|rules?|licen[cs]es)\b",
    re.IGNORECASE,
)
_TOPIC = re.compile(
    r"\b(?:complain(?:ts?|ed|ing)?|quer(?:y|ies)|questions?|enquir(?:y|ies)|concerns?|information|details|"
    r"news|talk(?:s|ed|ing)?|ask(?:s|ed|ing)?|told|wrote|reports?|reviews?|calls?|e-?mails?|letters?)\s*$",
    re.IGNORECASE,
)

# "not below 500" is at least 500, and "did not sell over 500" is at most 500
_NEGATED = re.compile(
    r"\b(?P<no>no|not|never|nor|none|nobody|nothing|neither|without|cannot|[a-z]+n['’]t)"
    r"(?P<between>(?:\s+[a-z]+){0,3})\s*$",
    re.IGNORECASE,
)
_NOT_A_NO = re.compile(r"\s+(?:only|just|merely|simply|far|much|quite)\b", re.IGNORECASE)
_JOINS = re.compile(
    r"\b(?:in|at|on|of|to|for|from|by|with|that|if|whether|because|and|or|but|which|who)\b",
    re.IGNORECASE,
)


def soften(before: str, after: str) -> Softening:
    """What the words directly before or after a number do to it. In `before`, the digits of years,
    dates and the like are covered: "in 2025 over 500 orders" does not compare with 2025."""
    for hedge, pattern in _BEFORE:
        if m := pattern.search(before):
            return _weigh(hedge, m.group("w"), m.group("gap"), before[: m.start("w")], after)
    for hedge, pattern in _AFTER:
        if m := pattern.match(after):
            return Softening(hedge, m.group().strip())
    return _NONE


def _weigh(hedge: Hedge, word: str, gap: str, lead: str, after: str) -> Softening:
    """`lead` is the text before the word."""
    if word.lower().startswith("up") and hedge == "at_most":
        if _VERB_UP.search(lead):
            return _NONE
        return Softening(hedge, word, _IS_UP.search(lead) is not None)
    if hedge == "about":
        if _SPREAD.search(lead):
            return _NONE
        return Softening(hedge, word, word.lower() == "about" and _TOPIC.search(lead) is not None)
    unsure = False
    if _COMPARES.search(word):
        if gap.strip().lower() == "the" or _AFTER_A_NUMBER.search(lead):
            return _NONE
        after_a_comma = lead.rstrip().endswith(",") and _AFTER_A_NUMBER.search(lead.rstrip(" ,"))
        signs = [after_a_comma, _THEN.match(after), _RANKS.fullmatch(word)]
        unsure = sum(map(bool, signs)) > 1 or _KNOWN.match(after) is not None
    if word.lower() == "over":
        if _SPREAD.search(lead):
            return _NONE
        unsure |= _VERB_OVER.search(lead) is not None
        unsure |= _TIME_SPAN.match(after) is not None and not _LASTED.search(lead)
    if word.lower().startswith("short"):
        unsure |= re.search(r"\bf[ae]ll(?:s|ing|en)?\s+$", lead, re.IGNORECASE) is not None
    if word.lower() == "under":
        unsure |= _UNDER_A_NAME.match(after) is not None
    if hedge in ("under", "over") and word.lower() not in ("nearly", "almost", "not quite"):
        no = _NEGATED.search(lead)
        if no and not _NOT_A_NO.match(no.group("between")):
            between = no.group("between")
            direct = no.group("no").lower() in ("not", "never", "nor", "cannot") or (
                no.group("no").lower().endswith("t")
            )
            words = f"{no.group().strip()} {word}"
            if between and (not direct or _JOINS.search(between)):
                # "no complaints in over 45 stores": the "no" may belong to something else
                return Softening("about", words, True)
            return Softening("at_least" if hedge == "under" else "at_most", words, unsure)
    return Softening(hedge, word, unsure)
