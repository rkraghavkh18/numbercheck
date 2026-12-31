"""The measuring code: a wrong score would be worse than no score.

NumberCheck itself is never run on the final set here.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import httpx2
import pytest

from evals import agents, generate, measure, plain, score, truth, wording
from evals.align import pair
from evals.perfect import read_perfectly
from evals.truth import Amount, Calc, Rows
from numbercheck.claude import Reader
from numbercheck.recipe import Recipe

from .fake_claude import FakeClaude, answering, message

SETS = generate.HERE / "sets"
SPLITS = ("dev", "final", "larger", "largest")
FOLDERS = [f for split in SPLITS for f in sorted((SETS / split).iterdir())]

# The final set, as it was when it was measured. If this fails, something changed the reports after
# the fact: get them back from git, don't change the line.
FINAL_SET = "2702ef0c279511c90eaa7372623528a9b3af6430e5efee2d7ea505c96ae06123"


# The true answers -----------------------------------------------------------------------------

SALES = b"""day,region,status,amount,cost
2026-01-05,North,Paid,100.10,40
2026-01-20,South,Paid,50.00,30
2026-02-02,North,Cancelled,900.00,1
2026-02-03,North,Paid,49.90,20
2026-04-01,North,Paid,300.00,100
"""
Q1 = ((2026, 1), (2026, 2), (2026, 3))
PAID = Rows("sales", "day", Q1, leave_out=(("status", "Cancelled"),))
NORTH = Rows("sales", "day", Q1, (("region", "North"),), (("status", "Cancelled"),))
Q2 = Rows("sales", "day", ((2026, 4),))


def amount(how: Any, rows: Rows, column: str = "amount", minus: str = "") -> Amount:
    return Amount(how, rows, column, minus)


@pytest.mark.parametrize(
    ("calc", "expected"),
    [  # each worked out by hand from the five rows above
        (Calc("value", (amount("sum", PAID),)), "200"),
        (Calc("value", (amount("sum", NORTH),)), "150"),
        (Calc("value", (amount("rows", PAID),)), "3"),
        (Calc("value", (amount("different", PAID, "region"),)), "2"),
        (Calc("value", (amount("largest", PAID),)), "100.10"),
        (Calc("value", (amount("average", PAID),)), "200/3"),
        (Calc("value", (amount("sum", PAID, "amount", "cost"),)), "110"),
        (Calc("gap", (amount("sum", Q2), amount("sum", PAID))), "100"),
        (Calc("change", (amount("sum", Q2), amount("sum", PAID))), "1/2"),
        (Calc("share", (amount("sum", NORTH), amount("sum", PAID))), "3/4"),
        (Calc("moved", (amount("sum", Q2, "cost"), amount("sum", Q2), amount("sum", PAID, "cost"), amount("sum", PAID))), "-7/60"),
        (Calc("value", (amount("rows", Rows("sales", "day", Q1, above=("amount", Fraction(50)))),)), "2"),
    ],
)  # fmt: skip
def test_the_true_answers_are_right(calc: Calc, expected: str) -> None:
    value = Fraction(1)
    for i, piece in enumerate(expected.split("/")):
        value = value / Fraction(piece) if i else Fraction(piece)
    assert truth.answer(truth.read({"sales": SALES}), calc) == value


def test_nothing_left_out_counts_the_cancelled_rows() -> None:
    everything = truth.with_everything(Calc("value", (amount("sum", PAID),)))
    assert truth.answer(truth.read({"sales": SALES}), everything) == 1100


def test_the_true_answers_do_not_use_numbercheck() -> None:
    for name in ("truth", "companies", "wording", "files", "generate"):
        tree = ast.parse((generate.HERE / f"{name}.py").read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            names += [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not [n for n in names if "numbercheck" in n], name


# The two sets ---------------------------------------------------------------------------------


def test_the_two_sets_share_no_sentence() -> None:
    def said(split: dict[str, list[str]]) -> set[str]:
        out = set()
        for texts in split.values():
            for text in texts:
                out.add(re.sub(r"\W+", " ", re.sub(r"<[^>]*>|\{[^}]*\}", "X", text)).casefold())
        return out

    assert not said(wording.DEV) & said(wording.FINAL)


def test_the_final_set_did_not_change() -> None:
    assert generate.checksum(SETS / "final") == FINAL_SET


@pytest.mark.parametrize("split", SPLITS)
def test_the_generator_makes_the_same_reports_again(split: str, tmp_path: Path) -> None:
    generate.build(split, tmp_path)

    def files(folder: Path) -> dict[str, bytes]:
        """Word, PDF and Excel files hold the same text, and the time when they were made."""
        return {
            p.relative_to(folder).as_posix(): b"" if p.suffix in (".docx", ".pdf", ".xlsx") else p.read_bytes()
            for p in folder.rglob("*")
            if p.is_file()
        }  # fmt: skip

    assert files(tmp_path) == files(SETS / split)


def test_the_plan_of_the_brief_is_met() -> None:
    entries = {
        split: [e for f in sorted((SETS / split).iterdir()) for e in measure.facts_of(f)["numbers"]]
        for split in ("dev", "final")
    }
    assert [len(list((SETS / s).iterdir())) for s in ("dev", "final")] == [8, 16]
    for found in entries.values():
        planted = [e["mistake"] for e in found if e["mistake"]]
        assert set(planted) == set(generate.MISTAKES)
        assert len(planted) < len(found) / 4
        assert any(e["role"] == "outside" for e in found)


HEDGES = {
    word: side
    for split in wording.ABOUT.values()
    for side, words in split.items()
    for word in words
}
COUNTED = {w: str(i) for i, w in enumerate(generate.WORDS)}
WORDS = {"": 1, "thousand": 10**3, "million": 10**6, "lakh": 10**5, "crore": 10**7}


@pytest.mark.parametrize("folder", FOLDERS, ids=lambda f: f"{f.parent.name}-{f.name}")
def test_right_numbers_are_right_and_planted_ones_are_wrong(folder: Path) -> None:
    """Worked out again from what is printed, without using the generator's rounding."""
    text = (folder / "report.md").read_text(encoding="utf-8")
    for e in measure.facts_of(folder)["numbers"]:
        assert text.startswith(e["digits"] + e["after"], e["at"])
        if e["role"] != "figure":
            assert e["true"] is None or e["role"] == "limit"
            continue
        printed = Fraction(COUNTED.get(e["digits"].casefold(), e["digits"].replace(",", "")))
        step = Fraction(1, 10 ** len(e["digits"].partition(".")[2]))
        true, single = abs(Fraction(e["true"])), abs(Fraction(e["true_in_single_units"]))
        close = abs(printed - true) <= step / 2 + Fraction(1, 10**6)
        if e["hedge"]:  # "just under", "more than" and "about" have a side and some room
            side = {"under": printed > true, "over": printed < true}.get(HEDGES[e["hedge"]], True)
            close = side and abs(printed - true) <= true / 10
        unit = e["after"].strip()
        if (
            unit in WORDS and unit and not e["hedge"]
        ):  # a table says its unit in the heading, so it isn't seen here
            close = close and abs(printed * WORDS[unit] - single) <= WORDS[unit] * step
        same_kind = (unit == "percentage points") == (e["calc"].startswith("moved"))
        if e["mistake"] == "wrong direction":
            assert close and same_kind
            assert e["direction_word"] or e["text"][0] in "+−"  # a word, or a sign in a table
        elif e["mistake"] == "percent for points":
            assert close and not same_kind
        elif e["mistake"]:
            assert not close, e
        else:
            assert close and same_kind, e


