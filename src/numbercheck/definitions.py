"""What the report's terms mean: how Claude read them, and what a person agreed to.

A recipe's part has two kinds of filter. The ones with the role "definition" belong to the term
("net sales" leaves out cancelled invoices); the others are what one sentence asks for (a region, a
quarter). A definition is the term's half: the measure and its own filters.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping
from typing import Any, NamedTuple

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from .data_model import Column, Table
from .recipe import Filter, Function, Operator, Part, Reading, Recipe, Ref, one_line, parse_period

AGGREGATES: tuple[Function, ...] = ("sum", "avg", "min", "max", "median")


class DefinitionFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column: str
    op: Operator
    values: list[str]

    @field_validator("values", mode="before")
    @classmethod
    def _as_text(cls, given: Any) -> Any:
        if not isinstance(given, list):
            return given
        if any(isinstance(v, bool) or v is None for v in given):  # YAML turns No into false
            raise ValueError("put values such as Yes, No, on or null in quotes")
        return [str(v) if isinstance(v, int) else v for v in given]


class Definition(BaseModel):
    """One agreed meaning, as it stands in setup.yaml."""

    model_config = ConfigDict(extra="forbid")

    name: str
    synonyms: list[str] = []
    table: str = ""  # only when the same words mean something else in another table
    function: Function
    column: str | None = None
    combine: str = "none"
    other_column: str | None = None
    filters: list[DefinitionFilter] = []
    confirmed_by: str = ""
    confirmed_on: str = ""

    @model_validator(mode="after")
    def _complete(self) -> Definition:
        if not normal(self.name) or any(not normal(s) for s in self.synonyms):
            raise ValueError("a definition needs a name in words")
        if self.combine not in ("none", "minus", "times"):
            raise ValueError("combine must be none, minus or times")
        if (self.column is None) != (self.function == "count_rows"):
            raise ValueError("name a column, except for count_rows")
        if (self.other_column is None) != (self.combine == "none"):
            raise ValueError("other_column goes together with combine")
        if any(not f.values for f in self.filters):
            raise ValueError("a filter needs at least one value")
        return self

    @property
    def names(self) -> set[str]:
        return {normal(self.name), *map(normal, self.synonyms)}

    def part(self, table: str = "") -> Part:
        """The definition as a recipe part, for showing or for calculating."""
        return Part.model_validate(
            {
                "name": "a",
                "term": self.name,
                "table": self.table or table,
                "function": self.function,
                "column": self.column,
                "combine": self.combine,
                "other_column": self.other_column,
                "filters": [{**f.model_dump(), "role": "definition"} for f in self.filters],
            }
        )


def normal(term: str) -> str:
    return " ".join(re.sub(r"[^\w%&+]+", " ", term.casefold()).split())


def is_meaning(f: Filter) -> bool:
    """Whether a filter belongs to the term. Dates and hidden numbers always belong to the
    sentence: a period changes every month, and a limit such as "above ₹50 lakh" is its own."""
    return f.role == "definition" and not any(
        isinstance(v, Ref) or parse_period(v) for v in f.values
    )


def _filter_keys(f: Filter) -> set[str]:
    """The same however a condition is written: "is not A or B" is "is not A" and "is not B"."""
    op = "in" if f.op == "=" else f.op
    texts = sorted(str(v) for v in f.values)
    return {
        json.dumps([f.column, op, x]) for x in ([[t] for t in texts] if op == "!=" else [texts])
    }


def term_key(part: Part) -> str:
    """The same for all parts that use one term with one meaning."""
    meaning = sorted({key for f in part.filters if is_meaning(f) for key in _filter_keys(f)})
    content = [normal(part.term), part.table, part.function, part.column, part.combine]
    text = json.dumps([*content, part.other_column, meaning])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def definition_of(part: Part) -> Definition:
    return Definition(
        name=part.term if normal(part.term) else (part.column or "rows"),
        table=part.table,
        function=part.function,
        column=None if part.function == "count_rows" else part.column,
        combine=part.combine if part.other_column else "none",
        other_column=part.other_column if part.combine != "none" else None,
        filters=[
            DefinitionFilter(column=f.column, op=f.op, values=[str(v) for v in f.values])
            for f in part.filters
            if is_meaning(f) and f.values
        ],
    )


def redefine(part: Part, meaning: Definition, function: Function | None = None) -> Part:
    """The part with the agreed meaning, and still with everything its sentence asks for."""
    agreed = meaning.part(part.table)
    filters = list(agreed.filters)
    known = {key for f in filters for key in _filter_keys(f)}
    filters += [f for f in part.filters if not is_meaning(f) and not _filter_keys(f) <= known]
    return agreed.model_copy(
        update={
            "name": part.name,
            "term": part.term,
            "table": part.table,
            "function": function or agreed.function,
            "filters": filters,
        }
    )


def each_part(recipe: Recipe, change: Callable[[Part], Part]) -> Recipe:
    return recipe.model_copy(
        update={
            "parts": [change(p) for p in recipe.parts],
            "other_readings": [
                Reading(why=r.why, formula=r.formula, parts=[change(p) for p in r.parts])
                for r in recipe.other_readings
            ],
        }
    )


def missing_column(meaning: Definition, table: Table) -> str:
    names = [meaning.column, meaning.other_column, *(f.column for f in meaning.filters)]
    return next((n for n in names if n is not None and table.column(n) is None), "")


def _left(filters: list[Filter], column: Column) -> set[str | None] | None:
    """The values of a text column that pass, None standing for an empty cell. No answer when that
    can't be told from the list of its values."""
    if column.kind != "text" or not column.values or len(column.values) != column.distinct:
        return None
    left: set[str | None] = {*column.values, *([None] if column.blanks else [])}
    for f in filters:
        if f.op not in ("=", "in", "!=") or any(isinstance(v, Ref) for v in f.values):
            return None
        if not set(f.values) <= set(column.values):  # perhaps a slip, so it isn't explained away
            return None
        left = left - set(f.values) if f.op == "!=" else left & set(f.values)
    return left


