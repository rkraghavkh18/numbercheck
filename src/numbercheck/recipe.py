"""The recipe: what Claude fills in for each number, and the only thing it can answer.

It is flat, every field is required and nothing is recursive, because the API's structured
outputs need that. There is no field for a verdict, for a result or for a reported figure.
The only values Claude can write are filter values, and those are always shown to the user.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["calculate", "condition", "not_in_data", "not_supported", "not_a_figure"]
Formula = Literal["value", "difference", "change", "ratio", "ratio_change"]
Function = Literal["sum", "avg", "min", "max", "median", "count_rows", "count_distinct"]
Operator = Literal["=", "!=", "in", ">", ">=", "<", "<="]
Direction = Literal["up", "down", "none"]
PartName = Literal["a", "b", "c", "d"]

PARTS_NEEDED: dict[Formula, int] = {
    "value": 1,
    "difference": 2,
    "change": 2,
    "ratio": 2,
    "ratio_change": 4,
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Ref(_Strict):
    ref: str = Field(description="The id of a hidden number in the report, such as n16.")


class Filter(_Strict):
    column: str
    op: Operator
    values: list[str | Ref] = Field(
        description="One value, or several for `in`. For a date column, period codes such as "
        "FY2027-Q2, FY2027-H1, FY2027, CY2026-Q3, CY2026 or 2026-08, or a date such as "
        "2026-08-15. Use {ref} when the value is a hidden number in the report."
    )
    role: Literal["definition", "slice"] = Field(
        description="definition: part of what the measured term always means, such as leaving out "
        "cancelled rows. slice: what this sentence asks for, such as a region or a period."
    )


class Part(_Strict):
    name: PartName
    term: str = Field(description="What this part measures, in the report's own words.")
    table: str
    function: Function
    column: str | None = Field(description="The measured column. null only for count_rows.")
    combine: Literal["none", "minus", "times"] = Field(
        description="Work out column minus or times other_column in each row before aggregating."
    )
    other_column: str | None
    filters: list[Filter]


class Reading(_Strict):
    """Another way to understand an ambiguous sentence."""

    why: str
    formula: Formula
    parts: list[Part]


class Recipe(_Strict):
    id: str
    status: Status
    reason: str = Field(description="One sentence.")
    formula: Formula | None = Field(description="null unless status is calculate.")
    parts: list[Part]
    direction: Direction = Field(description="The direction the sentence states for this number.")
    direction_word: str = Field(
        description="The exact word in the sentence that states it, or an empty string."
    )
    other_readings: list[Reading]


class Answer(_Strict):
    recipes: list[Recipe]


# Period codes ------------------------------------------------------------------------------

_PERIOD = re.compile(
    r"(?:(?P<kind>FY|CY)(?P<year>\d{4})(?:-(?:Q(?P<quarter>[1-4])|H(?P<half>[12])))?"
    r"|(?P<myear>\d{4})-(?P<month>0[1-9]|1[0-2])(?:-(?P<day>\d{2}))?)"
)


def parse_period(code: str) -> re.Match[str] | None:
    return _PERIOD.fullmatch(code.strip().upper())
