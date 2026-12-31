"""Agreed meanings: used from setup.yaml, saved back to it, and never applied in silence."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from numbercheck.definitions import Definition, term_key
from numbercheck.errors import NumberCheckError
from numbercheck.recipe import Recipe
from numbercheck.review import Review, TermDecision
from numbercheck.run import Answers, CheckResult, Prepared, finish, next_setup
from numbercheck.setup_file import Setup, read_setup, write_setup

from .golden import FOLDER as GOLDEN
from .golden import part, recipe, up
from .helpers import INR, opened

US = Path(__file__).parent.parent / "examples" / "quillmere"
SALES = (
    "day,region,status,units,net_amount\n"
    "2026-07-01,North,Paid,3,1000\n2026-07-02,South,Paid,4,2000\n"
    "2026-07-03,North,Cancelled,5,4000\n2026-08-01,South,Paid,6,3000\n"
    "2026-08-02,South,Refunded,7,500\n2026-08-03,North,Paid,8,1500\n"
)
NET = """
definitions:
  - name: net sales
    synonyms: [sales, turnover]
    function: sum
    column: net_amount
    filters:
      - {column: status, op: "=", values: [Paid]}
"""


def answers(prepared: Prepared, *recipes: Recipe) -> Answers:
    return Answers(
        source="Claude API", blindness="blind", fingerprint=prepared.request.fingerprint(),
        recipes=list(recipes),
    )  # fmt: skip


def run(
    text: str, *recipes: Recipe, setup: str = "", review: Review | None = None,
    data: str | dict[str, str] = SALES,
) -> tuple[Prepared, CheckResult]:  # fmt: skip
    prepared = Prepared(opened(text, data, INR + setup))
    return prepared, finish(prepared, answers(prepared, *recipes), review)


def everything(term: str = "sales", **more: Any) -> Recipe:
    return recipe("n1", "value", part("sum", "net_amount", term=term, **more))


# From setup.yaml ----------------------------------------------------------------------------------


@pytest.mark.parametrize("term", ["net sales", "Net Sales", "sales", "Turnover", "“turnover”"])
def test_an_agreed_meaning_is_used_for_its_name_and_its_synonyms(term: str) -> None:
    """Claude read all rows; the agreed meaning leaves out what was cancelled or refunded."""
    _, result = run("Sales were ₹7,500.", everything(term), setup=NET)
    assert result.figures[0].verdict == "correct"
    assert "status is Paid" in result.figures[0].explanation
    _, other = run("Sales were ₹7,500.", everything(term))
    assert other.figures[0].verdict == "wrong"


def test_a_meaning_is_not_used_for_other_words() -> None:
    _, result = run("Gross sales were ₹12,000.", everything("gross sales"), setup=NET)
    assert result.figures[0].verdict == "correct"


def test_what_the_sentence_asks_for_stays() -> None:
    south = {"column": "region", "op": "=", "values": ["South"], "role": "slice"}
    wanted = recipe("n1", "value", part("sum", "net_amount", south, term="sales"))
    _, result = run("Sales in the South were ₹5,000.", wanted, setup=NET)
    assert result.figures[0].verdict == "correct"
    average = recipe("n1", "value", part("avg", "net_amount", term="sales"))
    _, result = run("Average sales were ₹1,875.", average, setup=NET)
    assert result.figures[0].verdict == "correct"


NOT_WEST = {"column": "region", "op": "!=", "values": ["West"], "role": "definition"}


@pytest.mark.parametrize(
    ("setup", "given", "matching", "reason"),
    [
        (NET.replace("net_amount", "amount"), everything(), "₹12,000", "needs the column “amount”"),
        (NET, recipe("n1", "value", part("count_rows", None, term="sales")), "6", "does not fit"),
        (
            NET, recipe("n1", "value", part("sum", "net_amount", NOT_WEST, term="sales")),
            "₹7,500", "not part of the agreed meaning",
        ),
    ],
)  # fmt: skip
def test_a_meaning_that_does_not_fit_is_a_doubt(
    setup: str, given: Recipe, matching: str, reason: str
) -> None:
    _, result = run(f"Sales were {matching}.", given, setup=setup)
    assert result.figures[0].verdict == "check"
    assert any(reason in r for r in result.figures[0].reasons), result.figures[0].reasons


@pytest.mark.parametrize(
    ("op", "values", "agreed", "verdict"),
    [
        # the same rows, written in another way
        ("!=", ["Cancelled", "Refunded"], '[{column: status, op: "!=", values: [Cancelled]}, {column: status, op: "!=", values: [Refunded]}]', "correct"),
        ("!=", ["Refunded", "Cancelled"], '[{column: status, op: "!=", values: [Cancelled, Refunded]}]', "correct"),
        ("=", ["Paid"], '[{column: status, op: "!=", values: [Cancelled, Refunded]}]', "correct"),
        ("!=", ["Cancelled", "Refunded"], '[{column: status, op: "=", values: [Paid]}]', "correct"),
        # the sentence includes or leaves out something else than was agreed: never without a word
        ("in", ["Paid", "Refunded"], '[{column: status, op: "=", values: [Paid]}]', "check"),
        ("!=", ["Cancelled"], '[{column: status, op: "=", values: [Paid]}]', "check"),
        ("=", ["Paid", "Cancelled"], '[{column: status, op: "!=", values: [Cancelled, Refunded]}]', "check"),
        ("=", ["Refunded"], '[{column: status, op: "=", values: [Paid]}]', "check"),
        ("=", ["Paied"], '[{column: status, op: "=", values: [Paid]}]', "check"),
    ],
)  # fmt: skip
def test_conditions_are_compared_by_the_rows_they_pick(
    op: str, values: list[str], agreed: str, verdict: str
) -> None:
    setup = f"""
