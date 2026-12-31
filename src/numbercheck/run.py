"""One whole check, from files to results. The command line, the web app and the MCP server all
go through here."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections.abc import Iterable
from importlib.metadata import version
from typing import Literal

from pydantic import BaseModel, ValidationError

from .blind import (
    ColumnView,
    Cover,
    Mask,
    Names,
    Request,
    agreed_terms,
    column_views,
    describe_data,
    split,
    values_sent,
)
from .claude import Reader, Usage
from .definitions import AGGREGATES, Agreed, Definition, agree, normal
from .engine import (
    Check,
    FigureResult,
    Question,
    SecondRead,
    Summary,
    evaluate,
    open_check,
    summarise,
)
from .errors import NumberCheckError
from .finder import NotFigure
from .origin import Origin
from .prompts import FIRST_READ
from .recipe import Recipe, one_line, tidy
from .review import Review, Term, decide, terms
from .second_read import Opinion, SecondRequest, second_request
from .setup_file import Setup, plain_name
from .store import qi

VERSION = version("numbercheck")
Blindness = Literal["blind", "blindness requested, not guaranteed"]


class SavedOpinion(BaseModel):
    id: str
    key: str  # of the exact question that was answered
    answer: Literal["same", "different", "unsure"]
    reason: str = ""


class Answers(BaseModel):
    """What Claude answered, saved so that a check can be repeated without asking again."""

    format: Literal[1] = 1
    version: str = VERSION
    created: str = ""
    source: Literal["Claude API", "Claude Code", "a separate Claude Code agent without tools"]
    blindness: Blindness
    models: list[str] = []
    fingerprint: str  # of the hidden text and the columns the answers belong to
    recipes: list[Recipe]
    second: list[SavedOpinion] | None = None  # None when there was no second read
    changed: list[str] = []  # numbers whose calculation was changed after a result was shown
    notes: list[str] = []  # what a reader has to know about how the answers came about
    usage: Usage | None = None


class FileUsed(BaseModel):
    name: str
    sha256: str


class CheckResult(BaseModel):
    """Everything about a finished check. This is what --json writes."""

    format: Literal[1] = 1
    tool: Literal["NumberCheck"] = "NumberCheck"
    version: str = VERSION
    created: str
    report: FileUsed
    data: list[FileUsed]
    setup: Setup
    withheld: list[str]
    summary: Summary
    figures: list[FigureResult]
    not_figures: list[NotFigure]
    not_read: list[str]
    notices: list[str]
    questions: list[Question]
    answers: Answers
    review: Review = Review()


class Prepared:
    """Files that were read and a request that has not been sent."""

    def __init__(self, check: Check, withheld: Iterable[tuple[str, str]] = ()) -> None:
        self.check = check
        self.mask = Mask(check.report, check.findings)
        known = {x.start for x in check.findings.unread}
        check.findings.unread += [x for x in self.mask.stray if x.start not in known]
        self.cover = Cover(check.findings.figures)
        self.names = Names(check.tables, self.cover)
        self.withheld = set(withheld)
        columns = {(t.name, c.name) for t in check.tables.values() for c in t.columns}
        for table, column in self.withheld:
            if not any(column == c and table in ("", t) for t, c in columns):
                raise NumberCheckError(f"There is no column “{column}” to hold back.")
        for name in check.setup.withhold:  # a slip here would send what should stay
            found = {(t, c) for t, c in columns if plain_name(c) == plain_name(name)}
            if not found:
                raise NumberCheckError(
                    f"The setup holds back the column “{name}”, but the data has no such column. "
                    "Correct the name in the setup, or take it out."
                )
            self.withheld |= found
        names = {plain_name(c) for _, c in columns}
        for name in check.setup.amounts.columns:  # a slip here would read amounts in a wrong scale
            if plain_name(name) not in names:
                raise NumberCheckError(
                    f"The setup says what the amounts in the column “{name}” are in, but the data "
                    "has no such column. Correct the name in the setup, or take it out."
                )

    @property
    def request(self) -> Request:
        return Request(
            instructions=FIRST_READ,
            data=describe_data(self.check.calculator, self.check.setup, self.withheld, self.cover),
            parts=split(self.mask, self.check.findings),
        )

    @property
    def columns(self) -> list[ColumnView]:
        """Every column as Claude would see it."""
        return column_views(self.check.calculator, self.withheld, self.cover)

    @property
    def notices(self) -> list[str]:
        """What is odd about the files, and agreed meanings that can't be used with this data."""
        out = list(self.check.notices)
        for d in self.check.setup.definitions:
            if d.table and d.table not in self.check.tables:
                out.append(
                    f"The setup says what “{one_line(d.name, 60)}” means in the table "
                    f"“{one_line(d.table, 60)}”. The data has no such table, so that meaning was "
                    "not used."
                )
        return out

    def origin(self, agreed: Iterable[Definition]) -> Origin:
        sent = {(v.table, v.name) for v in self.columns if v.values_sent}
        listed = {
            (t.name, c.name, v)
            for t in self.check.tables.values()
            for c in t.columns
            if (t.name, c.name) in sent
            for v in c.values
        }
        # what a column is called is no reason to pick single rows, so only the report counts
        return Origin(self.check, self.mask, listed, agreed)

    def read(self, recipes: list[Recipe]) -> Agreed:
        """Claude's recipes with the real names, and with the meanings from setup.yaml."""
        real = [tidy(self.names.restore(r)) for r in recipes]
        said = {id: self.check.said(f) for id, f in self.check.figures.items()}
        return agree(real, self.check.setup.definitions, self.check.tables, said)

    def second_request(self, recipes: list[Recipe]) -> SecondRequest:
        check = self.check
        known = agreed_terms(check.calculator, check.setup, self.withheld, self.cover)
        own = {r.id: _written(self.names.restore(r)) for r in recipes}
        read = self.read(recipes).recipes
        return second_request(check, self.mask, read, known, self.cover, self.columns, own)

    def terms(self, answers: Answers, review: Review) -> list[Term]:
        """How the report's terms were read, for the person to confirm or change."""
        read = self.read(answers.recipes)
        return terms(read.recipes, review, read.keys)

    def not_given(self, text: str, recipes: list[Recipe]) -> list[str]:
        """The values from the data in a text that Claude was not given and did not write itself,
        the longest first. They come from an agreed meaning or from a likely cause."""
        calc = self.check.calculator
        sent = values_sent(calc, self.columns)
        given = {v for values in sent.values() for v in values}
        for r in recipes:
            given |= _written(self.names.restore(r))
        found = {v for r in self.read(recipes).recipes for v in _written(r)}
        for t in calc.tables.values():
            for c in t.columns:
                if c.kind == "text" and (t.name, c.name) not in sent:
                    name = qi(c.name)
                    rows = calc.store.rows(
                        f"SELECT DISTINCT {name} FROM {qi(t.name)} WHERE contains(?, {name})",  # noqa: S608 - quoted names
                        [text],
                    )
                    # "5" would be found in every other result
                    found |= {v for (v,) in rows if re.search(r"[^\W\d_]", v) or len(v) >= 4}
        return sorted(found - given, key=lambda v: (-len(v), v))

    def close(self) -> None:
        self.check.close()


