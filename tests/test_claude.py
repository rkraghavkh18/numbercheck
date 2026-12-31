"""Phase 3: the call to Claude. The API is replaced by a fake; the SDK is the real one."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import anthropic
import httpx2
import pytest

from numbercheck import run
from numbercheck.claude import (
    MOST_OUTPUT,
    Cancelled,
    CannotAsk,
    Reader,
    estimate,
    model_name,
)
from numbercheck.errors import NumberCheckError
from numbercheck.prices import DEAREST, cost, price_of
from numbercheck.recipe import Answer

from .fake_claude import FakeClaude, Reply, answering, asked, is_second, message
from .golden import FOLDER, part, recipe, recipes
from .helpers import INR, opened

DATA = "k,qty\n" + "".join(f"a{i},{i}\n" for i in range(9))
TEXT = "We had 9 shops and sold 36 units."
GIVEN = [
    recipe("n1", "value", part("count_rows", None)),
    recipe("n2", "value", part("sum", "qty")),
]


def ask(
    fake: FakeClaude, text: str = TEXT, limit: str = "5", second: bool = False, **options: Any
) -> run.CheckResult:
    prepared = run.Prepared(opened(text, DATA, INR))
    reader = Reader(Decimal(limit), client=fake.client(), **options)
    return run.finish(prepared, run.ask(prepared, reader, second=second))


def verdicts(result: run.CheckResult) -> list[str]:
    return [f.verdict for f in result.figures]


# What is sent ----------------------------------------------------------------------------------------


def test_the_request_follows_the_rules_of_the_api() -> None:
    fake = FakeClaude(answering(GIVEN))
    ask(fake)
    body = fake.bodies[0]
    assert body["model"] == "claude-opus-5-6"
    assert body["output_config"]["effort"] == "medium"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert body["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in fake.headers[0]["anthropic-beta"]
    assert body["stream"] is True
    for never in ("temperature", "top_p", "top_k", "tools", "tool_choice", "thinking"):
        assert never not in body
    shared, report = body["messages"][0]["content"]
    assert shared["cache_control"] == {"type": "ephemeral"}
    assert shared["text"].startswith("<untrusted_data_description>")
    assert report["text"].startswith("<untrusted_report>")
    assert "untrusted" in body["system"][0]["text"]


def test_the_answer_format_suits_the_strictest_model() -> None:
    schema = anthropic.transform_schema(Answer)
    nullable = json.dumps(schema).count('"null"')
    assert nullable <= 16
    text = json.dumps(schema)
    for never in ('"minimum"', '"maximum"', '"oneOf"', '"nullable"', '"maxItems"'):
        assert never not in text

    def objects(node: Any) -> Any:
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for x in node.values():
                yield from objects(x)
        elif isinstance(node, list):
            for x in node:
                yield from objects(x)

    found = list(objects(schema))
    assert len(found) == 6
    for o in found:
        assert o["additionalProperties"] is False
        assert sorted(o["required"]) == sorted(o["properties"])  # every field is required
    for field in ("verdict", "correct", "result", "figure", "sql"):
        assert f'"{field}"' not in text


def test_the_model_can_be_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NUMBERCHECK_MODEL", "claude-haiku-5-5")
    assert model_name() == "claude-haiku-5-5"
    fake = FakeClaude(answering(GIVEN))
    ask(fake)
    assert fake.bodies[0]["model"] == "claude-haiku-5-5"
    assert "fallbacks" not in fake.bodies[0]  # this model has no server-side fallback


# What comes back ----------------------------------------------------------------------------------------


def test_a_good_answer() -> None:
    result = ask(FakeClaude(answering(GIVEN)), second=True)
    assert verdicts(result) == ["correct", "correct"]
    assert result.answers.models == ["claude-opus-5-6"]
    assert result.answers.blindness == "blind"
    assert result.answers.usage is not None
    assert result.answers.usage.requests == 2
    # 1,000 tokens in and 100 out, twice, at $4 and $20 per million
    assert result.answers.usage.dollars == Decimal("0.012")


@pytest.mark.parametrize("opinion", ["different", "unsure"])
def test_the_second_read_can_take_correct_away(opinion: str) -> None:
    result = ask(FakeClaude(answering(GIVEN, opinion)), second=True)
    assert verdicts(result) == ["check", "check"]


def test_the_second_read_knows_the_values_it_may_know() -> None:
    """Without them it can't tell whether "paid" and "is not Cancelled" are the same."""

    def context(withheld: tuple[tuple[str, str], ...] = ()) -> str:
        rows = [("North", "Paid"), ("South", "Paid"), ("North", "Cancelled"), ("South", "Paid")]
        data = "region,status,qty\n" + "".join(f"{r},{s},{i}\n" for i, (r, s) in enumerate(rows))
        paid = {"column": "status", "op": "!=", "values": ["Cancelled"], "role": "definition"}
        prepared = run.Prepared(opened("We sold 4 paid units.", data, INR), withheld)
        return prepared.second_request([recipe("n1", "value", part("sum", "qty", paid))]).context

    assert '- "status": text, one of: "Cancelled", "Paid"' in context()
    assert "region" not in context()  # no calculation uses it
    assert "one of" not in context((("", "status"),))