# Who is who -----------------------------------------------------------------------------------


def test_numbers_are_paired_in_reading_order() -> None:
    entries = [{"digits": d} for d in ("4.57", "12", "12", "1,200", "three")]
    found = [("a", "₹4.57 crore"), ("b", "12%"), ("x", "99"), ("c", "$1,200"), ("d", "Three")]
    assert pair(entries, found) == {0: "a", 1: "b", 3: "c", 4: "d"}


@pytest.mark.parametrize("folder", FOLDERS, ids=lambda f: f"{f.parent.name}-{f.name}")
def test_plain_claude_sees_each_number_with_its_id(folder: Path) -> None:
    facts = measure.facts_of(folder)
    sent = plain.message(folder, facts)
    for e in facts["numbers"]:
        assert f"{e['digits']}{e['after']}{{n{e['index'] + 1}}}" in sent
    given = re.sub(r"\{n\d+\}", "", sent.partition("<report>\n")[2].partition("</report>")[0])
    assert given == (folder / "report.md").read_text(encoding="utf-8")
    assert "mistake" not in sent and "true_in_single_units" not in sent


# Money ----------------------------------------------------------------------------------------


def test_the_limit_holds_even_for_checks_that_run_at_once(tmp_path: Path) -> None:
    path = tmp_path / "spent.json"
    purse = measure.Purse(path, Decimal(4))
    assert purse.hold(Decimal("1.5")) and purse.hold(Decimal("1.5"))
    assert not purse.hold(Decimal("1.5"))  # the two that still run could use it up
    purse.pay(Decimal("1.5"), {"dollars": "0.40"})
    assert purse.hold(Decimal("1.5"))
    purse.pay(Decimal("1.5"), {"dollars": "1.50"})
    purse.pay(Decimal("1.5"), {"dollars": "1.50"})
    assert measure.Purse(path, Decimal(4)).spent == Decimal("3.40")  # remembered in the file
    assert not measure.Purse(path, Decimal(4)).hold(Decimal("0.61"))


