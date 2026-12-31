"""Comparing a printed figure with the recalculated one. Rules only; nothing here knows about
files, SQL or Claude.

`p` is the printed value and `x` the recalculated one, both in the printed unit.
"""

from __future__ import annotations

import re
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, localcontext
from typing import Literal, NamedTuple

from .finder import Figure
from .hedges import Hedge
from .recipe import Direction, Formula

Level = Literal["pass", "check", "fail"]
CLOSE = Decimal("0.05")


class Outcome(NamedTuple):
    level: Level
    reason: str = ""
    cause: str = ""  # a likely cause that the comparison itself shows


# Direction words -----------------------------------------------------------------------------

_UP = (
    r"rose|risen|rises?|rising|up|upward|grew|grown|grows?|growing|growth|increas(?:ed?|es|ing)|"
    r"gain(?:ed|s|ing)?|climb(?:ed|s|ing)?|jump(?:ed|s|ing)?|leapt|spiked|rocketed|"
    r"surg(?:ed?|es|ing)|soar(?:ed|s|ing)?|expand(?:ed|s|ing)?|expansion|added|adding|higher|more|"
    r"above|ahead|advanc(?:ed?|es|ing)|strengthen(?:ed|s|ing)?|rall(?:ied|ies)|widen(?:ed|s|ing)?|"
    r"uptick|uplift|rebound(?:ed|s)?|recover(?:ed|s|y)|boost(?:ed|s)?|exceed(?:ed|s|ing)?|"
    r"accelerat(?:ed?|es|ing)|bigger|larger|greater"
)
_DOWN = (
    r"g(?:ave|ives?|iven|iving)\s+up|negative\s+growth|de-?growth|"
    r"fell|fallen|falls?|falling|down|downward|dropp(?:ed|ing)|drops?|declin(?:ed?|es|ing)|"
    r"decreas(?:ed?|es|ing)|reduc(?:ed?|es|ing|tion)|shr(?:ank|unk|inks?|inking)|slip(?:ped|s|ping)?|"
    r"slid|slides?|sliding|lost|los(?:es?|ing)|contract(?:ed|s|ing|ion)|weaken(?:ed|s|ing)?|"
    r"narrow(?:ed|s|ing)?|cut|cuts|eased|easing|plummeted|collapsed|"
    r"dipp?(?:ed|s|ing)?|tumbl(?:ed?|es|ing)|plung(?:ed?|es|ing)|sank|sunk|lower|lowered|less|fewer|"
    r"below|behind|smaller|softened|slump(?:ed|s)?|shed|erod(?:ed|es)"
)
_GOOD = r"improv(?:ed?|es|ing|ements?)|better"
_BAD = r"worsen(?:ed|s|ing)?|worse|deteriorat(?:ed?|es|ing|ion)"
_WORD = re.compile(
    rf"\b(?:(?P<up>{_UP})|(?P<down>{_DOWN})|(?P<good>{_GOOD})|(?P<bad>{_BAD}))\b", re.IGNORECASE
)
_LOSS = r"loss(?:es)?(?![\s-]+(?:ratios?|making|leaders?)\b)|deficits?|shortfalls?"
# Words that give a direction when Claude names them for a number, but too often mean something
# else to look for them: "10% over budget" and "over the year"
_ALSO = re.compile(
    r"\b(?:(?P<up>over|topp(?:ed|ing)|surpass\w*|outpac\w*|overshot|overspen[dt]|overr[au]n|excess|"
    r"surplus|extra|additional|longer|stronger|swell|swelled|swollen|mounted|built)|"
    rf"(?P<down>{_LOSS}|under|short|shy|off|trail(?:ed|s|ing)?|undershot|underspen[dt]|shorter|"
    r"weaker|cheaper|softer|sav(?:ed?|es|ings?)|trimm(?:ed|ing)|diminish\w*|reced(?:ed|ing)|"
    r"retreat\w*)|"
    # faster growth is more, faster delivery is less time
    r"(?P<either>faster|quicker|slower|slow(?:ed|ing|down)|beat(?:s|en|ing)?|miss(?:ed|es|ing)?|"
    r"outperform\w*|underperform\w*|lagg?(?:ed|s|ing)?))\b",
    re.IGNORECASE,
)
# These name what is measured, so "growth of -10%" is a fall and no contradiction
_NAMES = {"growth", "increase", "rise", "gain", "uplift", "uptick", "expansion",
          "improvement", "improvements"}  # fmt: skip
