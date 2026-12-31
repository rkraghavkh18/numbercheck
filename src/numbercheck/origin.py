"""Where the values in a calculation come from.

Claude sees no figures. So a number in a filter that is not in the text it was given can only be
made up, or was talked into it some other way. The same goes for the name of a single invoice or
customer that nobody mentioned. Such a value may even be right, but the figure can't be Correct.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .data_model import Table
from .data_reader import read_cell_number
from .definitions import Definition
from .recipe import Filter, Recipe, one_line

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")


def _plain(number: str) -> str:
    read = read_cell_number(number, "western")
    return f"{read[0].normalize():f}" if read else number


class Origin:
    def __init__(
        self, sent: str, listed: set[tuple[str, str, str]], agreed: Iterable[Definition]
    ) -> None:
        """`sent` is the report as Claude saw it, `listed` the values it was given by table and
        column, and `agreed` the meanings that a person confirmed."""
        self.listed = listed
        self.sent = sent.casefold()
        self.words = set(re.findall(r"[^\W\d_]+", self.sent))
        self.numbers = {_plain(x) for x in _NUMBER.findall(self.sent)}
        self.agreed = {(f.column, v) for d in agreed for f in d.filters for v in f.values}

    def _mentioned(self, value: str) -> bool:
        text = value.casefold().strip()
        if re.search(rf"(?<!\w){re.escape(text)}(?!\w)", self.sent):
            return True
        # "Cancelled" for "cancellations": the same beginning is close enough for a word
        stems = [w[: max(4, len(w) - 3)] for w in re.findall(r"[^\W\d_]{4,}", text)]
        return bool(stems) and all(any(w.startswith(s) for w in self.words) for s in stems)

    def _doubt(self, f: Filter, table: Table) -> list[str]:
        column = table.column(f.column)
        if column is None or column.kind == "date":
            return []
        out = []
        for value in f.values:
            if not isinstance(value, str) or (f.column, value) in self.agreed:
                continue
            name = one_line(f.column, 60)
            if column.kind == "number":
                number = _plain(value)
                # "in August" can be month = 8, and "last year" can be year = 2025
                period = f.op in ("=", "in") and re.fullmatch(
                    r"[12]?\d|3[01]|(?:19|20)\d\d", number
                )
                if number != "0" and number not in self.numbers and not period:
                    out.append(
                        f"The calculation uses the number {one_line(value, 40)} for “{name}”, "
                        "which the report doesn't give."
                    )
            elif (table.name, f.column, value) not in self.listed and not self._mentioned(value):
                out.append(
                    f"The calculation picks “{one_line(value, 60)}” in “{name}”, which neither "
                    "the report nor the list of values mentions."
                )
        return out

    def doubts(self, recipes: list[Recipe], tables: dict[str, Table]) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for recipe in recipes:
            for part in recipe.parts:
                table = tables.get(part.table)
                for f in part.filters if table else []:
                    found.setdefault(recipe.id, []).extend(self._doubt(f, table))  # type: ignore[arg-type]
        return {id: list(dict.fromkeys(d))[:3] for id, d in found.items() if d}