# A dry run: everything but the real Claude ------------------------------------------------------


def reader(fake: FakeClaude) -> Callable[[Decimal], Reader]:
    return lambda most: measure.Timed(most, client=fake.client())


def perfect(tmp_path: Path) -> tuple[Path, list[Recipe]]:
    """One development report, and what a perfect reader would say about it."""
    report = generate.build("dev", tmp_path / "sets" / "dev")[0]
    folder = tmp_path / "sets" / "dev" / report.name
    prepared = measure.open_report(folder)
    recipes, _ = read_perfectly(report, prepared)
    prepared.close()
    return folder, recipes


def verdicts_of_plain(folder: Path, wrong: dict[str, str]) -> bytes:
    answers = []
    for e in measure.facts_of(folder)["numbers"]:
        verdict = {"limit": "limit", "outside": "cannot_check"}.get(e["role"], "correct")
        value = f"{abs(Decimal(e['true'])):.3f}" if e["role"] == "figure" else ""
        id = f"n{e['index'] + 1}"
        answers.append({
            "id": id, "calculation": "added up", "right_value": value,
            "verdict": wrong.get(id, "wrong" if e["mistake"] else verdict),
        })  # fmt: skip
    return message(json.dumps({"answers": answers}))


def test_a_dry_run_gives_the_scores_that_it_should(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder, recipes = perfect(tmp_path)
    where = tmp_path / "results" / "dev-0"
    purse = measure.Purse(tmp_path / "spent.json")
    entries = measure.facts_of(folder)["numbers"]
    planted = [e for e in entries if e["mistake"]]
    right = [e for e in entries if e["role"] == "figure" and not e["mistake"]]

    # NumberCheck: a perfect first read, and a second read that doubts everything
    fake = FakeClaude(answering(recipes, "unsure"))
    said = measure.measure(folder, "numbercheck", where, purse, reader(fake))
    assert "FAILED" not in said and "NOT ASKED" not in said
    for e in planted + right:  # what it was sent holds no figure of the report
        if len(e["digits"]) > 4:
            assert e["digits"] not in fake.sent()

    # plain Claude: misses one planted mistake, and calls one right number wrong
    missed, blamed = f"n{planted[0]['index'] + 1}", f"n{right[0]['index'] + 1}"
    answer = verdicts_of_plain(folder, {missed: "correct", blamed: "wrong"})
    measure.measure(folder, "plain", where, purse, reader(FakeClaude(lambda body: answer)))

    measure.about(where, "dev")
    monkeypatch.setattr(score, "HERE", tmp_path)
    monkeypatch.setattr(score, "RESULTS", tmp_path / "results")
    monkeypatch.setattr("sys.argv", ["score", "dev-0"])
    score.main()
    out = json.loads((where / "score.json").read_text())
    (where / "score.json").write_text("as measured")
    score.main()  # a later count, perhaps with a changed program, leaves the measured score alone
    assert (where / "score.json").read_text() == "as measured"

    assert out["one read"]["planted"] == {"wrong": len(planted)}
    assert out["one read"]["right"] == {"correct": len(right)}
    assert out["one read"]["caught_with_the_right_figure"] == len(planted)
    assert out["numbercheck"]["planted"].get("correct", 0) == 0
    assert out["numbercheck"]["right"] == {"check": len(right)}  # doubted, so not Correct
    assert out["plain"]["planted"] == {"correct": 1, "wrong": len(planted) - 1}
    assert out["plain"]["right"] == {"wrong": 1, "correct": len(right) - 1}
    for system in ("numbercheck", "one read", "plain"):
        assert out[system]["outside"] == {"unchecked": sum(e["role"] == "outside" for e in entries)}
    assert 0 < out["one read"]["dollars"] < out["numbercheck"]["dollars"]
    total = Decimal(str(out["numbercheck"]["dollars"])) + Decimal(str(out["plain"]["dollars"]))
    assert abs(purse.spent - total) < Decimal("0.001")
    shown = capsys.readouterr().out
    assert f"Missed: planted mistakes marked Correct | 1 of {len(planted)}" in shown
    assert f"plain | {folder.name} | {missed} " in (where / "differences.txt").read_text()


def test_an_answered_report_is_not_paid_for_twice(tmp_path: Path) -> None:
    folder, recipes = perfect(tmp_path)
    fake, purse = FakeClaude(answering(recipes)), measure.Purse(tmp_path / "spent.json")
    measure.measure(folder, "numbercheck", tmp_path / "r", purse, reader(fake))
    asked = len(fake.bodies)
    assert "answered before" in measure.measure(folder, "numbercheck", tmp_path / "r", purse, reader(fake))  # fmt: skip
    assert len(fake.bodies) == asked


def test_nothing_is_asked_when_the_limit_could_break(tmp_path: Path) -> None:
    folder, recipes = perfect(tmp_path)
    fake = FakeClaude(answering(recipes))
    purse = measure.Purse(tmp_path / "spent.json", Decimal("1.49"))
    assert "NOT ASKED" in measure.measure(folder, "numbercheck", tmp_path / "r", purse, reader(fake))  # fmt: skip
    assert not fake.bodies


def test_a_failed_check_is_no_answer_and_what_it_cost_counts(tmp_path: Path) -> None:
    folder, _ = perfect(tmp_path)

    def reply(body: dict[str, Any]) -> Any:
        return httpx2.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "no"}})  # fmt: skip

    purse = measure.Purse(tmp_path / "spent.json")
    said = measure.measure(folder, "numbercheck", tmp_path / "r", purse, reader(FakeClaude(reply)))
    assert "FAILED" in said and not (tmp_path / "r").exists()
    assert [e["report"] for e in purse.entries] == [folder.name]
    assert purse.hold(measure.LIMIT - purse.spent)  # nothing is still held back


