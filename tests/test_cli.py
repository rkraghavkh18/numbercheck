"""Phase 3: the command line says what happened, and its exit code can be trusted."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from numbercheck import cli, run
from numbercheck.cli import FAILED, OK, PROBLEMS, main

from .fake_claude import FakeClaude, answering, message
from .golden import part, recipe

DATA = "k,qty\n" + "".join(f"a{i},{i}\n" for i in range(9))
GIVEN = [
    recipe("n1", "value", part("count_rows", None)),
    recipe("n2", "value", part("sum", "qty")),
]


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "report.md").write_text("We had 9 shops and sold 36 units.")
    (tmp_path / "sales.csv").write_text(DATA)
    return tmp_path


@pytest.fixture
def claude(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Let the command line find a sign-in, and answer in Claude's place."""

    def use(fake: FakeClaude) -> FakeClaude:
        client = fake.client()
        monkeypatch.setattr(cli, "credentials_found", lambda: True)
        monkeypatch.setattr("numbercheck.claude.Reader._connect", lambda self: client)
        return fake

    return use


def files(folder: Path) -> list[str]:
    return ["check", str(folder / "report.md"), str(folder / "sales.csv")]


def test_everything_correct_is_exit_code_0(
    folder: Path, claude: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = claude(FakeClaude(answering(GIVEN)))
    out = folder / "out.json"
    assert main([*files(folder), "--yes", "--json", str(out)]) == OK
    assert len(fake.bodies) == 1  # the second read is off unless it is asked for
    printed = capsys.readouterr()
    assert "2 numbers: 2 correct" in printed.out
    assert main([*files(folder), "--yes", "--second-read"]) == OK
    assert len(fake.bodies) == 3
    capsys.readouterr()
    assert "Estimated cost: about $" in printed.err
    saved = json.loads(out.read_text())
    assert saved["summary"]["correct"] == 2
    assert run.CheckResult.model_validate(saved).figures[0].verdict == "correct"


def test_a_wrong_figure_is_exit_code_1(folder: Path, claude: Any) -> None:
    claude(FakeClaude(answering(GIVEN)))
    (folder / "report.md").write_text("We had 9 shops and sold 63 units.")
    assert main([*files(folder), "--yes"]) == PROBLEMS


def test_a_number_without_an_answer_is_exit_code_2(folder: Path, claude: Any) -> None:
    claude(FakeClaude(answering(GIVEN[:1])))
    assert main([*files(folder), "--yes"]) == FAILED
    claude(FakeClaude(lambda body: message("", stop="refusal")))
    assert main([*files(folder), "--yes"]) == FAILED


def test_nothing_is_sent_without_a_yes(
    folder: Path, claude: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = claude(FakeClaude(answering(GIVEN)))
    assert main(files(folder)) == FAILED  # no terminal, so nobody can say yes
    assert "--yes" in capsys.readouterr().err
    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    replies = iter(["show", "what?", "n"])
    monkeypatch.setattr("builtins.input", lambda: next(replies))
    assert main(files(folder)) == FAILED
    assert "We had [[n1]] shops and sold [[n2]] units." in capsys.readouterr().out
    assert fake.bodies == []
    monkeypatch.setattr("builtins.input", lambda: "y")
    assert main(files(folder)) == OK
    assert fake.bodies


def test_what_is_shown_is_what_is_sent(
    folder: Path, claude: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*files(folder), "--show-request"]) == OK
    shown = capsys.readouterr().out
    fake = claude(FakeClaude(answering(GIVEN)))
    main([*files(folder), "--yes"])
    body = fake.bodies[0]
    assert body["system"][0]["text"] in shown
    for content in body["messages"][0]["content"]:
        assert content["text"] in shown


def test_without_a_key_it_says_how_to_get_one(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "credentials_found", lambda: False)
    assert main([*files(folder), "--yes"]) == FAILED
    printed = capsys.readouterr().err
    assert "Nothing was sent" in printed
    assert "ant auth login" in printed


def test_answers_can_be_saved_and_replayed(folder: Path, claude: Any) -> None:
    fake = claude(FakeClaude(answering(GIVEN)))
    saved = folder / "answers.json"
    assert main([*files(folder), "--yes", "--save-answers", str(saved)]) == OK
    sent = len(fake.bodies)
    assert main([*files(folder), "--replay", str(saved)]) == OK
    assert len(fake.bodies) == sent
    (folder / "sales.csv").write_text(DATA.replace("qty", "amount"))
    assert main([*files(folder), "--replay", str(saved)]) == FAILED


@pytest.mark.parametrize(
    ("extra", "says"),
    [
        (["--max-cost", "free"], "--max-cost"),
        (["--max-cost", "-1"], "--max-cost"),
        (["--max-cost", "nan"], "--max-cost"),
        (["--hold-back", "nope"], "no column"),
        (["--currency", "Rupees"], "INR"),
        (["--replay", "missing.json"], "No such file"),
        (["--setup", "missing.yaml"], "No such file"),
    ],
)
def test_mistakes_are_explained(
    folder: Path, extra: list[str], says: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*files(folder), *extra]) == FAILED
    assert says in capsys.readouterr().err