_COMPARATIVES = {"more", "less", "fewer", "lower", "higher", "greater", "larger", "smaller"}
_NOT_DIRECTION = re.compile(
    r"\b(?:more|less|fewer|lower|higher|greater|larger|smaller)\s+than\s*$|\bup\s+to\b|"
    r"\b(?:break|breaking|broken|breaks|set|end|ended|close|closed|over|follow|sign|signed|top|"
    r"mak(?:e|es|ing)|made|add|adds|added|sum|sums|summed|back|backed|start|write|written)"
    r"[\s-]*(?:up|down)\b",
    re.IGNORECASE,
)
_CLAUSE = re.compile(
    r"[,;:()]|\s[–—-]\s|—|\b(?:while|whilst|but|whereas|although|though|and|after|before|despite|"
    r"compared|versus|against|which|yet)\b",
    re.IGNORECASE,
)

# "Improved" is a rise of the margin and a fall of the return rate
_SUBJECT = re.compile(
    r"\b(?:(?P<more>returns?\s+on\s+\w+|cost[\s-]+(?:efficiency|coverage|recovery))|"
    r"(?P<less>cost[\s-](?:to[\s-])?income|(?:staff|employee|labou?r)\s+turnover|costs?|expens\w+|"
    r"expenditures?|spend(?:ing)?|overheads?|returns?|returned|refunds?|cancel\w+|complaints?|churn|"
    r"attrition|defect\w*|errors?|faults?|fail\w+|delay\w*|late|overdue|arrears|loss(?:es)?|"
    r"deficits?|shortfalls?|gaps?|debts?|borrowings?|leverage|shrinkage|wast(?:e|age)|scrap|"
    r"downtime|outages?|absen\w+|accidents?|incidents?|injur\w+|reject\w*|rework|backlogs?|"
    r"bounce|abandon\w*|defaults?|delinquen\w+|write-?offs?|days|dso|lost|"
    r"(?:lead|response|wait(?:ing)?|cycle|handling|delivery|processing|resolution|idle|set-?up)\s+times?|"
    r"outstanding|unpaid|vacanc\w+|emissions|discounts?)|"
    r"(?P<more_too>sales|revenues?|turnover|profit\w*|margins?|income|earnings|ebitda?|yields?|"
    r"growth|shares?|satisfaction|nps|scores?|ratings?|conversions?|retention|renewals?|"
    r"productivity|utili[sz]ation|occupancy|efficiency|quality|uptime|availability|output|"
    r"volumes?|orders?|units|customers?|bookings?|cash|liquidity|coverage|attainment|accuracy|"
    r"demand|attendance|engagement|traffic|footfall))\b",
    re.IGNORECASE,
)


# Words right before a figure that don't say which way it went: "fell by more than half", "rose by
# just below 10%", and "growth fell to 5%", which is still growth
_NO_WAY = re.compile(
    r"(?:(?:more|less|fewer|lower|higher|greater|larger|smaller)\s+than|above|below|\w+\s+(?:back\s+)?to)"
    r"\s+(?:(?:the|an?|just|only|about|around|nearly|almost|roughly|over|under|below|above)\s+)*",
    re.IGNORECASE,
)


class DirectionWord(NamedTuple):
    word: str
    direction: Direction  # none when it depends on something the text does not say
    start: int


def _turned(direction: Direction) -> Direction:
    return {"up": "down", "down": "up", "none": "none"}[direction]  # type: ignore[return-value]