def _written(recipe: Recipe) -> set[str]:
    """The filter values that Claude wrote itself."""
    return {v for p in recipe.parts for f in p.filters for v in f.values if isinstance(v, str)}


def prepare(
    report: tuple[str, bytes],
    data: list[tuple[str, bytes]],
    setup: Setup | None = None,
    withheld: Iterable[tuple[str, str]] = (),
) -> Prepared:
    check = open_check(report, data, setup)
    try:
        return Prepared(check, withheld)
    except BaseException:
        check.close()
        raise


def now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def saved(request: SecondRequest, opinions: list[Opinion]) -> list[SavedOpinion]:
    keys = {q.id: q.key() for q in request.questions}
    return [
        SavedOpinion(id=o.id, key=keys[o.id], answer=o.answer, reason=one_line(o.reason, 300))
        for o in opinions
        if o.id in keys
    ]


def ask(prepared: Prepared, reader: Reader, *, second: bool) -> Answers:
    """One read, and a second one if it is wanted. Nothing is sent before this is called."""
    request = prepared.request
    recipes = reader.read(request)
    opinions = None
    if second:
        questions = prepared.second_request(recipes)
        opinions = saved(questions, reader.compare(questions)) if questions.questions else []
    return Answers(
        created=now(),
        source="Claude API",
        blindness="blind",
        models=reader.usage.models,
        fingerprint=request.fingerprint(),
        recipes=recipes,
        second=opinions,
        usage=reader.usage,
    )


