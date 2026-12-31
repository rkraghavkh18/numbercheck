"""What the person decided while reviewing. None of it can turn a figure into Correct by itself.

A confirmed term settles which reading counts. A changed term is calculated again, and every figure
it touches carries a label from then on. An overruled figure keeps its verdict next to the note.
"""

from __future__ import annotations

import hashlib
from typing import Literal, NamedTuple

from pydantic import BaseModel, ValidationError

from .definitions import Definition, definition_of, each_part, redefine, term_key
from .engine import FigureResult
from .recipe import Part, Recipe


class TermDecision(BaseModel):
    key: str  # of the term and the meaning Claude gave it
    meaning: Definition  # what was agreed, with who and when
    changed: bool


class Seen(BaseModel):
    """The result that a person had in front of them. A decision is about this one only."""

    headline: str  # the verdict and what the data gives
    calculation: str

    def key(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()[:16]


def seen(result: FigureResult) -> Seen:
    return Seen(headline=result.headline, calculation=result.reading_key)


class Mark(BaseModel):
    reviewed_by: str = ""
    reviewed_at: str = ""
    reviewed_result: Seen | None = None  # None in files of an earlier version
    overruled: str = ""  # the note, which is required
    overruled_by: str = ""
    overruled_at: str = ""
    overruled_result: Seen | None = None


class Earlier(BaseModel):
    """A decision about a result that has changed since. It is shown and does not count."""

    what: Literal["reviewed", "overruled"]
    who: str
    at: str
    note: str = ""
    result: str = ""  # what it was then; empty when an earlier version did not record it


class Standing(Mark):
    """A mark as it stands next to the present result."""

    earlier: list[Earlier] = []


def standing(marks: dict[str, Mark], results: list[FigureResult]) -> dict[str, Standing]:
    out = {}
    for f in results:
        if (mark := marks.get(f.id)) is None:
            continue
        now = out[f.id] = Standing(**mark.model_dump())
        if mark.reviewed_by and not _still_about(f, mark.reviewed_result):
            now.earlier.append(
                Earlier(what="reviewed", who=mark.reviewed_by, at=mark.reviewed_at,
                        result=_was(mark.reviewed_result))
            )  # fmt: skip
            now.reviewed_by = now.reviewed_at = ""
        if mark.overruled and not _still_about(f, mark.overruled_result):
            now.earlier.append(
                Earlier(what="overruled", who=mark.overruled_by, at=mark.overruled_at,
                        note=mark.overruled, result=_was(mark.overruled_result))
            )  # fmt: skip
            now.overruled = now.overruled_by = now.overruled_at = ""
    return out


def _still_about(f: FigureResult, result: Seen | None) -> bool:
    # an older mark doesn't say what it was about, so after a change nobody can know
    return not f.changed_after_result if result is None else result == seen(f)


def _was(result: Seen | None) -> str:
    return result.headline if result else ""


class Review(BaseModel):
    reviewer: str = ""
    terms: list[TermDecision] = []
    marks: dict[str, Mark] = {}

    def decision(self, key: str) -> TermDecision | None:
        return next((t for t in self.terms if t.key == key), None)


class Decided(NamedTuple):
    recipes: list[Recipe]
    main: set[str]  # figures that are now calculated in another way than first shown
    changed: set[str]  # these, and figures of which another reading is


def decide(recipes: list[Recipe], review: Review, agreed: set[str]) -> Decided:
    """Apply the person's decisions. `agreed` holds the terms that setup.yaml already settles."""
    changed_terms = {t.key: t.meaning for t in review.terms if t.changed}
    settled = agreed | {t.key for t in review.terms}

    def change(part: Part) -> Part:
        meaning = changed_terms.get(term_key(part))
        return part if meaning is None else redefine(part, meaning)

    out, main, changed = [], set(), set()
    for recipe in recipes:
        if recipe.parts and all(term_key(p) in settled for p in recipe.parts):
            recipe = recipe.model_copy(update={"other_readings": []})
        new = each_part(recipe, change) if changed_terms else recipe
        if _keys(new.parts) != _keys(recipe.parts):
            main.add(recipe.id)
        readings = zip(new.other_readings, recipe.other_readings, strict=True)
        if recipe.id in main or any(_keys(a.parts) != _keys(b.parts) for a, b in readings):
            changed.add(recipe.id)
        out.append(new)
    return Decided(out, main, changed)


def _keys(parts: list[Part]) -> list[str]:
    return [term_key(p) for p in parts]


class Term(BaseModel):
    """One term as it was read, for the list "How we read your terms"."""

    key: str
    name: str
    meaning: Definition  # as it counts now
    first: Definition  # as it was read
    figures: list[str]
    decision: TermDecision | None = None
    from_setup: Definition | None = None
    two_meanings: bool = False  # the same words were read in more than one way


def terms(recipes: list[Recipe], review: Review, agreed: dict[str, Definition]) -> list[Term]:
    """The terms of all main calculations, most used first."""
    found: dict[str, Term] = {}
    for recipe in recipes:
        if recipe.status != "calculate":
            continue
        for part in recipe.parts:
            key = term_key(part)
            if key not in found:
                try:
                    first = definition_of(part)
                except ValidationError:  # such as a sum of no column, which can't be calculated
                    continue
                decision = review.decision(key)
                found[key] = Term(
                    key=key,
                    name=first.name,
                    meaning=decision.meaning if decision else first,
                    first=first,
                    figures=[],
                    decision=decision,
                    from_setup=agreed.get(key),
                )
            if recipe.id not in found[key].figures:
                found[key].figures.append(recipe.id)
    out = sorted(found.values(), key=lambda t: -len(t.figures))
    names = [t.name.casefold() for t in out]
    for t in out:
        t.two_meanings = names.count(t.name.casefold()) > 1
    return out