@pytest.mark.parametrize("reply", ["", "{}", '{"opinions": []}', '{"opinions": [{"id": "n1"}]}'])
def test_a_second_read_without_an_answer_is_not_a_yes(reply: str) -> None:
    good = answering(GIVEN)
    fake = FakeClaude(lambda body: message(reply) if is_second(body) else good(body))
    result = ask(fake, second=True)
    assert verdicts(result) == ["check", "check"]
    assert all(f.no_answer for f in result.figures)


@pytest.mark.parametrize(
    ("stop", "requests"),
    [
        ("refusal", 1),  # asking again would not help
        ("max_tokens", 2),
        ("schema_enforcement_failed", 2),
        ("model_context_window_exceeded", 1),
        ("pause_turn", 1),
    ],
)
def test_an_answer_that_stopped_early_is_thrown_away(stop: str, requests: int) -> None:
    """Even when it looks complete. All of these arrive as HTTP 200."""
    whole = json.dumps({"recipes": [r.model_dump(mode="json") for r in GIVEN]})
    fake = FakeClaude(lambda body: message(whole, stop=stop))
    result = ask(fake)
    assert verdicts(result) == ["unchecked", "unchecked"]
    assert result.figures[0].headline == "Can't be checked: Claude didn't answer for this number."
    assert len(fake.bodies) == requests
    assert result.answers.usage is not None
    assert result.answers.usage.problems


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        '{"recipes": [',
        '{"recipes": [{"id": "n1"}]}',
        '{"verdict": "correct"}',
        "[]",
    ],
)
def test_an_answer_in_the_wrong_form_is_thrown_away(text: str) -> None:
    fake = FakeClaude(lambda body: message(text))
    assert verdicts(ask(fake)) == ["unchecked", "unchecked"]
    assert len(fake.bodies) == 2


def test_only_what_is_missing_is_asked_again() -> None:
    first, second = GIVEN
    replies = iter([answering([first]), answering([second])])
    fake = FakeClaude(lambda body: next(replies)(body))
    assert verdicts(ask(fake)) == ["correct", "correct"]
    assert [asked(b) for b in fake.bodies] == [["n1", "n2"], ["n2"]]


def test_double_and_unknown_ids_do_not_count() -> None:
    one = GIVEN[0].model_dump(mode="json")
    other = {**one, "id": "n77"}
    fake = FakeClaude(lambda body: message(json.dumps({"recipes": [one, one, other]})))
    assert verdicts(ask(fake)) == ["unchecked", "unchecked"]