def finish(prepared: Prepared, answers: Answers, review: Review | None = None) -> CheckResult:
    """All arithmetic and every verdict. No network, no Claude."""
    review = review or Review()
    check = prepared.check
    if answers.fingerprint != prepared.request.fingerprint():
        raise NumberCheckError(
            "These answers were recorded for another report, other data or other settings, so "
            "they can't be used here."
        )
    read = prepared.read(answers.recipes)
    decided = decide(read.recipes, review, set(read.keys))
    recipes = decided.recipes
    second: dict[str, tuple[SecondRead, str]] | None = None
    if answers.second is not None:
        given = {(o.id, o.key): o for o in answers.second}
        second = {}
        for q in prepared.second_request(answers.recipes).questions:
            o = given.get((q.id, q.key()))
            second[q.id] = (o.answer, o.reason) if o else ("missing", "")
        for id in decided.main:  # the second read was about the calculation before the change
            second[id] = ("same", "")
    doubts = dict(read.doubts)
    confirmed = [*check.setup.definitions, *(t.meaning for t in review.terms)]
    for id, found in prepared.origin(confirmed).doubts(recipes).items():
        doubts[id] = [*doubts.get(id, []), *found]
    results = evaluate(check, recipes, second, doubts)
    changed = {*decided.changed, *answers.changed}
    # the two ends of a range are one claim, with one calculation
    changed |= {f.range_with for f in check.findings.figures if f.id in changed and f.range_with}
    for result in results:
        result.changed_after_result = result.id in changed
    return CheckResult(
        created=now(),
        report=FileUsed(name=check.report.name, sha256=check.report.sha256),
        data=[FileUsed(name=f.name, sha256=f.sha256) for f in check.files],
        setup=check.setup,
        withheld=sorted(f"{t}.{c}" if t else c for t, c in prepared.withheld),
        summary=summarise(results),
        figures=results,
        not_figures=check.findings.not_figures,
        not_read=check.not_read,
        notices=[
            *prepared.notices,
            *(answers.usage.problems if answers.usage else []),
            *answers.notes,
        ],
        questions=check.questions(),
        answers=answers,
        review=review,
    )


def next_setup(prepared: Prepared, review: Review) -> Setup:
    """The facts, the held-back columns and the agreed meanings of this check, for the next report."""
    setup = prepared.check.setup
    one_table = len(prepared.check.tables) == 1  # its name often changes from month to month
    new: list[Definition] = []
    for decision in review.terms:
        meaning = decision.meaning
        if one_table:
            meaning = meaning.model_copy(update={"table": ""})
        same = [d for d in new if d.table == meaning.table and d.names & meaning.names]
        if not same:
            new.append(meaning)
        elif any(not _only_function(d, meaning) for d in same):
            raise NumberCheckError(
                f"“{one_line(meaning.name, 60)}” was confirmed with two meanings, so they can't be "
                "saved. Undo one of them under “How we read your terms”."
            )
        elif meaning.function == "sum":  # "average net sales" is still about net sales
            new = [meaning if d in same else d for d in new]
    kept = []
    for old in setup.definitions:
        newer = [d for d in new if d.names & old.names and (not old.table or d.table == old.table)]
        for d in newer:  # the words that were agreed to mean the same still do
            known = {*d.names, *(n for other in new for n in other.names)}
            words = [w for w in [old.name, *old.synonyms] if normal(w) not in known]
            new[new.index(d)] = d.model_copy(update={"synonyms": [*d.synonyms, *words]})
        if not newer:
            kept.append(old)
    withhold = list(dict.fromkeys([*setup.withhold, *sorted(c for _, c in prepared.withheld)]))
    known_columns = {x.casefold() for x in setup.withhold}
    return setup.model_copy(
        update={
            "definitions": [*kept, *new],
            "withhold": [
                x for x in withhold if x in setup.withhold or x.casefold() not in known_columns
            ],
        }
    )


def _only_function(a: Definition, b: Definition) -> bool:
    """Whether two meanings differ at most in how the column is summed up."""
    skip = {"function", "synonyms", "name", "confirmed_by", "confirmed_on"}
    if a.model_dump(exclude=skip) != b.model_dump(exclude=skip):
        return False
    return a.function == b.function or {a.function, b.function} <= set(AGGREGATES)


def read_answers(content: bytes) -> Answers:
    try:
        return Answers.model_validate(json.loads(content))
    except (ValueError, RecursionError, ValidationError) as exc:
        raise NumberCheckError("This is not a file with recorded answers.") from exc


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