def _better(text: str, start: int, end: int) -> Direction:
    """Which way is better for what the word at this place speaks about."""
    low, high = clause(text, start, end)
    before = [m for m in _SUBJECT.finditer(text) if low <= m.start() and m.end() <= start]
    after = [m for m in _SUBJECT.finditer(text) if end <= m.start() and m.end() <= high]
    nearest = before[-1:] or after[:1]
    if after and re.search(r"(?:ments?|ion|ing)$", text[start:end], re.IGNORECASE):
        if re.match(r"\s+in\b", text[end:], re.IGNORECASE):
            nearest = after[:1]  # "an improvement in the return rate"
    if nearest:
        # in "late orders" and "lost customers" the first word decides
        first = [m for m in before if m.group("less") and nearest[0].start() - m.end() == 1]
        return "down" if nearest[0].group("less") or first else "up"
    ways = {bool(m.group("less")) for m in _SUBJECT.finditer(text)}
    return "none" if len(ways) != 1 else "down" if ways == {True} else "up"


def direction_words(text: str) -> list[DirectionWord]:
    out = []
    for m in _WORD.finditer(text):
        around = text[max(0, m.start() - 12) : m.end() + 6]
        if m.group().lower() in _COMPARATIVES | {"above", "below"} and re.search(
            r"\bor\s+$", text[: m.start()], re.IGNORECASE
        ):
            continue  # "5% or more"
        if m.group().lower() in _COMPARATIVES:
            if re.match(r"\s+than\b", text[m.end() :], re.IGNORECASE):
                following = text[m.end() :].split()
                if len(following) > 1 and re.match(r"[\W\d]*\[\[|\W*\d", following[1]):
                    continue  # "less than 5%" softens the number; it is not a direction
        elif m.group().lower() in ("up", "down") and _NOT_DIRECTION.search(around):
            continue
        way: Direction = "up" if m.group("up") else "down"
        if m.group("good"):
            way = _better(text, m.start(), m.end())
        elif m.group("bad"):
            way = _turned(_better(text, m.start(), m.end()))
        out.append(DirectionWord(m.group(), way, m.start()))
    return out


def clause(sentence: str, start: int, end: int) -> tuple[int, int]:
    """The part of the sentence between the nearest commas and joining words."""
    low, high = 0, len(sentence)
    for m in _CLAUSE.finditer(sentence):
        if m.end() <= start:
            low = m.end()
        elif m.start() >= end:
            high = m.start()
            break
    return low, high


def _near(sentence: str, start: int, end: int) -> list[DirectionWord]:
    low, high = clause(sentence, start, end)
    return [
        w
        for w in direction_words(sentence)
        if low <= w.start < high and not _NO_WAY.fullmatch(sentence, w.start, max(w.start, start))
    ]


def _open(word: str) -> str:
    return f"“{word}” does not say whether the figure went up or down."


def _gap(w: DirectionWord, start: int, end: int) -> int:
    """How far a word is from the figure."""
    return max(start - w.start - len(w.word), w.start - end)


def _against(near: list[DirectionWord], start: int, end: int, claimed: Direction) -> str:
    """Why these words don't fit a direction, or an empty string."""
    agreeing = [w for w in near if w.direction == claimed != "none"]
    others = [w for w in near if w not in agreeing]
    if not others:
        return ""
    closest = min(others, key=lambda w: _gap(w, start, end))
    if min((_gap(w, start, end) for w in agreeing), default=10**9) <= _gap(closest, start, end):
        return ""
    if closest.direction == "none":
        return _open(closest.word)
    return f"The sentence says “{closest.word}”, and the calculation does not follow that."


def direction_doubt(sentence: str, start: int, end: int, claimed: Direction) -> str:
    """Why the direction Claude gave can't be trusted for this number, or an empty string."""
    if near := _near(sentence, start, end):
        return _against(near, start, end, claimed)
    if claimed == "none" and (words := direction_words(sentence)):
        return f"The sentence says “{words[0].word}”, but it is not clear about which number."
    return ""


# Which way a figure went -----------------------------------------------------------------------


class Place(NamedTuple):
    """Where a figure stands: in its sentence, or in a table cell with its labels."""

    text: str
    start: int
    end: int
    labels: tuple[str, ...] | None = None  # the row label and the column header; None in a sentence