def test_the_interval_around_a_share() -> None:
    low, high = score.interval(0, 80)  # Wilson: z² / (n + z²) = 3.8416 / 83.8416
    assert low == 0 and abs(high - 4.58) < 0.01
    low, high = score.interval(40, 80)
    assert abs(low - 39.3) < 0.05 and abs(high - 60.7) < 0.05


# The run without an API key ---------------------------------------------------------------------


def log_of(path: Path, *used: tuple[str, dict[str, Any]]) -> Path:
    """An agent's log as Claude Code writes it: one line for each block, the usage repeated."""
    lines: list[dict[str, Any]] = [{"type": "api-request", "timestamp": "2026-12-31T10:00:00.000Z"}]
    for i, (tool, given) in enumerate(used):
        said = {
            "id": f"msg_{i}", "model": "claude-opus-5-6", "usage": {"output_tokens": 700},
            "content": [{"type": "tool_use", "name": tool, "input": given}],
        }  # fmt: skip
        thought = {**said, "content": [{"type": "thinking", "thinking": ""}]}
        lines += [
            {"type": "assistant", "timestamp": "2026-12-31T10:00:05.000Z", "message": thought},
            {"type": "assistant", "timestamp": "2026-12-31T10:00:30.000Z", "message": said},
        ]
    path.write_text("\n".join(json.dumps(x) for x in lines), encoding="utf-8")
    return path


