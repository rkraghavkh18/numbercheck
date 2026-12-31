"""Phase 2: recipes become exact numbers, and anything uncertain becomes a doubt."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import duckdb
import pytest

from numbercheck.calc import Calculator, CannotCheck, Result
from numbercheck.engine import Check, open_check
from numbercheck.recipe import Recipe
from numbercheck.setup_file import Setup, read_setup
from numbercheck.store import QueryFailed, Store

from .golden import part, recipe
from .helpers import INR

D = Decimal


class Bench:
    """Calculations over small tables."""

    def __init__(self) -> None:
        self.open: list[Check] = []

    def calculator(
        self, data: str | dict[str, str], setup: str = INR, report: str = "x"
    ) -> Calculator:
        tables = {"sales": data} if isinstance(data, str) else data
        check = open_check(
            ("r.md", report.encode()),
            [(f"{n}.csv", c.encode()) for n, c in tables.items()],
            read_setup(setup.encode()),
        )
        self.open.append(check)
        return check.calculator

    def __call__(
        self, data: str | dict[str, str], formula: str, *parts: dict[str, Any], setup: str = INR,
        report: str = "x",
    ) -> Result:  # fmt: skip
        return self.calculator(data, setup, report).compute(recipe("n1", formula, *parts))


@pytest.fixture
def run() -> Iterator[Bench]:
    bench = Bench()
    yield bench
    for check in bench.open:
        check.close()


def on(column: str, op: str, *values: Any) -> dict[str, Any]:
    return {"column": column, "op": op, "values": list(values), "role": "slice"}


# DuckDB ------------------------------------------------------------------------------------


def test_the_database_is_locked_after_loading() -> None:
    store = Store()
    store.lock()
    for statement in (
        "SET enable_external_access=true",
        "SELECT * FROM read_csv('/etc/hosts')",
        "SELECT * FROM read_text('/etc/hosts')",
        "COPY (SELECT 1) TO '/tmp/numbercheck-should-not-exist.csv'",
        "ATTACH '/tmp/numbercheck-should-not-exist.db'",
        "INSTALL httpfs",
        "LOAD httpfs",
    ):
        with pytest.raises(duckdb.Error):
            store._con.execute(statement)
    store.close()


def test_an_average_is_exact(run: Bench) -> None:
    """avg() gives a float in DuckDB, so the sum is divided by the count here."""
    out = run("k,qty\na,0.1\nb,0.2\nc,0.4\n", "value", part("avg", "qty"))
    assert isinstance(out.value, Decimal)
    assert f"{out.value:.35f}" == "0." + "2" + "3" * 34


@pytest.mark.parametrize(
    ("values", "expected"),
    [(["1.00", "1.01"], "1.005"), (["3", "1", "2"], "2"), (["1", "2", "3", "10"], "2.5"), (["7"], "7")],
)  # fmt: skip
def test_a_median_is_exact(run: Bench, values: list[str], expected: str) -> None:
    """median() of 1.00 and 1.01 is 1.00 in DuckDB."""
    data = "k,qty\n" + "".join(f"r{i},{v}\n" for i, v in enumerate(values))
    assert run(data, "value", part("median", "qty")).value == D(expected)


def test_a_long_running_query_is_stopped() -> None:
    store = Store()
    store.lock()
    with pytest.raises(QueryFailed, match="too long"):
        store.rows(
            "SELECT sum(a.range * b.range) FROM range(10000000) a, range(1000000) b", seconds=0.2
        )
    store.close()


# Functions and formulas ----------------------------------------------------------------------

SALES = "id,region,qty,net_amount,cost\nA,N,1,10.10,4\nB,N,2,20.20,5\nC,S,3,30.30,6\nD,S,3,,7\n"


@pytest.mark.parametrize(
    ("function", "column", "expected"),
    [
        ("sum", "qty", "9"), ("min", "qty", "1"), ("max", "qty", "3"), ("count_rows", None, "4"),
        ("count_distinct", "region", "2"), ("count_distinct", "qty", "3"),
    ],
)  # fmt: skip
def test_functions(run: Bench, function: str, column: str | None, expected: str) -> None:
    out = run(SALES, "value", part(function, column))
    assert (out.value, out.doubts) == (D(expected), [])


def test_one_column_minus_or_times_another(run: Bench) -> None:
    north = on("region", "=", "N")
    minus = part("sum", "net_amount", north, combine="minus", other_column="cost")
    times = part("sum", "net_amount", north, combine="times", other_column="qty")
    assert run(SALES, "value", minus).value == D("21.30")
    assert run(SALES, "value", times).value == D("50.50")


def test_formulas(run: Bench) -> None:
    north, south = (part("sum", "qty", on("region", "=", r)) for r in "NS")
    everything = part("sum", "qty")
    assert run(SALES, "difference", north, south).value == -3
    assert run(SALES, "change", south, north).value == 1
    assert run(SALES, "ratio", north, south).value == D("0.5")
    assert run(SALES, "ratio_change", south, everything, north, everything).value.quantize(
        D("1e-9")
    ) == D("0.333333333")


def test_parts_can_use_different_tables(run: Bench) -> None:
    tables = {"actual": "month,sales\nJan,90\n", "budget": "month,sales\nJan,100\n"}
    a, b = ({**part("sum", "sales"), "table": t} for t in tables)
    assert run(tables, "ratio", a, b).value == D("0.9")


@pytest.mark.parametrize(
    ("formula", "parts", "reason"),
    [
        ("ratio", [part("sum", "qty"), part("sum", "qty", on("qty", "=", "0"))], "No rows"),
        ("value", [part("sum", "qty", on("region", "=", "West"))], "No rows"),
        ("value", [part("sum", "nope")], "does not have"),
        ("value", [part("sum", "qty", on("nope", "=", "1"))], "does not have"),
        ("value", [{**part("sum", "qty"), "table": "nope"}], "does not exist"),
        ("value", [part("sum", "region")], "does not hold numbers"),
        ("value", [part("sum", None)], "which column"),
        ("value", [part("sum", "qty", on("region", ">", "N"))], "holds text"),
        ("value", [part("sum", "qty", on("qty", ">", "many"))], "not a number"),
        ("value", [part("sum", "qty", on("qty", ">"))], "no usable value"),
        ("change", [part("sum", "qty")], "parts its formula needs"),
        ("ratio", [part("sum", "net_amount"), part("sum", "qty"), part("sum", "qty")], "parts"),
        ("difference", [part("sum", "net_amount"), part("sum", "qty")], "different kinds"),
        ("value", [part("sum", "qty", on("net_amount", "=", {"ref": "n77"}))], "not in the report"),
    ],
)  # fmt: skip
def test_what_cannot_be_calculated_says_why(
    run: Bench, formula: str, parts: list[dict[str, Any]], reason: str
) -> None:
    with pytest.raises(CannotCheck, match=reason):
        run(SALES, formula, *parts)


@pytest.mark.parametrize("start", ["0", "-5"])
def test_a_change_needs_a_positive_start(run: Bench, start: str) -> None:
    data = f"k,qty\na,{start}\nb,10\n"
    b, a = part("sum", "qty", on("k", "=", "a")), part("sum", "qty", on("k", "=", "b"))
    with pytest.raises(CannotCheck, match="zero or negative"):
        run(data, "change", a, b)


def test_dividing_by_zero_is_not_an_answer(run: Bench) -> None:
    data = "k,qty\na,0\nb,10\n"
    b, a = part("sum", "qty", on("k", "=", "a")), part("sum", "qty", on("k", "=", "b"))
    with pytest.raises(CannotCheck, match="divides by zero"):
        run(data, "ratio", a, b)


# Data that is less than clean -----------------------------------------------------------------


def test_is_not_keeps_blank_rows_and_says_so(run: Bench) -> None:
    data = "k,status,qty\na,Paid,1\nb,Cancelled,2\nc,,4\n"
    out = run(data, "value", part("sum", "qty", on("status", "!=", "Cancelled")))
    assert out.value == 5
    assert out.doubts == ["1 row that matters has no value in “status”."]


def test_spelling_variants_are_counted(run: Bench) -> None:
    data = "k,status,qty\na,Cancelled,1\nb,cancelled,2\nc,Cancelled ,4\nd,Paid,8\n"
    out = run(data, "value", part("sum", "qty", on("status", "=", "Cancelled")))
    assert out.value == 1
    assert out.doubts == [
        "2 rows differ from the wanted value in “status” only by capitals or spaces."
    ]


def test_only_rows_that_matter_raise_a_doubt(run: Bench) -> None:
    data = "k,region,status,qty\na,N,Paid,1\nb,S,,2\nc,S,Paid,4\n"
    status = on("status", "!=", "Cancelled")
    assert not [
        d for d in run(data, "value", part("sum", "qty", on("region", "=", "N"), status)).doubts
        if "no value" in d
    ]  # fmt: skip
    south = run(data, "value", part("sum", "qty", on("region", "=", "S"), status))
    assert any("no value" in d for d in south.doubts)


def test_blank_amounts_are_a_doubt(run: Bench) -> None:
    out = run(SALES, "value", part("sum", "net_amount"))
    assert out.value == D("60.60")
    assert out.doubts == ["1 of the 4 matching rows has no readable value in “net_amount”."]


def test_unreadable_amounts_are_a_doubt(run: Bench) -> None:
    data = "k,qty\n" + "".join(f"r{i},{i}\n" for i in range(1, 40)) + "bad,n/k\n"
    out = run(data, "value", part("sum", "qty", on("k", "=", "r1")))
    assert out.value == 1
    assert any("could not be read" in d for d in out.doubts)


def test_a_value_that_never_occurs_is_a_doubt(run: Bench) -> None:
    out = run(SALES, "value", part("sum", "qty", on("region", "!=", "Nord")))
    assert out.doubts == ["“Nord” does not occur in “region”."]


def test_two_currencies_are_not_added(run: Bench) -> None:
    data = "k,currency,net_amount\na,INR,100\nb,USD,5\n"
    with pytest.raises(CannotCheck, match="more than one currency"):
        run(data, "value", part("sum", "net_amount"))
    out = run(data, "value", part("sum", "net_amount", on("currency", "=", "USD")))
    assert (out.value, out.currency) == (5, "USD")


def test_dates_that_could_be_read_two_ways_are_not_guessed(run: Bench) -> None:
    data = "day,qty\n03/04/2026,1\n05/06/2026,2\n"
    amount = part("sum", "qty", on("day", "=", "2026-04"))
    with pytest.raises(CannotCheck, match="day-first or month-first"):
        run(data, "value", amount)
    assert run(data, "value", amount, setup="dates: day_first").value == 1
    with pytest.raises(CannotCheck, match="No rows"):
        run(data, "value", amount, setup="dates: month_first")


def test_a_fiscal_period_needs_the_start_of_the_year(run: Bench) -> None:
    data = "day,qty\n2026-07-01,1\n2026-01-31,2\n"
    quarter = part("sum", "qty", on("day", "=", "FY2027-Q2"))
    with pytest.raises(CannotCheck, match="fiscal year starts"):
        run(data, "value", quarter, setup="{}")
    assert run(data, "value", quarter).value == 1


def test_dates_compare_by_the_right_end_of_a_period(run: Bench) -> None:
    data = "day,qty\n2026-06-30,1\n2026-07-01,2\n2026-07-31,4\n2026-08-01,8\n"
    for op, expected in ((">=", 14), (">", 8), ("<", 1), ("<=", 7), ("=", 6), ("!=", 9)):
        assert run(data, "value", part("sum", "qty", on("day", op, "2026-07"))).value == expected


# Amounts ----------------------------------------------------------------------------------------


def test_the_scale_and_currency_of_an_amount(run: Bench) -> None:
    lakhs = run("k,Sales (₹ lakh)\na,12.5\n", "value", part("sum", "Sales (₹ lakh)"), setup="{}")
    assert (lakhs.value, lakhs.currency, lakhs.unknown_scale) == (1250000, "INR", False)
    unknown = run("k,sales\na,12.5\n", "value", part("sum", "sales"), setup="{}")
    assert (unknown.value, unknown.currency, unknown.unknown_scale) == (D("12.5"), "", True)


def test_percentages_become_fractions(run: Bench) -> None:
    out = run("k,rate\na,12.5%\n", "value", part("max", "rate"))
    assert (out.value, out.dimension) == (D("0.125"), "percent")
    out = run("k,Margin (%)\na,12.5\n", "value", part("max", "Margin (%)"))
    assert (out.value, out.dimension) == (D("0.125"), "percent")


def test_a_limit_from_the_report_is_converted_to_the_columns_scale(run: Bench) -> None:
    data = "k,Sales (₹ lakh)\na,40\nb,60\n"
    big = part("count_rows", None, on("Sales (₹ lakh)", ">", {"ref": "n1"}))
    assert run(data, "value", big, report="Above ₹0.5 crore").value == 1


# Hostile names and values ---------------------------------------------------------------------


def test_names_and_values_can_not_become_sql(run: Bench) -> None:
    column = 'qty"; DROP TABLE sales; --'
    data = f'k?,"{column.replace(chr(34), chr(34) * 2)}"\na\' OR 1=1,1\nb,2\n'
    evil = part("sum", column, on("k?", "=", "a' OR 1=1"))
    calculator = run.calculator(data)
    out = calculator.compute(recipe("n1", "value", evil))
    assert out.value == 1
    assert calculator.compute(recipe("n1", "value", part("count_rows", None))).value == 2
    assert "'a'' OR 1=1'" in out.parts[0].sql


def test_a_recipe_has_no_place_for_sql_or_a_result() -> None:
    fields = set(Recipe.model_fields)
    assert not fields & {"sql", "value", "result", "verdict", "answer", "printed"}
    with pytest.raises(ValueError, match="extra"):
        Recipe.model_validate({**recipe("n1", None).model_dump(), "verdict": "correct"})
    with pytest.raises(ValueError, match="function"):
        recipe("n1", "value", part("sum(net_amount) --", "net_amount"))


def test_rows_can_be_listed_with_their_place_in_the_file(run: Bench) -> None:
    calculator = run.calculator(SALES)
    out = calculator.compute(recipe("n1", "value", part("sum", "qty", on("region", "=", "S"))))
    names, rows = calculator.example_rows(out.parts[0])
    assert names[:2] == ["row in the file", "id"]
    assert [row[:2] for row in rows] == [["4", "C"], ["5", "D"]]


def test_defaults() -> None:
    assert Setup().style == "western"
