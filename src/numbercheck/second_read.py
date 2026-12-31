"""The second read: does each calculation say the same thing as its sentence?

It sees the hidden sentence next to the explanation the program wrote, without any result. It can
only take Correct away; nothing here can give it.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import limits
from .blind import (
    ColumnView,
    Cover,
    Mask,
    definitions,
    marker,
    title,
    values_sent,
    without_values,
)
from .definitions import each_part
from .document import Span
from .engine import Check
from .explain import reading_text
from .prompts import SECOND_READ
from .recipe import Recipe


class Opinion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    answer: Literal["same", "different", "unsure"]
    reason: str = Field(description="One short sentence, or an empty string for same.")


class Opinions(BaseModel):
    model_config = ConfigDict(extra="forbid")

    opinions: list[Opinion]


class Question(BaseModel):
    id: str
    text: str

    def key(self) -> str:
        """Ties an answer to the exact wording it was given for."""
        return hashlib.sha256(self.text.encode()).hexdigest()[:16]


class SecondRequest(BaseModel):
    """Everything that would be sent for the second read, exactly."""

    instructions: str = SECOND_READ
    context: str
    questions: list[Question]

    def parts(self) -> list[list[Question]]:
        size = limits.QUESTIONS_PER_PART
        return [self.questions[i : i + size] for i in range(0, len(self.questions), size)]

    def message(self, questions: list[Question]) -> str:
        body = "\n\n".join(q.text for q in questions)
        return (
            f"<untrusted_report>\n{self.context}\n\n{body}\n</untrusted_report>\n\n"
            f"Answer for each of these markers: {', '.join(q.id for q in questions)}"
        )


def second_request(
    check: Check, mask: Mask, recipes: list[Recipe], agreed: list[str], cover: Cover,
    columns: list[ColumnView], own: dict[str, set[str]],
) -> SecondRequest:  # fmt: skip
    """`own` holds the filter values that Claude wrote for each number. Any other comes from an
    agreed meaning, and is only written out when its column's values are sent."""
    report = check.report

    def hidden(span: Span) -> str:
        return " ".join(mask.text(span.start, span.end).split())

    # stands for a hidden number while the rest is escaped; no file can hold it by chance or guess
    place = secrets.token_hex(16)

    def ref(id: str) -> str:
        return f"{place}{id}{place}"

    def shown(id: str) -> str:
        f = check.figures.get(id)
        return mask.text(f.start, f.end) if f else "an unknown number"

    sent = values_sent(check.calculator, columns)
    out = []
    for recipe in recipes:
        f = check.figures.get(recipe.id)
        if f is None or recipe.status != "calculate":
            continue
        if f.row >= 0:
            table = report.blocks[f.block]
            first, cells = table.rows[0], table.rows[f.row]
            header = hidden(first[f.column]) if 0 < f.column < len(first) else ""
            sentence = (
                f"Table cell {hidden(cells[f.column])} in the row “{hidden(cells[0])}” and the "
                f"column “{header}”. The table is headed “{hidden(first[0])}”."
            )
        else:
            sentence = hidden(f.sentence)
        # every second piece is the id of a hidden number, between two of the placeholders
        known = each_part(recipe, lambda p, id=f.id: without_values(p, sent, own.get(id, ())))  # type: ignore[misc]
        pieces = reading_text(known, check.setup, ref, check.tables, brief=True).split(place)
        calculation = "".join(shown(x) if i % 2 else cover.hide(x) for i, x in enumerate(pieces))
        out.append(
            Question(
                id=f.id,
                text=f"{marker(f)}\nSentence: {sentence}\nCalculation: {calculation}",
            )
        )
    heading = title(mask)
    context = [f"Title: {heading}"] if heading else []
    if terms := definitions(mask, check.findings):
        context += ["What the report says about its terms:", *[f"- {d}" for d in terms]]
    if agreed:
        context += ["Meanings that were agreed before; take them as right:", *agreed]
    # without these, "delivered" and "is not Returned" can't be told to be the same or not
    used = {(p.table, f.column) for r in recipes for p in r.parts for f in p.filters}
    if held := [c for c in columns if c.values_sent and (c.table, c.name) in used]:
        context += ["All values of the text columns that the calculations use:"]
        context += [f"- {cover.quoted(c.name)}: {c.described}" for c in held]
    return SecondRequest(context="\n".join(context), questions=out)