def test_agents_get_the_text_that_the_api_would_get(tmp_path: Path) -> None:
    folder, recipes = perfect(tmp_path)
    where = tmp_path / "results"
    fake = FakeClaude(answering(recipes))
    measure.measure(folder, "numbercheck", where, measure.Purse(tmp_path / "s.json"), reader(fake))
    sent = fake.bodies[0]
    asked = agents.task(folder, "first", where)
    assert asked
    assert asked.system == sent["system"][0]["text"]
    assert asked.text == "\n\n".join(c["text"] for c in sent["messages"][0]["content"])
    assert asked.prompt in json.loads(
        next(x for x in agents.script("r", "first", [asked]).splitlines() if x.startswith("const asks"))
        .removeprefix("const asks = ")
    )[0]["prompt"]  # fmt: skip
    assert "$ref" not in json.dumps(agents.flat(agents.FORMS["first"][0].model_json_schema()))


def test_the_answers_of_agents_are_scored_like_those_of_the_api(tmp_path: Path) -> None:
    folder, recipes = perfect(tmp_path)
    where = tmp_path / "results"
    given = [r.model_dump(mode="json") for r in recipes]
    asked = None
    for part in (given[:20], given[20:]):  # the second ask is only for what was missing
        asked = agents.task(folder, "first", where)
        assert asked
        log = agents.read_log(log_of(tmp_path / "log", ("StructuredOutput", {"recipes": part})))
        agents.take(where, "first", asked, log)
    assert asked and asked.ids == [r["id"] for r in given[20:]]
    assert agents.task(folder, "first", where) is None
    done = agents.load(where, folder.name, "first")
    assert (done.output_tokens, done.seconds) == (1400, 60)

    asked = agents.task(folder, "second", where)
    assert asked
    opinions = [{"id": i, "answer": "same", "reason": ""} for i in asked.ids]
    log = agents.read_log(log_of(tmp_path / "log", ("StructuredOutput", {"opinions": opinions})))
    agents.take(where, "second", asked, log)
    agents.combine(folder, where)
    saved = json.loads((where / f"{folder.name}.numbercheck.json").read_text(encoding="utf-8"))
    assert saved["answers"]["blindness"] == "blindness requested, not guaranteed"
    seen, extra = score.by_numbercheck(folder, saved, second=True)
    assert not extra
    out = score.tally(seen)
    assert set(out["planted"]) == {"wrong"} and set(out["right"]) == {"correct"}


def test_an_agent_that_used_a_tool_is_thrown_away(tmp_path: Path) -> None:
    folder, recipes = perfect(tmp_path)
    where = tmp_path / "results"
    asked = agents.task(folder, "first", where)
    assert asked
    answer = {"recipes": [r.model_dump(mode="json") for r in recipes]}
    log = agents.read_log(
        log_of(
            tmp_path / "log", ("Read", {"file_path": "truth.json"}), ("StructuredOutput", answer)
        )
    )
    assert "THROWN AWAY, it used Read" in agents.take(where, "first", asked, log)
    assert not agents.load(where, folder.name, "first").items