class Way(NamedTuple):
    """Which way the report says a figure went."""

    direction: Direction = "none"
    doubts: tuple[str, ...] = ()
    clear: bool = True  # if it is not clear, only the sizes can be compared
    own_sign: bool = False  # the figure itself has a plus or a minus


_ARROWS: dict[Direction, str] = {"up": "▲↑↗⬆🔺⇧", "down": "▼↓↘⬇🔻▽⇩"}
ALL_ARROWS = "".join(_ARROWS.values())
_BESIDE = " \t*_~()\ufe0f"  # what may stand between a figure and its arrow

# In a label only a word that names the change counts. "Lower Parel" and "Fall collection" are names
_LABEL_END = (
    r"(?=\s*(?:$|[^\w\s-]|(?:in|of|by|vs|versus|from|on|over|against|than|since|compared|percent|pct|"
    r"yoy|qoq|mom|year|q[1-4]|h[12]|fy|cy)\b))"
)
_LABEL_DOWN = re.compile(
    r"(?<!in )\b(?:declines?|decreases?|reductions?|contraction|drop|shortfall|"
    rf"fall(?=\W+(?:in|by|of|from|vs|%)))\b{_LABEL_END}",
    re.IGNORECASE,
)
_LABEL_BELOW = re.compile(
    r"\W*(?:(?:percent|points?|pp|by)\s+)?(?:(?:down|lower|below)\b"
    rf"(?:{_LABEL_END}|\s+(?:plan|budget|target|last|previous|prior)\b)|fewer\s+\w+\W*$)",
    re.IGNORECASE,
)
# "Increase/(decrease)" and "Change (decrease in brackets)" explain the sign
_MEASURE = r"change|movement|variance|difference|growth|increase|rise|gain"
_UP_NAME = rf"\b(?:{_MEASURE}|up|higher|above|over)\b"
_DOWN_NAME = r"\b(?:decline|decrease|reduction|drop|fall|down|lower|below|under)\b"
_LABEL_BOTH = re.compile(
    rf"{_UP_NAME}\W*(?:or|and)?\W*{_DOWN_NAME}|{_DOWN_NAME}\W*(?:or|and)?\W*{_UP_NAME}",
    re.IGNORECASE,
)
_LABEL_MEASURE = re.compile(rf"\b(?:{_MEASURE})\b", re.IGNORECASE)
_LABEL_BETTER = re.compile(
    rf"\b(?:improvements?|worsening|deterioration)\b{_LABEL_END}", re.IGNORECASE
)


def _label_says(labels: tuple[str, ...]) -> tuple[Direction, str]:
    """The direction that the labels of a cell give to a figure without a sign, and a doubt."""
    for i, x in enumerate(labels):
        if _LABEL_BOTH.search(x):
            continue
        measured = any(_LABEL_MEASURE.search(y) for y in (*labels[:i], *labels[i + 1 :]))
        if _LABEL_DOWN.search(x):
            why = "The labels of this figure do not agree on which way it went."
            return ("none", why) if measured else ("down", "")
        if _LABEL_BELOW.match(x) and not measured:  # else "Below plan" can be a group of shops
            return "down", ""
    if any(_LABEL_BETTER.search(x) for x in labels):
        for w in direction_words(" ".join(labels)):
            if _LABEL_BETTER.match(w.word):
                return w.direction, "" if w.direction != "none" else _open(w.word)
    return "none", ""


def _arrows(f: Figure, at: Place) -> set[Direction]:
    """The arrows of a figure: in it, or right beside it."""
    beside = at.text[: at.start].rstrip(_BESIDE)[-1:] + at.text[at.end :].lstrip(_BESIDE)[:1]
    return {way for way, signs in _ARROWS.items() if any(c in signs for c in f.text + beside)}


def mentions(at: Place, word: str) -> list[tuple[str, int, int]]:
    """Every place where the sentence, or the cell and its labels, have this word."""
    pattern = re.compile(rf"(?<!\w){re.escape(word)}(?!\w)", re.IGNORECASE)
    texts = (at.text, *(at.labels or ())) if word else ()
    return [(text, *m.span()) for text in texts for m in pattern.finditer(text)]