def _same_values(name: str, read: list[Filter], used: list[Filter], table: Table) -> bool:
    """Whether two lists of conditions pick the same rows by this column, as "is Paid" and "is not
    Cancelled" do when it holds nothing else. Picking more or fewer is a conflict to show."""
    column = table.column(name)
    if column is None:
        return False
    one, other = (_left([f for f in x if f.column == name], column) for x in (read, used))
    return one is not None and one == other


def same_condition(name: str, one: list[Filter], other: list[Filter], table: Table) -> bool:
    """Whether two lists of conditions ask the same of a column, perhaps in different words."""
    a, b = ({k for f in x if f.column == name for k in _filter_keys(f)} for x in (one, other))
    return a == b or _same_values(name, one, other, table)


# Meanings agreed before, from setup.yaml ---------------------------------------------------------


class Agreed(NamedTuple):
    recipes: list[Recipe]
    doubts: dict[str, list[str]]  # where an agreed meaning and the sentence do not fit together
    keys: dict[str, Definition]  # the terms that now have an agreed meaning


# words that say when, or how much of it, and never what is measured
_EMPTY = re.compile(
    r"the|our|its|of|in|for|during|total|overall|all|combined|reported|this|last|"
    r"(?:quarter|month|year|annual)(?:ly)?|period|q[1-4]|[1-4]q|h[12]|[12]h|(?:fy|cy)?\d{2}(?:\d{2})?|"
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?"
)


def _has(text: str, words: str) -> bool:
    return bool(words) and f" {words} " in f" {text} "


def _values_of(part: Part, but: set[str]) -> set[str]:
    """The words of the values that a part picks, except in some columns."""
    picked = [v for f in part.filters if f.column not in but and f.op != "!=" for v in f.values]
    return {w for v in picked if isinstance(v, str) for w in normal(v).split()}


def find(definitions: list[Definition], part: Part) -> Definition | None:
    """The agreed meaning of a part's term. "Net sales in Q2" is still net sales, and so is "South
    net sales" when the part picks the South. "Gross sales" is not "sales"."""
    fits = [d for d in definitions if d.table in ("", part.table)]
    whole = normal(part.term)
    core = " ".join(w for w in whole.split() if not _EMPTY.fullmatch(w))

    def known(d: Definition) -> bool:
        if whole in d.names or core in d.names:
            return True
        picked = _values_of(part, {f.column for f in d.filters})
        return any(
            _has(core, name) and set(core.split()) - set(name.split()) <= picked for name in d.names
        )

    exact = [d for d in fits if whole in d.names] or [d for d in fits if known(d)]
    return max(exact, key=lambda d: bool(d.table), default=None)