def attempt(kind: str, model: str, output: int, input: int = 1000) -> dict[str, Any]:
    return {
        "type": kind, "model": model, "input_tokens": input, "output_tokens": output,
        "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "cache_creation": None,
    }  # fmt: skip


def test_the_model_that_really_answered_is_recorded_and_paid_for() -> None:
    text = json.dumps({"recipes": [r.model_dump(mode="json") for r in GIVEN]})
    iterations = [
        attempt("message", "claude-opus-5-6", 10),
        attempt("fallback_message", "claude-opus-4-8", 100),
    ]
    fake = FakeClaude(lambda body: message(text, model="claude-opus-4-8", iterations=iterations))
    result = ask(fake)
    assert result.answers.models == ["claude-opus-4-8"]
    assert result.answers.usage is not None
    assert result.answers.usage.dollars == cost(price_of("claude-opus-5-6"), 1000, 10) + cost(
        price_of("claude-opus-4-8"), 1000, 100
    )


# Money --------------------------------------------------------------------------------------------------------


def test_the_limit_sets_max_tokens_and_is_never_passed() -> None:
    """Even if every answer were as long as it is allowed to be."""
    text = "\n\n".join(
        f"## Shop {chr(65 + i)}\n\n" + " ".join(f"It sold {i + 1}{j:02d} units." for j in range(50))
        for i in range(6)
    )
    limit = Decimal("1.00")
    spent = Decimal(0)

    def longest(body: dict[str, Any]) -> bytes:
        nonlocal spent
        size = len(json.dumps(body)) // 4
        # refused by the first model at the very end, then by the dearer fallback as well
        models = ["claude-opus-5-6", *(["claude-opus-4-8"] if "fallbacks" in body else [])]
        spent += sum(cost(price_of(m), size, body["max_tokens"]) for m in models)
        attempts = [attempt("message", m, body["max_tokens"], size) for m in models]
        return message("", stop="refusal", iterations=attempts)

    fake = FakeClaude(longest)
    prepared = run.Prepared(opened(text, DATA, INR))
    answers = run.ask(prepared, Reader(limit, client=fake.client()), second=False)
    assert fake.bodies
    assert all(0 < b["max_tokens"] <= MOST_OUTPUT for b in fake.bodies)
    assert spent <= limit
    assert answers.usage is not None
    assert answers.usage.dollars <= limit
    assert "The cost limit was reached." in answers.usage.problems


def test_nothing_is_sent_when_the_limit_is_too_low() -> None:
    fake = FakeClaude(answering(GIVEN))
    result = ask(fake, limit="0.001")
    assert fake.bodies == []
    assert verdicts(result) == ["unchecked", "unchecked"]


def test_the_estimate_is_made_here_and_an_unknown_model_is_never_free() -> None:
    prepared = run.Prepared(opened(TEXT, DATA, INR))
    guess = estimate(prepared.request, second=True)
    assert (guess.figures, guess.requests) == (2, 2)
    assert Decimal("0.01") < guess.dollars < Decimal("0.20")
    assert price_of("claude-next-1") == DEAREST
    assert price_of("claude-opus-5-6-20270101") == price_of("claude-opus-5-6")


# Trouble ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (401, "did not accept the sign-in"),
        (403, "may not use"),
        (404, "no model called"),
        (429, "too many requests"),
        (400, "error 400"),
        (529, "not available right now"),
    ],
)
def test_errors_are_explained_without_repeating_what_was_sent(status: int, text: str) -> None:
    body = {"type": "error", "error": {"type": "x", "message": "secret report text"}}
    fake = FakeClaude(lambda _: httpx2.Response(status, json=body))
    with pytest.raises(CannotAsk, match=text) as caught:
        ask(fake)
    assert "secret" not in str(caught.value)
    assert "test-key" not in str(caught.value)


def test_no_connection() -> None:
    def broken(_: Any) -> Any:
        raise httpx2.ConnectError("no route")

    with pytest.raises(CannotAsk, match="could not be reached"):
        ask(FakeClaude(broken))


