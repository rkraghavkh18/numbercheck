"""What is known about the data: tables, their columns and anything odd about them."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel

ColumnKind = Literal["number", "date", "text"]
DateOrder = Literal["", "day_first", "month_first"]
Cell = str | Decimal  # a Decimal is a real number in an Excel cell, so it needs no reading
ROW_NUMBER = "row in the file"


class Column(BaseModel):
    name: str
    kind: ColumnKind
    blanks: int = 0
    unreadable: int = 0  # values that do not fit the column's type
    rounded: int = 0  # values with more decimals than can be kept
    whole_digits: int = 1
    decimals: int = 0
    percent: bool = False  # the cells are shown with a % sign and stored as fractions
    currency: str = ""  # from the header or from the cells
    scale: Decimal | None = None  # from the header: "(₹ lakh)"; None when it says nothing
    letter_scale: bool = False  # the scale is only "(m)", which is also short for metres
    header_percent: bool = False
    smallest: str = ""
    largest: str = ""
    distinct: int = 0
    values: list[str] = []  # distinct values of a text column, when there are few
    personal: bool = False
    date_order_needed: bool = False
    currencies: list[str] = []  # more than one when the cell formats show several
    doubts: list[str] = []  # reasons why no figure that uses this column can be Correct


class Table(BaseModel):
    name: str
    file: str
    sheet: str = ""
    rows: int
    columns: list[Column]
    notices: list[str] = []
    doubts: list[str] = []  # reasons why no figure from this table can be Correct
    currency: str = ""  # from a line above the header, such as "All amounts in ₹ lakhs"
    scale: Decimal | None = None  # from the same line; for amounts whose header says nothing
    currency_column: str = ""
    # rows that look like totals of others, counted like ROW_NUMBER: the first row of the file or
    # sheet is 1, and the header, titles and empty rows count too
    total_rows: list[int] = []
    path: str = ""  # normalised copy, only during loading

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name == name), None)


class DataFile(BaseModel):
    name: str
    sha256: str
    tables: list[Table]
    not_read: list[str] = []