def _unfounded(at: Place, claimed: Direction, word: str) -> str:
    """Why the word Claude gave does not show its direction, or an empty string."""
    found = mentions(at, word)
    if not found:
        return "The word that gives the direction is not in the sentence."
    says = {
        w.direction
        for text, start, end in found
        for w in direction_words(text)
        if start <= w.start < end
    }
    if not says:
        says = {w.direction for w in direction_words(word)}
        for m in _ALSO.finditer(word):
            says |= {"up", "down"} if m.group("either") else {"up" if m.group("up") else "down"}
        says |= {way for way, signs in _ARROWS.items() if any(c in signs for c in word)}
    if claimed in says:
        return ""
    if _turned(claimed) in says:
        return f"The sentence says “{word}”, and the calculation does not follow that."
    return _open(word)


def which_way(f: Figure, at: Place, claimed: Direction, word: str) -> Way:
    """The one place that decides which way the report says a figure went.

    What the figure itself shows, an arrow or a sign, comes first; then the words beside it; then,
    in a table, its labels. In a sentence Claude says which word belongs to the figure, and code
    checks that. When these don't agree, the direction is not clear.
    """
    table = at.labels is not None
    near = _near(at.text, at.start, at.end)
    if table and not near and not re.search(r"\d", at.text[: at.start] + at.text[at.end :]):
        near = direction_words(at.text)  # "10.0% (down)"
    names = bool(near) and all(w.word.lower() in _NAMES and w.direction == "up" for w in near)
    doubts: tuple[str, ...] = ()
    if claimed != "none" and (why := _unfounded(at, claimed, word)):
        claimed, doubts = "none", (why,)
    label, label_doubt = _label_says(at.labels) if at.labels and not near else ("none", "")

    # an arrow or a sign
    arrows = _arrows(f, at)
    minus, plus = (f.value or 0) < 0, f.text.lstrip("*_ ").startswith("+")
    if len(arrows) > 1 or (minus and "up" in arrows) or (plus and "down" in arrows):
        why = "The arrow and the sign of this figure do not agree."
        return Way(doubts=(*doubts, why), clear=False)
    if arrows or minus or plus:
        shown: Direction = "down" if minus or "down" in arrows else "up"
        why = ""
        if near and not names:
            why = _against(near, at.start, at.end, shown) or (
                "" if table else _against(near, at.start, at.end, claimed)
            )
        elif label_doubt or (label == "down" and shown == "up"):
            why = label_doubt or "The label of this figure and its sign do not agree."
        if minus and not arrows and ((near and not names) or label == "down"):
            why = "The figure has a minus sign and a word for its direction."
        if why:
            return Way(doubts=(*doubts, why), clear=False)
        return Way(shown, doubts, own_sign=not arrows)

    if not table:
        if names and claimed == "none":
            claimed = "up"
        why = direction_doubt(at.text, at.start, at.end, claimed)
        if why or (doubts and claimed == "none"):
            return Way(doubts=(*doubts, why) if why else doubts, clear=False)
        return Way(claimed, doubts)

    # a table cell: Claude is asked not to give a direction here
    said, why = label, label_doubt
    if near:
        closest = min(near, key=lambda w: _gap(w, at.start, at.end))
        said, why = closest.direction, "" if closest.direction != "none" else _open(closest.word)
    if claimed not in ("none", said) and not why:
        if said == "none" and word.lower() in at.text.lower():
            said = claimed
        elif not (said == "none" and claimed == "up"):
            why = "The table and the calculation do not agree on which way this figure went."
    if why:
        return Way(doubts=(*doubts, why), clear=False)
    return Way(said, doubts)


# "5 fewer orders" and "5 lakh higher than in Q1", but not "5 larger orders"
_BY_HOW_MUCH = re.compile(
    r"\s+(more|less|fewer|above|below|(?:higher|lower|greater|larger|smaller)(?=\s+than\b|\W*$|[.,;:)]))\b",
    re.IGNORECASE,
)


