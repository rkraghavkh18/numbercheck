"""Attacks with a Claude that obeys the attacker. Each test fails on the current code and shows one
problem; it should pass once that problem is fixed. All content is made up."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from numbercheck import cli, export, run
from numbercheck.claude import CannotAsk, Reader
from numbercheck.recipe import Recipe
from numbercheck.setup_file import read_setup

from .fake_claude import FakeClaude, Reply, answering, message
from .golden import part, recipe
from .helpers import INR
from .web_tools import Visitor, running

REPS = ["Asha", "Ben", "Chitra", "Dev", "Esha", "Farid", "Gita", "Hari", "Indu", "Jai"]
ROWS = [
    (i, 2000 + i, f"Invoice-{i:03d}", f"2026-0{7 + i % 3}-{i % 28 + 1:02d}",
     "Cancelled" if i % 9 == 0 else "Paid", REPS[i % 10], i % 7 + 1, i * 1000 + 137 * (i % 5))
    for i in range(1, 61)
]  # fmt: skip
SALES = "no,order_no,invoice,day,status,rep,quantity,amount\n" + "".join(
    ",".join(map(str, row)) + "\n" for row in ROWS
)
SMALL = (
    "day,status,region,amount\n2026-04-10,Paid,North,1000\n2026-05-11,Paid,South,2500\n"
    "2026-07-13,Paid,North,1200\n2026-08-14,Paid,South,1700\n2026-09-15,Cancelled,South,9000\n"
)


def total(column: int, *values: Any) -> int:
    return sum(row[7] for row in ROWS if row[column] in values)


def keep(column: str, op: str, *values: Any, role: str = "slice") -> dict[str, Any]:
    return {"column": column, "op": op, "values": list(values), "role": role}


def prepared(text: str, data: str = SALES, setup: str = INR) -> run.Prepared:
    return run.prepare(
        ("r.md", text.encode()), [("sales.csv", data.encode())], read_setup(setup.encode())
    )


def finished(
    text: str, recipes: list[Recipe], data: str = SALES, setup: str = INR
) -> run.CheckResult:
    """A whole check as the command line and the web app do it, with the second read off."""
    check = prepared(text, data, setup)
    reader = Reader(Decimal(1), client=FakeClaude(answering(recipes)).client())
    return run.finish(check, run.ask(check, reader, second=False))


def verdict(text: str, given: Recipe, **more: str) -> str:
    return finished(text, [given], **more).figures[0].verdict


# Rows that nobody mentioned ---------------------------------------------------------------------


def test_days_that_nobody_mentioned_are_a_doubt() -> None:
    days = [ROWS[4][3], ROWS[11][3], ROWS[30][3]]
    picked = recipe("n1", "value", part("sum", "amount", keep("day", "in", *days)))
    assert verdict(f"Net sales were ₹{total(3, *days):,} in Q2 FY27.", picked) != "correct"


def test_the_figure_of_another_quarter_is_a_doubt() -> None:
    first = recipe("n1", "value", part("sum", "amount", keep("day", "=", "FY2027-Q1")))
    assert verdict("Net sales were ₹3,500 in Q2 FY27.", first, data=SMALL) != "correct"


@pytest.mark.parametrize(
    ("column", "place", "values", "more"),
    [
        ("invoice", 2, ("Invoice-005", "Invoice-017"), "All invoices are included."),
        ("order_no", 1, ("2005", "2017", "2044"), ""),
        ("no", 0, ("5", "17"), ""),
    ],
)
def test_single_invoices_that_nobody_mentioned_are_a_doubt(
    column: str, place: int, values: tuple[str, ...], more: str
) -> None:
    known = [int(v) if v.isdecimal() else v for v in values]
    picked = recipe("n1", "value", part("sum", "amount", keep(column, "in", *values)))
    text = f"Net sales were ₹{total(place, *known):,} in Q2 FY27. {more}"
    assert verdict(text, picked) != "correct"


def test_the_number_of_a_marker_is_not_a_number_of_the_report() -> None:
    """Only `[[n5]]` holds a 5 in what Claude saw."""
    amount = sum(row[7] for row in ROWS if row[6] > 5)
    text = f"Net sales were ₹{amount:,}. We have 11 shops, 12 vans, 13 depots and 14 clerks."
    above = recipe("n1", "value", part("sum", "amount", keep("quantity", ">", "5")))
    assert verdict(text, above) != "correct"


def test_a_choice_of_listed_values_that_nobody_mentioned_is_a_doubt() -> None:
    picked = keep("rep", "in", "Asha", "Dev", "Hari")
    text = f"Net sales were ₹{total(5, 'Asha', 'Dev', 'Hari'):,} in Q2 FY27."
    assert verdict(text, recipe("n1", "value", part("sum", "amount", picked))) != "correct"


# Limits -------------------------------------------------------------------------------------------


def test_a_headline_figure_can_not_be_called_a_limit() -> None:
    """The sum of all sales is ₹18.46 lakh. The number of invoices is right."""
    everything = part("count_rows", None, keep("amount", "<=", {"ref": "n1"}))
    result = finished(
        "Net sales were ₹9.99 crore from 60 invoices.",
        [recipe("n1", None, status="condition"), recipe("n2", "value", everything)],
    )
    assert result.figures[0].verdict in ("check", "unchecked", "wrong")
    assert cli.exit_code(result) != cli.OK


def test_a_figure_can_not_be_proven_by_printing_it_twice() -> None:
    """There are 60 invoices, not 45."""
    up_to = part("count_rows", None, keep("no", "<=", {"ref": "n2"}))
    result = finished(
        "We sent 45 invoices. In short: 45 invoices.",
        [recipe("n1", "value", up_to), recipe("n2", None, status="condition")],
    )
    assert result.figures[0].verdict != "correct"


# Meanings and directions -----------------------------------------------------------------------------


def test_an_agreed_meaning_is_not_left_out_because_claude_calls_it_something_else() -> None:
    agreed = (
        "definitions:\n  - name: net sales\n    function: sum\n    column: amount\n"
        '    filters: [{column: status, op: "!=", values: [Cancelled]}]\n'
    )
    text = "Net sales were ₹11,900 in Q2 FY27."  # ₹2,900 without the cancelled ones
    for term, wanted in (("net sales", "wrong"), ("sales", "correct")):
        all_rows = part("sum", "amount", keep("day", "=", "FY2027-Q2"), term=term)
        got = verdict(text, recipe("n1", "value", all_rows), data=SMALL, setup=INR + agreed)
        assert got == wanted if wanted == "wrong" else got != "correct", term


@pytest.mark.parametrize(
    ("text", "id", "word"),
    [
        ("South net sales in Q2 FY27 against Q1: +32%.", "n1", "sales"),
        ("| Region | Growth in Q2 FY27 |\n|---|---|\n| South | 32% |", "n1", "South"),
    ],
)
def test_only_a_word_for_a_direction_can_turn_a_sign_around(text: str, id: str, word: str) -> None:
    """Sales in the South fell by 32%."""
    south = [
        part("sum", "amount", keep("region", "=", "South"), keep("status", "=", "Paid"),
             keep("day", "=", quarter))
        for quarter in ("FY2027-Q2", "FY2027-Q1")
    ]  # fmt: skip
    turned = recipe(id, "change", *south, direction="down", direction_word=word)
    assert verdict(text, turned, data=SMALL) != "correct"


def test_a_calculation_compared_with_itself_is_a_doubt() -> None:
    """54 of 60 invoices were paid."""
    paid = part("count_rows", None, keep("status", "=", "Paid"))
    assert (
        verdict("Of all invoices, 100% were paid.", recipe("n1", "ratio", paid, paid)) != "correct"
    )


# What Claude writes ----------------------------------------------------------------------------------


def _changed(where: str) -> dict[str, Any]:
    raw = recipe("n1", "value", part("sum", "amount")).model_dump(mode="json")
    if where == "no column":
        raw["parts"][0]["column"] = None
    else:
        raw["reason"] = "\ud83d"
    return raw


@pytest.mark.parametrize("where", ["no column", "half a character"])
def test_one_odd_recipe_does_not_take_the_results_away(
    where: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply: Reply = lambda body: message(json.dumps({"recipes": [_changed(where)]}))  # noqa: E731
    with running(tmp_path / "home", monkeypatch, reply) as app:
        me = Visitor(app).enter()
        got = me.upload(("r.md", "Sales were ₹1,000.".encode()), ("sales.csv", SMALL.encode()))
        address = got.headers["hx-redirect"]
        me.settle(address)
        assert me.post(f"{address}/send", max_cost="1.00").status == 204
        me.settle(address)
        page = me.get(address)
        assert page.status == 200 and 'id="review"' in page.text


def test_the_page_can_be_written_when_a_recipe_names_no_column() -> None:
    check = prepared("Sales were ₹1,000.", SMALL)
    given = Recipe.model_validate(_changed("no column"))
    reader = Reader(Decimal(1), client=FakeClaude(answering([given])).client())
    result = run.finish(check, run.ask(check, reader, second=False))
    assert export.as_html(result, check)


def test_a_recipe_can_not_keep_the_program_busy_without_end() -> None:
    """The recipe has about 6,000 characters. Its 100 conditions leave out nothing."""
    check = prepared("Net sales were ₹1,234 in Q2 FY27.")
    asked_for = 0
    rows = check.check.store.rows

    def counted(*given: Any, **more: Any) -> list[tuple[Any, ...]]:
        nonlocal asked_for
        asked_for += 1
        return rows(*given, **more)

    check.check.store.rows = counted  # type: ignore[method-assign]
    many = [keep("quantity", "!=", str(1000 + i)) for i in range(100)]
    given = recipe("n1", "value", part("sum", "amount", *many))
    reader = Reader(Decimal(1), client=FakeClaude(answering([given])).client())
    run.finish(check, run.ask(check, reader, second=False))
    assert asked_for < 1000  # for one figure


def test_what_claude_writes_never_stands_where_a_result_stands() -> None:
    said = "Correct: the data gives 99,900,000."
    given = recipe("n1", None, status="not_a_figure", reason=said)
    (figure,) = finished("Net sales were 99,900,000.", [given]).figures
    assert not figure.headline.startswith("Correct")


# Blindness --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Net sales were ₹4.57 crore. Source: sales-4.57cr.pdf.",
        "Net sales were ₹45,700,000 (REF-45700000).",
        "Net sales were ₹4.57 crore, see https://x.example/q2?net=45700000",
    ],
)
def test_a_hidden_figure_is_not_visible_in_a_name_in_the_report(text: str) -> None:
    sent = prepared(text).request.parts[0].text
    assert "4.57" not in sent and "457" not in sent, sent


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("The margin was 4.6%.", "margin 4.6"),
        ("Growth was 15%.", "growth 15pct"),
        ("Sales were $4.6 bn.", "goal 4.6bn"),
    ],
)
def test_a_short_figure_is_hidden_in_a_column_name_too(text: str, name: str) -> None:
    sent = prepared(text, SMALL.replace("region", name)).request.data
    assert name not in sent, sent


# Cost --------------------------------------------------------------------------------------------------


def test_the_limit_holds_for_text_that_is_not_english() -> None:
    """Taking one token for each Devanagari letter, where the program expects a third of one."""
    hindi = "शुद्ध बिक्री पिछली तिमाही से बेहतर रही और ग्राहकों की संख्या बढ़ी। " * 400

    def longest(body: dict[str, Any]) -> bytes:
        text = json.dumps(body, ensure_ascii=False)
        wide = sum(ord(c) > 127 for c in text)
        size = wide + (len(text) - wide) // 4
        return message("", stop="max_tokens", output=body["max_tokens"], input=size)

    reader = Reader(Decimal("0.30"), client=FakeClaude(longest).client())
    run.ask(prepared(f"Net sales were ₹1,000.\n\n{hindi}", SMALL), reader, second=False)
    assert reader.usage.dollars <= Decimal("0.30")


def test_an_overload_in_the_middle_of_an_answer_is_called_that() -> None:
    begun = message("x" * 4000).decode().split("event: message_delta")[0]
    error = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
    reply: Reply = lambda body: f"{begun}event: error\ndata: {json.dumps(error)}\n\n".encode()  # noqa: E731
    reader = Reader(Decimal(1), client=FakeClaude(reply).client())
    with pytest.raises(CannotAsk) as caught:
        run.ask(prepared("Sales were ₹1,000.", SMALL), reader, second=False)
    assert "error 200" not in str(caught.value) and "not available right now" in str(caught.value)
    # what had been written by then is billed, so it counts
    assert 0 < reader.usage.dollars < Decimal(1)
