"""What is known about the data: tables, their columns and anything odd about them."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

ColumnKind = Literal["number", "date", "text"]
DateOrder = Literal["", "day_first", "month_first"]


class Column(BaseModel):
    name: str
    kind: ColumnKind
    blanks: int = 0
    unreadable: int = 0  # values that do not fit the column's type
    whole_digits: int = 1
    decimals: int = 0
    percent: bool = False  # the cells were written with a % sign; stored as fractions
    currency: str = ""  # from the header or from the cells
    scale: Decimal | None = None  # from the header: "(₹ lakh)"; None when it says nothing
    header_percent: bool = False
    smallest: str = ""
    largest: str = ""
    distinct: int = 0
    values: list[str] = []  # distinct values of a text column, when there are few
    personal: bool = False
    date_order_needed: bool = False


class Table(BaseModel):
    name: str
    file: str
    sheet: str = ""
    rows: int
    columns: list[Column]
    notices: list[str] = []
    doubts: list[str] = []  # reasons why no figure from this table can be Correct
    currency_column: str = ""
    path: str = ""  # normalised copy, only during loading

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


class DataFile(BaseModel):
    name: str
    sha256: str
    tables: list[Table]
    not_read: list[str] = []