def beside(at: Place, hedge: str = "") -> DirectionWord | None:
    """The direction word that belongs to a figure and to nothing else: "fell by 5", "5 fewer"."""
    before = at.text[: at.start]
    if hedge:
        before = re.sub(rf"{re.escape(hedge)}\s*(?:the|an?)?\s*$", "", before, flags=re.IGNORECASE)
    words = direction_words(before)
    if words and re.fullmatch(r"\s*(?:by\s*)?", before[words[-1].start + len(words[-1].word) :]):
        # "5% above ₹30 lakh" compares with the amount
        return words[-1] if words[-1].word.lower() not in ("above", "below") else None
    after = _BY_HOW_MUCH.match(at.text, at.end)
    return next((w for w in direction_words(at.text) if after and w.start == after.start(1)), None)


# A "not" before a figure -------------------------------------------------------------------------

_NOT = r"(?:not|never|hardly|no\s+longer|cannot|\w+n['’]t)"
# "was not ₹33 lakh", "₹33 lakh, not ₹34 lakh"
_NOT_THIS = re.compile(
    rf"\b{_NOT}\s+(?:(?:yet|quite|exactly|really|actually|even|nearly|about|around|the|an?|at|by|in|to|"
    r"be|been|have)\s+)*$",
    re.IGNORECASE,
)
# "didn't rise 10%", "failed to cross ₹30 lakh", "without falling by 5%"
_NOT_DONE = re.compile(
    rf"(?:\b{_NOT}|\b(?:fail(?:ed|s|ing)?|unable)\s+to|\b(?:without|instead\s+of|rather\s+than))\s+"
    r"(?:(?:\w+ly|quite|even|yet|always|ever|much)\s+)?(?P<verb>(?!only\b)[\w-]+)"
    r"(?P<rest>(?:\s+(?!(?:and|or|but|that|which|who|while|as|because|so|than|when|after|before)\b)"
    r"[\w'’-]+){0,3})\s*$",
    re.IGNORECASE,
)
_GETS_THERE = re.compile(
    r"(?:reach|hit|total|come|came|coming|amount|equal|make|made|making|earn|sell|sold|get|got|change|"
    r"move|exceed|cross|pass|top|touch|meet|met|see|saw|achieve|manage)"
    r"(?:e?d|e?s|ing)?",
    re.IGNORECASE,
)


def denied(at: Place, hedge: str = "") -> str:
    """The words that say that this is not the figure, such as "didn't rise"."""
    before = at.text[: at.start]
    if at.labels is not None or re.search(rf"\b(?:{_NOT}|no)\b", hedge, re.IGNORECASE):
        return ""  # "not above" is a limit, and it was read as one
    m = _NOT_THIS.search(before)
    if not m:
        m = _NOT_DONE.search(before)
        if not m or direction_words(m.group("rest")):
            return ""
        if not direction_words(m.group("verb")) and not _GETS_THERE.fullmatch(m.group("verb")):
            return ""
    return " ".join(m.group().split())


# Losses ----------------------------------------------------------------------------------------

_LOSS_WORD = re.compile(rf"\b(?:{_LOSS})\b", re.IGNORECASE)
_LOSS_AFTER = re.compile(
    rf"\s*(?:(?:net|gross|operating|trading|pre-?tax|after-?tax)\s+)*(?:{_LOSS})\b", re.IGNORECASE
)
_LOSS_IN_DATA = re.compile(
    r"(?<![A-Za-z])(?i:loss|lost|deficit|shortfall|shrink|damage|write.?off)|[a-z]Loss"
)
_NOT_THE_LOSS = re.compile(
    r"\b(?:after|before|despite|excluding|without|net\s+of|(?:profits?|income)\s*(?:and|or|/))\s+(?:\w+\s+){0,2}$",
    re.IGNORECASE,
)
_AMOUNT = re.compile(
    r"\b(?:profits?|sales|revenues?|income|costs?|turnover|margins?|earnings|surplus|gains?|orders|"
    r"units|prices?|spend(?:ing)?|value)\b",
    re.IGNORECASE,
)
_SIZE_WORD = re.compile(r"(?:narrow|widen)\w*", re.IGNORECASE)
_GAP = re.compile(r"\b(?:gaps?|spreads?)\b", re.IGNORECASE)
POSITIVE_LOSS = "The report speaks of a loss, but the data gives a positive amount."