def test_a_file_that_is_refused_is_exit_code_2(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (folder / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0")
    assert main(["check", str(folder / "old.doc"), str(folder / "sales.csv")]) == FAILED
    assert "old.doc" in capsys.readouterr().err


def test_a_report_without_numbers_is_not_a_success(
    folder: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (folder / "report.md").write_text("All is well.")
    assert main(files(folder)) == FAILED
    assert "No numbers were found" in capsys.readouterr().out


def test_text_from_files_can_not_steer_the_terminal(
    folder: Path, claude: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    claude(FakeClaude(answering(GIVEN)))
    (folder / "report.md").write_text(
        "We had 9 shops\x1b[2J\x1b]0;pwned\x07 and sold 63\u202e units."
    )
    (folder / "sales.csv").write_text(DATA)
    main([*files(folder), "--yes"])
    main([*files(folder), "--show-request"])
    printed = capsys.readouterr().out
    assert "\x1b" not in printed
    assert "\u202e" not in printed
    assert "\x07" not in printed


def test_facts_can_be_given_as_options(folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (folder / "report.md").write_text("Sales in Q2 FY27 were ₹5.")
    (folder / "sales.csv").write_text("day,sales\n2026-07-01,5\n")
    assert main([*files(folder), "--show-request"]) == OK
    assert "its first month is not known" in capsys.readouterr().out
    facts = ["--fiscal-year-starts", "april", "--currency", "inr", "--amounts-in", "lakhs"]
    assert main([*files(folder), *facts, "--show-request"]) == OK
    printed = capsys.readouterr().out
    assert "FY2027 is 1 Apr 2026 to 31 Mar 2027" in printed
    assert "money in INR, in lakhs" in printed


def test_the_demo_runs_from_a_blind_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("numbercheck.claude.Reader._connect", None)  # nothing may be sent
    out = tmp_path / "demo.json"
    assert main(["demo", "--json", str(out)]) == PROBLEMS
    printed = capsys.readouterr().out
    assert "blindness requested, not guaranteed" in printed
    result = run.CheckResult.model_validate_json(out.read_bytes())
    verdicts = {f.id: f.verdict for f in result.figures}
    wrong = {"n5", "n8", "n10", "n11", "n14", "n21", "n33"}
    assert {i for i, v in verdicts.items() if v == "wrong"} == wrong
    assert (verdicts["n16"], verdicts["n23"]) == ("limit", "unchecked")
    # The second reader was not sure about one figure. It is left as it was recorded.
    assert {i for i, v in verdicts.items() if v == "check"} == {"n17"}
    assert result.summary.correct == 23
    assert result.answers.second is not None
    assert len(result.answers.second) == 31


def test_the_packaged_example_is_the_one_in_the_repository() -> None:
    packaged = cli.EXAMPLES / "meridian"
    source = Path(__file__).parent.parent / "examples" / "meridian"
    names = sorted(p.name for p in source.iterdir())
    assert names == sorted(p.name for p in packaged.iterdir())
    for name in names:
        assert (packaged / name).read_bytes() == (source / name).read_bytes()