definitions:
  - {{name: sales, function: sum, column: net_amount, filters: {agreed}}}
"""
    read = everything(
        filters=[{"column": "status", "op": op, "values": values, "role": "definition"}]
    )
    _, result = run("Sales were ₹7,500.", read, setup=setup)  # what the agreed meaning gives
    assert result.figures[0].verdict == verdict


def test_an_empty_cell_is_not_forgotten_when_conditions_are_compared() -> None:
    """ "is not Cancelled" keeps a row without a status, "is Paid" doesn't."""
    data = "status,net_amount\nPaid,1000\nPaid,2000\nCancelled,4000\n,500\nPaid,10\nPaid,20\n"
    setup = """
definitions:
  - {name: sales, function: sum, column: net_amount, filters: [{column: status, op: "!=", values: [Cancelled]}]}
"""
    read = everything(filters=[{"column": "status", "op": "=", "values": ["Paid"], "role": "definition"}])  # fmt: skip
    _, result = run("Sales were ₹3,530.", read, setup=setup, data=data)
    assert result.figures[0].verdict == "check"


def test_a_meaning_for_a_table_that_is_not_there_is_named() -> None:
    _, result = run("Sales were ₹12,000.", everything(), setup=NET + "    table: orders\n")
    assert result.figures[0].verdict == "correct"  # as Claude read it
    assert any("no such table" in n and "net sales" in n for n in result.notices)


def test_claude_is_told_the_meaning_but_no_value_it_would_not_get() -> None:
    prepared, _ = run("Sales were ₹7,500.", everything(), setup=NET)
    assert '"net sales" (also "sales", "turnover")' in prepared.request.data
    assert "where status is Paid" in prepared.request.data
    held = Prepared(prepared.check, [("", "status")])
    assert "where status is (a value that is not shown)" in held.request.data
    assert "Paid" not in held.request.data


# Back to setup.yaml -------------------------------------------------------------------------------


def confirm(prepared: Prepared, *recipes: Recipe, **change: Any) -> Review:
    """Confirm every term as a person would, with an optional change to each meaning."""
    review = Review(reviewer="Asha")
    for t in prepared.terms(answers(prepared, *recipes), review):
        meaning = t.meaning.model_copy(
            update={"confirmed_by": "Asha", "confirmed_on": "2026-10-02", **change}
        )
        changed = term_key(meaning.part()) != term_key(t.first.part())
        review.terms.append(TermDecision(key=t.key, meaning=meaning, changed=changed))
    return review


