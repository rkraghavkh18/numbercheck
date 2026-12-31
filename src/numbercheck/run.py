"""One whole check, from files to results. The command line, the web app and the MCP server all
go through here."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Iterable
from importlib.metadata import version
from typing import Literal

from pydantic import BaseModel, ValidationError

from .blind import Mask, Names, Request, column_views, describe_data, split
from .claude import Reader, Usage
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
from .prompts import FIRST_READ
from .recipe import Recipe, one_line, tidy
from .second_read import Opinion, SecondRequest, second_request
from .setup_file import Setup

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


class Prepared:
    """Files that were read and a request that has not been sent."""

    def __init__(self, check: Check, withheld: Iterable[tuple[str, str]] = ()) -> None:
        self.check = check
        self.mask = Mask(check.report, check.findings)
        known = {x.start for x in check.findings.unread}
        check.findings.unread += [x for x in self.mask.stray if x.start not in known]
        self.names = Names(check.tables)
        self.withheld = set(withheld)
        for table, column in self.withheld:
            if not any(
                v.name == column and table in ("", v.table)
                for v in column_views(check.calculator, set())
            ):
                raise NumberCheckError(f"There is no column “{column}” to hold back.")

    @property
    def request(self) -> Request:
        return Request(
            instructions=FIRST_READ,
            data=describe_data(self.check.calculator, self.check.setup, self.withheld),
            parts=split(self.mask, self.check.findings),
        )

    def real(self, recipes: list[Recipe]) -> list[Recipe]:
        return [tidy(self.names.restore(r)) for r in recipes]

    def second_request(self, recipes: list[Recipe]) -> SecondRequest:
        return second_request(self.check, self.mask, self.real(recipes))

    def close(self) -> None:
        self.check.close()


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


def ask(prepared: Prepared, reader: Reader, second: bool = True) -> Answers:
    """Both reads. Nothing is sent before this is called."""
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


def finish(prepared: Prepared, answers: Answers) -> CheckResult:
    """All arithmetic and every verdict. No network, no Claude."""
    check = prepared.check
    if answers.fingerprint != prepared.request.fingerprint():
        raise NumberCheckError(
            "These answers were recorded for another report, other data or other settings, so "
            "they can't be used here."
        )
    recipes = prepared.real(answers.recipes)
    second: dict[str, tuple[SecondRead, str]] | None = None
    if answers.second is not None:
        given = {(o.id, o.key): o for o in answers.second}
        second = {}
        for q in prepared.second_request(answers.recipes).questions:
            o = given.get((q.id, q.key()))
            second[q.id] = (o.answer, o.reason) if o else ("missing", "")
    results = evaluate(check, recipes, second)
    for result in results:
        result.changed_after_result = result.id in answers.changed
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
        notices=check.notices + (answers.usage.problems if answers.usage else []),
        questions=check.questions(),
        answers=answers,
    )


def read_answers(content: bytes) -> Answers:
    try:
        return Answers.model_validate(json.loads(content))
    except (ValueError, RecursionError, ValidationError) as exc:
        raise NumberCheckError("This is not a file with recorded answers.") from exc


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()
