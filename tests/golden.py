"""The golden example with recipes written by hand, for testing the arithmetic and the rules.

Hand-written recipes belong only here. The demo uses recorded answers from a blind run.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from numbercheck.recipe import Recipe

FOLDER = Path(__file__).parent.parent / "examples" / "meridian"

PAID = {"column": "status", "op": "!=", "values": ["Cancelled"], "role": "definition"}
Q1, Q2 = "FY2027-Q1", "FY2027-Q2"


def when(period: str) -> dict[str, Any]:
    return {"column": "invoice_date", "op": "=", "values": [period], "role": "slice"}


def where(column: str, value: str) -> dict[str, Any]:
    return {"column": column, "op": "=", "values": [value], "role": "slice"}


def part(
    function: str, column: str | None, *filters: dict[str, Any], **more: Any
) -> dict[str, Any]:
    return {
        "name": "a", "term": "", "table": "sales", "function": function, "column": column,
        "combine": "none", "other_column": None, "filters": list(filters), **more,
    }  # fmt: skip


def net(*filters: dict[str, Any]) -> dict[str, Any]:
    return part("sum", "net_amount", PAID, *filters, term="net sales")


def margin(period: str) -> dict[str, Any]:
    return part(
        "sum", "net_amount", PAID, when(period), combine="minus", other_column="cost_amount",
        term="gross margin",
    )  # fmt: skip


def units(period: str) -> dict[str, Any]:
    return part("sum", "units", PAID, when(period), term="units sold")


def recipe(id: str, formula: str | None, *parts: dict[str, Any], **more: Any) -> Recipe:
    named = [{**p, "name": "abcd"[i]} for i, p in enumerate(parts)]
    return Recipe.model_validate(
        {
            "id": id, "status": "calculate", "reason": "", "formula": formula, "parts": named,
            "direction": "none", "direction_word": "", "other_readings": [], **more,
        }
    )  # fmt: skip


def up(word: str) -> dict[str, str]:
    return {"direction": "up", "direction_word": word}


def down(word: str) -> dict[str, str]:
    return {"direction": "down", "direction_word": word}


def recipes() -> list[Recipe]:
    region = {r: where("region", r) for r in ("North", "South", "West", "East")}
    chairs = where("product", "Chairs")
    big = {"column": "net_amount", "op": ">", "values": [{"ref": "n16"}], "role": "slice"}
    cancelled = where("status", "Cancelled")
    out = [
        recipe("n1", "value", net(when(Q2))),
        recipe("n2", "change", net(when(Q2)), net(when(Q1)), **up("up")),
        recipe("n3", "value", net(when(Q1))),
        recipe("n4", "value", net(region["South"], when(Q2))),
        recipe("n5", "ratio", net(region["South"], when(Q2)), net(when(Q2))),
        recipe(
            "n6", "change", net(region["North"], when(Q2)), net(region["North"], when(Q1)),
            **down("fell"),
        ),
        recipe("n7", "value", net(region["North"], when(Q2))),
        recipe("n8", "value", net(region["East"], when(Q2))),
        recipe("n9", "change", net(chairs, when(Q2)), net(chairs, when(Q1)), **up("grew")),
        recipe("n10", "value", net(chairs, when(Q2))),
        recipe(
            "n11", "ratio_change", margin(Q2), net(when(Q2)), margin(Q1), net(when(Q1)),
            **up("improved"),
        ),
        recipe("n12", "ratio", margin(Q2), net(when(Q2))),
        recipe("n13", "value", units(Q2)),
        recipe("n14", "change", units(Q2), units(Q1), **down("down")),
        recipe("n15", "value", units(Q1)),
        recipe("n16", None, status="condition", reason="The limit for the large invoices."),
        recipe("n17", "ratio", net(when(Q2), big), net(when(Q2))),
        recipe("n18", "value", part("avg", "net_amount", PAID, when(Q2), term="paid invoice")),
        recipe("n19", "value", part("count_rows", None, cancelled, when(Q2), term="invoices")),
        recipe("n20", "value", part("count_rows", None, when(Q2), term="invoices")),
        recipe("n21", "value", part("sum", "net_amount", cancelled, when(Q2), term="cancelled invoices")),
        recipe("n22", "value", net(when("2026-08"))),
        recipe("n23", None, status="not_in_data", reason="The data does not hold customer satisfaction."),
    ]  # fmt: skip
    n = 24
    for name in ("North", "South", "West", "East", "Total"):
        for period in (Q1, Q2):
            filters = [region[name]] if name in region else []
            out.append(recipe(f"n{n}", "value", net(*filters, when(period))))
            n += 1
    return out