def test_a_confirmed_meaning_is_there_next_month() -> None:
    paid = {"column": "status", "op": "=", "values": ["Paid"], "role": "definition"}
    july = {"column": "day", "op": "=", "values": ["2026-07"], "role": "slice"}
    first = recipe("n1", "value", part("sum", "net_amount", paid, july, term="net sales"))
    prepared, _ = run("Net sales were ₹3,000 in July.", first)
    review = confirm(prepared, first, synonyms=["sales"])
    saved = write_setup(next_setup(prepared, review))
    setup = read_setup(saved)
    assert [d.name for d in setup.definitions] == ["net sales"]
    assert setup.definitions[0].table == ""  # next month's file has another name
    assert "2026-07" not in saved.decode()  # the month belongs to the sentence
    assert setup.definitions[0].confirmed_by == "Asha"
    # next month Claude leaves the condition out, and the agreed meaning puts it back
    check = opened("Sales were ₹4,500 in August.", {"sales_august": SALES}, saved.decode())
    august = {"column": "day", "op": "=", "values": ["2026-08"], "role": "slice"}
    lazy = recipe("n1", "value", part("sum", "net_amount", august, term="sales", table="sales_august"))  # fmt: skip
    after = Prepared(check)
    assert finish(after, answers(after, lazy)).figures[0].verdict == "correct"


def test_a_changed_meaning_replaces_the_old_one_and_keeps_its_words() -> None:
    prepared, _ = run("Sales were ₹12,000.", everything(), setup=NET)
    review = confirm(prepared, everything(), filters=[])
    assert review.terms[0].changed
    after = next_setup(prepared, review).definitions
    assert len(after) == 1 and after[0].filters == []
    assert after[0].names == {"net sales", "sales", "turnover"}
    assert "net sales" in write_setup(next_setup(prepared, review)).decode()


def test_two_meanings_for_the_same_words_can_not_be_saved() -> None:
    paid = {"column": "status", "op": "=", "values": ["Paid"], "role": "definition"}
    both = [
        recipe("n1", "value", part("sum", "net_amount", term="sales")),
        recipe("n2", "value", part("sum", "net_amount", paid, term="Sales")),
    ]
    prepared, _ = run("Sales were ₹12,000 and ₹7,500.", *both)
    with pytest.raises(NumberCheckError, match="two meanings"):
        next_setup(prepared, confirm(prepared, *both))


def test_a_sum_and_an_average_are_one_meaning() -> None:
    both = [
        recipe("n1", "value", part("avg", "net_amount", term="sales")),
        recipe("n2", "value", part("sum", "net_amount", term="sales")),
    ]
    prepared, _ = run("Sales were ₹2,000 on average and ₹12,000 in all.", *both)
    assert [d.function for d in next_setup(prepared, confirm(prepared, *both)).definitions] == ["sum"]  # fmt: skip


def test_several_tables_keep_their_names_in_the_setup() -> None:
    data = {"sales": SALES, "orders": SALES}
    prepared, _ = run("Sales were ₹12,000.", everything(), data=data)
    assert next_setup(prepared, confirm(prepared, everything())).definitions[0].table == "sales"


def test_held_back_columns_are_saved_once() -> None:
    many = SALES + "".join(f"2026-08-04,South,Paid,1,{i}\n" for i in range(9))
    check = opened("Sales were ₹12,000.", many, INR + "withhold: [Status]\n")
    prepared = Prepared(check, [("sales", "region"), ("sales", "status")])
    assert next_setup(prepared, Review()).withhold == ["Status", "region"]


# The shipped setups --------------------------------------------------------------------------------


def test_the_golden_setup_can_be_written_and_read_back() -> None:
    setup = read_setup((GOLDEN / "setup.yaml").read_bytes())
    assert read_setup(write_setup(setup)) == setup
    assert not setup.definitions  # they would change the recorded request