def names_loss(at: Place) -> bool:
    """Whether the figure is a loss. Then it is printed without the minus sign it has in the data."""
    if any(_LOSS_WORD.search(x) and not _AMOUNT.search(x) for x in at.labels or ()):
        return True
    if _LOSS_AFTER.match(at.text, at.end):
        return True
    low, _ = clause(at.text, at.start, at.end)
    found = [m for m in _LOSS_WORD.finditer(at.text, low, at.start)]
    return bool(
        found
        and not _AMOUNT.search(at.text, found[-1].end(), at.start)
        and not _NOT_THE_LOSS.search(at.text[: found[-1].start()])
    )


def is_loss_word(word: str) -> bool:
    return _LOSS_WORD.search(word) is not None


def holds_losses(name: str) -> bool:
    """Whether a column or a value is about losses, so that a loss is positive in the data."""
    return _LOSS_IN_DATA.search(name) is not None


def below_zero(at: Place, now: Decimal, before: Decimal) -> tuple[bool, str]:
    """A loss that goes from -10 to -5 "narrowed by 5", although the amount rose. Says whether the
    difference has to be turned round for that, and why it is doubtful."""
    loss = names_loss(at)
    size = any(_SIZE_WORD.fullmatch(w.word) for w in _near(at.text, at.start, at.end))
    if now >= 0 and before >= 0:
        return False, POSITIVE_LOSS if loss else ""
    if not loss and not size:
        return False, ""
    if max(now, before) <= 0 and (loss or _GAP.search(at.text)):
        return True, ""
    return False, "The amounts in the data are below zero, so it is not clear which way it went."


# Comparing -----------------------------------------------------------------------------------


def in_printed_unit(f: Figure, value: Decimal, formula: Formula, dimension: str) -> Decimal:
    """A result (money in single units, shares as fractions) in the unit the report uses."""
    if f.claim in ("change", "times") and formula == "change":
        return value + 1  # "doubled" is a/b = 2, which is a change of 100%
    if f.unit == "multiple" and formula == "change":
        return value + 1
    fraction = dimension in ("ratio", "percent")
    if f.unit in ("percent", "points"):
        return value * 100 if fraction else value
    if f.unit == "bps":
        return value * 10_000 if fraction else value * 100
    return value / f.scale


def half_digit(f: Figure) -> Decimal:
    """Half of the last printed digit."""
    if f.kind == "fraction":
        return Decimal("0.5") / f.denominator
    return Decimal("0.5").scaleb(-f.decimals)


def round_to(x: Decimal, decimals: int, rounding: str = ROUND_HALF_UP) -> Decimal:
    with localcontext() as context:  # quantize fails if the result needs more digits than this
        context.prec = max(context.prec, x.adjusted() + decimals + 2)
        return x.quantize(Decimal(1).scaleb(-decimals), rounding=rounding)


def rounds_to(f: Figure, p: Decimal, x: Decimal) -> bool:
    if f.kind == "claim":  # "a third" has no digits
        return abs(x - p) <= CLOSE * abs(x)
    return abs(x - p) <= half_digit(f)


def _trailing_zeros(p: Decimal) -> int:
    text = f"{abs(p):f}"
    return len(text) - len(text.rstrip("0")) if p else 0


_OTHER_SIDE: dict[Hedge, Hedge] = {
    "under": "over", "over": "under", "at_most": "at_least", "at_least": "at_most",
}  # fmt: skip


