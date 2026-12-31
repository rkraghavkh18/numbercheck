"""What the person decided while reviewing. None of it can turn a figure into Correct by itself.

A confirmed term settles which reading counts. A changed term is calculated again, and every figure
it touches carries a label from then on. An overruled figure keeps its verdict next to the note.
"""

from __future__ import annotations

from typing import NamedTuple

from pydantic import BaseModel

from .definitions import Definition, definition_of, each_part, redefine, term_key
from .recipe import Part, Recipe


class TermDecision(BaseModel):
    key: str  # of the term and the meaning Claude gave it
    meaning: Definition  # what was agreed, with who and when
    changed: bool


class Mark(BaseModel):
    reviewed_by: str = ""
    reviewed_at: str = ""
    overruled: str = ""  # the note, which is required
    overruled_by: str = ""
    overruled_at: str = ""


class Review(BaseModel):
    reviewer: str = ""
    terms: list[TermDecision] = []
    marks: dict[str, Mark] = {}

    def decision(self, key: str) -> TermDecision | None:
        return next((t for t in self.terms if t.key == key), None)


class Decided(NamedTuple):
    recipes: list[Recipe]
    changed: set[str]  # figures that are now calculated in another way than first shown


def decide(recipes: list[Recipe], review: Review, agreed: set[str]) -> Decided:
    """Apply the person's decisions. `agreed` holds the terms that setup.yaml already settles."""
    changed_terms = {t.key: t.meaning for t in review.terms if t.changed}
    settled = agreed | {t.key for t in review.terms}

    def change(part: Part) -> Part:
        meaning = changed_terms.get(term_key(part))
        return part if meaning is None else redefine(part, meaning)

    out, changed = [], set()
    for recipe in recipes:
        new = each_part(recipe, change) if changed_terms else recipe
        if [term_key(p) for p in new.parts] != [term_key(p) for p in recipe.parts]:
            changed.add(recipe.id)
        if recipe.parts and all(term_key(p) in settled for p in recipe.parts):
            new = new.model_copy(update={"other_readings": []})
        out.append(new)
    return Decided(out, changed)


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
                first = definition_of(part)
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