def _measures(d: Definition, part: Part) -> bool:
    """Whether a part works out the same thing as a definition, apart from its conditions."""
    same = part.function == d.function or {part.function, d.function} <= set(AGGREGATES)
    other = part.other_column if part.combine != "none" else None
    return same and (part.column, part.combine, other) == (d.column, d.combine, d.other_column)


def _meant(definitions: list[Definition], part: Part, said: str, table: Table) -> tuple[Definition | None, str]:  # fmt: skip
    """The agreed meaning that the report's own words ask for, when the part measures the same
    but calls it something else. Where that is not certain, the name that should have been used."""
    text, term = normal(said), normal(part.term)
    nameless = term in ("", normal(part.column or ""))  # then the report's own words must do
    for d in definitions:
        agreed = d.part(part.table).filters
        columns = {f.column for f in agreed}
        if d.table not in ("", part.table) or not _measures(d, part):
            continue
        if all(same_condition(c, part.filters, agreed, table) for c in columns):
            continue  # it is used, whatever it is called
        for name in sorted(d.names, key=len, reverse=True):
            if not _has(text, name) or (_has(text, term) and _has(term, name)):
                continue  # the report says something longer here, such as "gross sales"
            if nameless or _has(name, term):
                if not any(_has(text.replace(name, "|"), x) for x in (term, name.split()[-1])):
                    return d, ""
            elif not _has(text, term) and not any(_apart(c, part.filters, agreed, table) for c in columns):  # fmt: skip
                return None, d.name
    return None, ""


def _apart(name: str, one: list[Filter], other: list[Filter], table: Table) -> bool:
    """Whether two lists of conditions have no row in common, as "is Cancelled" and "is not
    Cancelled"."""
    column = table.column(name)
    if column is None:
        return False
    a, b = (_left([f for f in x if f.column == name], column) for x in (one, other))
    return a is not None and b is not None and not a & b


def agree(
    recipes: list[Recipe],
    definitions: list[Definition],
    tables: dict[str, Table],
    said: Mapping[str, str],
) -> Agreed:
    """Use the agreed meaning wherever its term is used. `said` holds the report's own words for
    each number. A conflict with them becomes a doubt, so nothing that was dropped or not used can
    end up Correct without a word."""
    if not definitions:
        return Agreed(recipes, {}, {})
    doubts: dict[str, list[str]] = {}
    keys: dict[str, Definition] = {}

    def apply(id: str, part: Part) -> Part:
        table = tables.get(part.table)
        if table is None:
            return part

        def doubt(text: str) -> None:
            doubts.setdefault(id, []).append(text)

        meaning = find(definitions, part)
        if meaning is None:
            meaning, missed = _meant(definitions, part, said.get(id, ""), table)
            if missed:
                doubt(f"The report says “{one_line(missed, 60)}”, but its agreed meaning was not used, because the calculation calls it “{part.term}”.")  # fmt: skip
            if meaning is None:
                return part

        name = one_line(meaning.name, 60)
        if column := missing_column(meaning, table):
            doubt(f"The agreed meaning of “{name}” needs the column “{column}”, which “{table.name}” does not have.")  # fmt: skip
            return part
        function = meaning.function
        if part.function != function:
            if part.function not in AGGREGATES or function not in AGGREGATES:
                doubt(f"The agreed meaning of “{name}” does not fit what the sentence asks for.")
                return part
            function = part.function  # "average net sales" is still about net sales
        out = redefine(part, meaning, function)
        kept = {key for f in out.filters for key in _filter_keys(f)}
        dropped = [
            f
            for f in part.filters
            if not _filter_keys(f) <= kept
            and not _same_values(f.column, part.filters, out.filters, table)
        ]
        if dropped:
            columns = ", ".join(f"“{one_line(f.column, 60)}”" for f in dropped)
            doubt(f"The sentence was read with a condition on {columns} that is not part of the agreed meaning of “{name}”.")  # fmt: skip
        keys[term_key(out)] = meaning
        return out

    done = []
    for recipe in recipes:
        main = [apply(recipe.id, p) for p in recipe.parts]
        noted = list(doubts.get(recipe.id, []))
        changed = each_part(recipe, lambda p, id=recipe.id: apply(id, p))  # type: ignore[misc]
        if noted:
            doubts[recipe.id] = list(dict.fromkeys(noted))
        else:  # a conflict in another reading says nothing against the main one
            doubts.pop(recipe.id, None)
        done.append(changed.model_copy(update={"parts": main}))
    return Agreed(done, doubts, keys)