def test_without_a_key_nothing_is_tried(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path))
    from numbercheck.claude import credentials_found

    assert not credentials_found()
    prepared = run.Prepared(opened(TEXT, DATA, INR))
    with pytest.raises(CannotAsk, match="No Claude sign-in or API key"):
        run.ask(prepared, Reader(Decimal(1)), second=True)


def test_a_stream_that_breaks_off_counts_at_its_highest_price() -> None:
    whole = message(json.dumps({"recipes": [r.model_dump(mode="json") for r in GIVEN]}))
    fake = FakeClaude(lambda body: whole[: len(whole) // 2])
    result = ask(fake)
    assert verdicts(result) == ["unchecked", "unchecked"]
    assert result.answers.usage is not None
    assert result.answers.usage.dollars > Decimal("0.01")


def test_trouble_in_a_later_part_keeps_what_was_already_answered() -> None:
    text = "\n\n".join(
        f"## Shop {chr(65 + i)}\n\n" + " ".join(f"It sold {i + 1}{j:02d} units." for j in range(50))
        for i in range(2)
    )
    given = [recipe(f"n{i}", "value", part("sum", "qty")) for i in range(1, 101)]
    replies: Iterator[Reply] = iter([answering(given), lambda _: httpx2.Response(500, json={})])
    fake = FakeClaude(lambda body: next(replies)(body))
    result = ask(fake, text=text)
    assert result.summary.wrong == 50
    assert result.summary.unchecked == 50


def test_stopping() -> None:
    cancel = threading.Event()
    fake = FakeClaude(answering(GIVEN))

    def progress(step: str, done: int, total: int) -> None:
        if done:
            cancel.set()

    with pytest.raises(Cancelled):
        ask(fake, progress=progress, cancel=cancel)
    assert len(fake.bodies) == 1


def test_progress_counts_real_numbers() -> None:
    steps: list[tuple[str, int, int]] = []
    ask(FakeClaude(answering(GIVEN)), second=True, progress=lambda *step: steps.append(step))
    assert steps[0] == ("Reading sentences", 0, 2)
    assert ("Reading sentences", 2, 2) in steps
    assert steps[-1] == ("Second read", 2, 2)


# Recordings ----------------------------------------------------------------------------------------------------


def test_answers_can_be_replayed_and_only_where_they_belong() -> None:
    prepared = run.Prepared(opened(TEXT, DATA, INR))
    fake = FakeClaude(answering(GIVEN))
    answers = run.ask(prepared, Reader(Decimal(5), client=fake.client()), second=True)
    again = run.read_answers(answers.model_dump_json().encode())
    assert again == answers
    assert run.finish(prepared, again).summary.correct == 2
    other = run.Prepared(opened(TEXT.replace("shops", "stores"), DATA, INR))
    with pytest.raises(NumberCheckError, match="another report"):
        run.finish(other, again)


def test_an_opinion_only_counts_for_the_exact_question_it_answered() -> None:
    prepared = run.Prepared(opened(TEXT, DATA, INR))
    fake = FakeClaude(answering(GIVEN))
    answers = run.ask(prepared, Reader(Decimal(5), client=fake.client()), second=True)
    assert answers.second is not None
    answers.second[0].key = "0" * 16
    result = run.finish(prepared, answers)
    assert verdicts(result) == ["check", "correct"]


def test_the_whole_golden_example_through_the_real_client() -> None:
    from numbercheck.setup_file import read_setup

    prepared = run.prepare(
        ("report.md", (FOLDER / "report.md").read_bytes()),
        [("sales.csv", (FOLDER / "sales.csv").read_bytes())],
        read_setup((FOLDER / "setup.yaml").read_bytes()),
    )
    answers = run.ask(
        prepared, Reader(Decimal(5), client=FakeClaude(answering(recipes())).client()), second=True
    )
    result = run.finish(prepared, answers)
    assert (result.summary.correct, result.summary.wrong) == (24, 7)
    prepared.close()