def us_recipes() -> list[Recipe]:
    """Written by hand for this test, and careless on purpose: refunds are never left out. The
    agreed meanings in the setup have to do it."""

    def when(quarter: int) -> dict[str, Any]:
        return {"column": "invoice_date", "op": "=", "values": [f"CY2026-Q{quarter}"], "role": "slice"}  # fmt: skip

    def of(term: str, column: str, *filters: dict[str, Any]) -> dict[str, Any]:
        return {**part("sum", column, *filters, term=term), "table": "invoices"}

    def rows(*filters: dict[str, Any]) -> dict[str, Any]:
        return {**part("count_rows", None, *filters, term="invoices"), "table": "invoices"}

    def region(name: str) -> dict[str, Any]:
        return {"column": "region", "op": "=", "values": [name], "role": "slice"}

    refunded = {"column": "status", "op": "=", "values": ["Refunded"], "role": "slice"}
    paid = {"column": "status", "op": "=", "values": ["Paid"], "role": "slice"}
    amount, q2, q3 = "amount", when(2), when(3)
    na, eu, ap = region("North America"), region("Europe"), region("Asia Pacific")
    revenue = "Revenue"
    down = {"direction": "down", "direction_word": "fell"}
    average = {**part("avg", amount, paid, q3, term="paid invoice"), "table": "invoices"}
    out = [
        recipe("n1", "value", of(revenue, amount, q3)),
        recipe("n2", "change", of(revenue, amount, q3), of(revenue, amount, q2), **up("up")),
        recipe("n3", "value", of(revenue, amount, q2)),
        recipe("n4", "value", of("sales", amount, eu, q3)),
        recipe("n5", "ratio", of(revenue, amount, eu, q3), of(revenue, amount, q3)),
        recipe("n6", "ratio", of(revenue, amount, eu, q3), of(revenue, amount, eu, q2)),
        recipe("n7", "change", of(revenue, amount, na, q3), of(revenue, amount, na, q2), **down),
        recipe("n8", "value", of(revenue, amount, na, q3)),
        recipe("n9", "value", of(revenue, amount, ap, q3)),
        recipe("n10", "ratio", of("Subscriptions", amount, q3), of(revenue, amount, q3)),
        recipe("n11", "value", of("seats", "seats", q3)),
        recipe("n12", "change", of("seats", "seats", q3), of("seats", "seats", q2), **up("more")),
        recipe("n13", "value", average),
        recipe("n14", "value", rows(refunded, q3)),
        recipe("n15", "value", rows(q3)),
        recipe("n16", "value", of("refunds", amount, refunded, q3)),
    ]
    n = 17
    for name in (na, eu, ap, None):
        for quarter in (q2, q3):
            chosen = [name, quarter] if name else [quarter]
            out.append(recipe(f"n{n}", "value", of(revenue, amount, *chosen)))
            n += 1
    return out


def test_the_us_example() -> None:
    from .helpers import _opened

    files = ((US / "report.md").read_text(), (("invoices", (US / "invoices.csv").read_text()),))
    prepared = Prepared(_opened(*files, (US / "setup.yaml").read_text()))
    result = finish(prepared, answers(prepared, *us_recipes()))
    verdicts = {f.id: f.verdict for f in result.figures}
    wrong = {i for i, v in verdicts.items() if v == "wrong"}
    assert (len(verdicts), wrong) == (24, {"n9", "n13", "n21"}), result.summary
    assert [i for i, v in verdicts.items() if v == "check"] == ["n6"]  # "more than doubled": 2.4x
    assert set(verdicts.values()) == {"correct", "wrong", "check"}
    by_id = {f.id: f for f in result.figures}
    # worked out in plain Python when the data was made
    assert by_id["n1"].value == Decimal("1527852.00")
    assert by_id["n3"].value == Decimal("1260004.00")
    assert by_id["n9"].fix == "$243,756" and by_id["n9"].cause == "digits swapped"
    assert by_id["n13"].fix == "$72,755"
    assert "Fernhollow" not in prepared.request.model_dump_json()


def test_what_about_means_is_part_of_the_setup() -> None:
    text, given = "Sales were about ₹12,500.", everything()
    for percent, verdict in (("3", "wrong"), ("5", "correct"), ("0.5", "wrong")):
        _, result = run(text, given, setup=f"about_within_percent: {percent}\n")
        assert result.figures[0].verdict == verdict, percent
    _, exact = run("Sales were ₹12,500.", given, setup="about_within_percent: 20\n")
    assert exact.figures[0].verdict == "wrong"  # without a word such as "about" it changes nothing


def test_a_setup_that_was_never_written_down_is_empty() -> None:
    assert read_setup(write_setup(Setup())) == Setup()
    assert Definition(name="x", function="count_rows").part().column is None