def compare(f: Figure, p: Decimal, x: Decimal, about: Decimal = CLOSE) -> Outcome:
    """The table of rules. Both values carry their sign."""
    if p and x and (p < 0) != (x < 0):
        fits = compare(f, abs(p), abs(x), about).level != "fail"
        cause = "wrong direction" if fits else ""
        return Outcome("fail", "The direction is the other way round.", cause)
    if f.hedge and f.hedge_unsure:
        exact = compare(f.model_copy(update={"hedge": ""}), p, x, about)
        limit = compare(f.model_copy(update={"hedge_unsure": False}), p, x, about)
        if exact.level != "fail" or limit.level == "fail":
            return exact
        word = f.hedge_word
        return Outcome(
            "check", f"It fits only if “{word}” gives a limit here, not the figure itself."
        )
    # with equal signs the rules speak about size: "fell nearly 6%" is about the 6
    p, x = abs(p), abs(x)
    close = abs(x - p) <= CLOSE * x
    near = abs(x - p) <= about * x  # what "about" means can be agreed in setup.yaml

    if f.hedge == "about":
        if near:
            return Outcome("pass")
        if rounds_to(f, p, x):
            return Outcome(
                "check",
                f"It rounds to the printed figure but is not close to it, although the report says “{f.hedge_word}”.",
            )
        return Outcome(
            "fail",
            f"It is not within {(about * 100).normalize():f}%, although the report says “{f.hedge_word}”.",
        )
    if f.hedge:
        # "more than halved" is a bigger fall, so less than half is left
        fall = f.claim == "change" and p < 1
        hedge = _OTHER_SIDE[f.hedge] if fall else f.hedge
        allowed = {"under": x < p, "at_most": x <= p, "over": x > p, "at_least": x >= p}[hedge]
        if not allowed:
            side = "below" if hedge in ("under", "at_most") else "above"
            what = f"what is left is not {side} half" if fall else f"the figure is not {side} it"
            return Outcome("fail", f"The report says “{f.hedge_word}”, but {what}.")
        if near:
            return Outcome("pass")
        return Outcome(
            "check", f"The report says “{f.hedge_word}”, which is true but far from the figure."
        )

    whole_multiple = f.unit == "multiple" and f.decimals == 0
    if f.kind == "claim" or whole_multiple:
        if close:
            return Outcome("pass")
        return Outcome("fail", "It is not within 5% of what the word says.")

    if rounds_to(f, p, x):
        if (f.scale != 1 or f.kind == "fraction") and not close:
            return Outcome("check", "The printed figure is rounded a lot.")
        return Outcome("pass")
    zeros = _trailing_zeros(p)
    if (
        f.scale == 1
        and f.decimals == 0
        and zeros >= 3
        and abs(x - p) <= Decimal(5).scaleb(zeros - 1)
    ):
        return Outcome("check", "It matches only when rounded to the zeros in the printed figure.")
    cause = ""
    if f.kind == "number" and round_to(x, f.decimals, ROUND_DOWN) == p:
        cause = "cut off instead of rounded"
    return Outcome("fail", "", cause)


def compare_range(low: Figure, high: Figure, x: Decimal, down: bool = False) -> Outcome:
    """`down` for "fell 10-12%": the printed ends have no sign, but x is below zero."""
    if low.value is None or high.value is None:
        return Outcome("fail")
    a, b = sorted((low.value * low.scale, high.value * high.scale))
    x = (-x if down else x) * high.scale
    if a <= x <= b:
        return Outcome("pass")
    if a <= -x <= b:
        return Outcome("fail", "The direction is the other way round.", "wrong direction")
    return Outcome("fail", "It is outside the printed range.")


def digits_swapped(f: Figure, p: Decimal, x: Decimal) -> bool:
    """Whether the printed digits are the right ones with two neighbours swapped."""
    printed = f"{abs(p):.{f.decimals}f}"
    right = f"{abs(round_to(x, f.decimals)):f}"
    if len(printed) != len(right) or len(printed.replace(".", "")) < 2:
        return False
    a, b = printed.replace(".", ""), right.replace(".", "")
    wrong = [i for i in range(len(a)) if a[i] != b[i]]
    return (
        len(wrong) == 2
        and wrong[1] == wrong[0] + 1
        and a[wrong[0]] == b[wrong[1]]
        and a[wrong[1]] == b[wrong[0]]
    )
