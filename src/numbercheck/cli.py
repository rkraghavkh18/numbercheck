"""The command line. It only reads options, calls the engine and prints."""

from __future__ import annotations

import argparse
import sys
import textwrap
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import export, run
from .claude import Cancelled, Reader, credentials_found, estimate, model_name
from .engine import LABELS, FigureResult, Verdict
from .errors import NumberCheckError
from .recipe import one_line
from .run import CheckResult, Prepared
from .setup_file import SCALES, Setup, read_setup

OK, PROBLEMS, FAILED = 0, 1, 2
ICONS: dict[Verdict, str] = {
    "correct": "✓",
    "wrong": "✗",
    "check": "?",
    "unchecked": "–",
    "limit": "·",
    "not_a_figure": "·",
}
EXAMPLES = Path(__file__).parent / "examples"
HOW_TO_SIGN_IN = """\
No Claude sign-in or API key was found, so the report can't be read. Nothing was sent.
  Sign in:       ant auth login   (the ant command: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)
  or use a key:  set ANTHROPIC_API_KEY in your terminal
  or try:        numbercheck demo   (needs neither)"""


def shown(text: str, longest: int = 2_000) -> str:
    """Text from a file or from Claude, safe for a terminal: one line, no control characters."""
    return one_line(text, longest)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="numbercheck", description="Spell-check for the numbers in a report."
    )
    parser.add_argument("--version", action="version", version=f"numbercheck {run.VERSION}")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("check", help="check a report against its data")
    check.add_argument("report", type=Path, help=".md, .txt, .docx or .pdf")
    check.add_argument("data", type=Path, nargs="+", help=".csv or .xlsx")
    check.add_argument("--setup", type=Path, help="a setup.yaml with the facts about the reports")
    check.add_argument("--replay", type=Path, help="use recorded answers; nothing is sent")
    check.add_argument("--max-cost", default="1.00", help="stop before this many dollars")
    _exports(check)
    check.add_argument("--save-answers", type=Path, metavar="FILE", help="for a later --replay")
    check.add_argument("--yes", action="store_true", help="send without asking first")
    check.add_argument(
        "--show-request", action="store_true", help="print exactly what would be sent, and stop"
    )
    check.add_argument(
        "--hold-back", action="append", default=[], metavar="COLUMN",
        help="don't send this column's values (COLUMN or TABLE.COLUMN); can be repeated",
    )  # fmt: skip
    check.add_argument(
        "--second-read", action=argparse.BooleanOptionalAction, default=False,
        help="let Claude compare each calculation with its sentence once more (off by default)",
    )  # fmt: skip
    facts = check.add_argument_group("facts that are never guessed (or put them in setup.yaml)")
    facts.add_argument("--fiscal-year-starts", metavar="MONTH")
    facts.add_argument("--currency", metavar="CODE", help="such as INR or USD")
    facts.add_argument("--amounts-in", choices=list(SCALES))
    facts.add_argument("--dates", choices=["day_first", "month_first"])
    facts.add_argument("--number-style", choices=["western", "indian", "european"])

    demo = commands.add_parser("demo", help="check the example report with recorded answers")
    _exports(demo)

    again = commands.add_parser(
        "recheck", help="work a saved result out again, without Claude, and compare"
    )
    again.add_argument("result", type=Path, help="the JSON file of an earlier check")
    again.add_argument("report", type=Path)
    again.add_argument("data", type=Path, nargs="+")

    web = commands.add_parser("serve", help="open the app in the browser")
    web.add_argument("--port", type=int, default=8717)
    web.add_argument("--no-browser", action="store_true", help="only print the link")
    web.add_argument(
        "--in-container", action="store_true",
        help="for the Docker image only: listen on all addresses inside the container",
    )  # fmt: skip

    commands.add_parser("mcp", help="let Claude Code do the reading (starts an MCP server)")
    return parser


def _exports(parser: argparse.ArgumentParser) -> None:
    files = parser.add_argument_group("write the result to a file")
    files.add_argument("--json", type=Path, metavar="FILE", help="everything, for recheck")
    files.add_argument("--html", type=Path, metavar="FILE", help="the marked report, to print")
    files.add_argument("--csv", type=Path, metavar="FILE", help="one row for each number")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "demo":
            return _demo(args)
        if args.command == "recheck":
            return _recheck(args)
        if args.command == "serve":
            from .web.server import everywhere, serve

            if args.in_container:
                serve(args.port, False, everywhere(), ())
            else:
                serve(args.port, not args.no_browser, "127.0.0.1", ())
            return OK
        if args.command == "mcp":
            from .mcp_server import server

            server.run("stdio")
            return OK
        return _check(args)
    except (NumberCheckError, OSError) as exc:
        message = f"{exc.strerror}: {exc.filename}" if isinstance(exc, OSError) else str(exc)
        print(f"NumberCheck could not finish. {shown(message)}", file=sys.stderr)
        return FAILED
    except KeyboardInterrupt:
        print("\nStopped. Your files were not changed.", file=sys.stderr)
        return FAILED


def _load(path: Path) -> tuple[str, bytes]:
    return path.name, path.read_bytes()


def _setup(args: argparse.Namespace) -> Setup:
    setup = read_setup(args.setup.read_bytes()) if args.setup else Setup()
    raw: dict[str, Any] = setup.model_dump()
    for name in ("fiscal_year_starts", "dates", "number_style"):
        if (value := getattr(args, name)) is not None:
            raw[name] = value
    if args.currency:
        raw["amounts"]["currency"] = args.currency
    if args.amounts_in:
        raw["amounts"]["scale"] = args.amounts_in
    try:
        return Setup.model_validate(raw)
    except ValueError as exc:
        raise NumberCheckError(
            "One of the facts is not written right: use a month such as April and a currency "
            "code such as INR."
        ) from exc


def _held_back(names: list[str], prepared_tables: list[str]) -> list[tuple[str, str]]:
    out = []
    for name in names:
        table = next((t for t in prepared_tables if name.startswith(t + ".")), "")
        out.append((table, name[len(table) + 1 :] if table else name))
    return out


def _demo(args: argparse.Namespace) -> int:
    folder = EXAMPLES / "meridian"
    prepared = run.prepare(
        _load(folder / "report.md"),
        [_load(folder / "sales.csv")],
        read_setup((folder / "setup.yaml").read_bytes()),
    )
    try:
        answers = run.read_answers((folder / "answers.json").read_bytes())
        return _report(run.finish(prepared, answers), prepared, args)
    finally:
        prepared.close()


def _recheck(args: argparse.Namespace) -> int:
    saved = export.read_result(args.result.read_bytes())
    changed = export.recheck(saved, _load(args.report), [_load(p) for p in args.data])
    if changed:
        print(f"Changed: this is not what {shown(args.result.name)} says.")
        for text in changed:
            print(_wrapped(text))
        return PROBLEMS
    print(
        f"The same: {saved.summary.sentence()}. The files are the ones that were checked, and "
        "every result came out as saved. Claude was not asked."
    )
    print(
        "This does not show who made the file. Names and notes in it can be edited, and so can "
        "results together with their calculations."
    )
    return OK


def _check(args: argparse.Namespace) -> int:
    try:
        limit = Decimal(args.max_cost)
    except InvalidOperation:
        limit = Decimal(0)
    if not limit.is_finite() or limit <= 0:
        raise NumberCheckError("--max-cost needs an amount in dollars, such as 1.00.")
    prepared = run.prepare(_load(args.report), [_load(p) for p in args.data], _setup(args))
    try:
        if args.hold_back:
            prepared = Prepared(
                prepared.check, _held_back(args.hold_back, list(prepared.check.tables))
            )
        if args.show_request:
            print(_request_text(prepared))
            return OK
        if not prepared.check.findings.figures:
            print("No numbers were found in this report, so nothing was checked.")
            _footer(prepared)
            return FAILED
        if args.replay:
            answers = run.read_answers(args.replay.read_bytes())
        else:
            if not credentials_found():
                print(HOW_TO_SIGN_IN, file=sys.stderr)
                return FAILED
            if not _agreed(prepared, args.yes, args.second_read, limit):
                print("Nothing was sent.", file=sys.stderr)
                return FAILED
            answers = _ask(prepared, limit, args.second_read)
        if args.save_answers:
            args.save_answers.write_text(answers.model_dump_json(indent=1), encoding="utf-8")
        return _report(run.finish(prepared, answers), prepared, args)
    finally:
        prepared.close()


def _request_text(prepared: Prepared) -> str:
    """Exactly what the first read sends, part by part."""
    request = prepared.request
    out = ["=== Instructions ===", request.instructions, "=== Data ===", request.data_message]
    for i, part in enumerate(request.parts, 1):
        out += [f"=== Report, part {i} of {len(request.parts)} ===", request.message(part)]
    # keep the lines, but nothing that could steer the terminal
    return "".join(c for c in "\n".join(out) if c.isprintable() or c == "\n")


def _agreed(prepared: Prepared, yes: bool, second: bool, limit: Decimal) -> bool:
    guess = estimate(prepared.request, second)
    print(
        f"{guess.figures} numbers found. To read their sentences, Claude ({model_name()}) gets the "
        "report's text with every figure hidden, the column names, and the values of short text "
        "columns. Rows stay on this computer.\n"
        f"Estimated cost: about ${guess.dollars}. It stops before ${limit}.",
        file=sys.stderr,
    )
    if yes:
        return True
    if not sys.stdin.isatty():
        print("Add --yes to send it without being asked.", file=sys.stderr)
        return False
    while True:
        print("Send it? [y]es, [n]o, [s]how exactly what is sent: ", end="", file=sys.stderr)
        answer = input().strip().lower()
        if answer in ("s", "show"):
            print(_request_text(prepared))
        elif answer in ("y", "yes"):
            return True
        elif answer in ("", "n", "no"):
            return False


def _ask(prepared: Prepared, limit: Decimal, second: bool) -> run.Answers:
    live = sys.stderr.isatty()

    def progress(step: str, done: int, total: int) -> None:
        if live:
            print(f"\r{step}: {done} of {total} ", end="", file=sys.stderr, flush=True)
            if done == total:
                print(file=sys.stderr)

    cancel = threading.Event()
    try:
        return run.ask(prepared, Reader(limit, progress=progress, cancel=cancel), second=second)
    except KeyboardInterrupt:
        cancel.set()
        raise Cancelled("Stopped. Your files were not changed.") from None


# Printing -----------------------------------------------------------------------------------------


def _report(result: CheckResult, prepared: Prepared, args: argparse.Namespace) -> int:
    check = prepared.check
    print(f"NumberCheck {result.version} · {shown(result.report.name)}\n")
    print(result.summary.sentence() + "\n")
    order: list[Verdict] = ["wrong", "check", "unchecked"]
    for verdict in order:
        for f in result.figures:
            if f.verdict == verdict:
                _problem(f, check.sentence(check.figures[f.id]), check.figures[f.id].row >= 0)
    rest = [f for f in result.figures if f.verdict not in order]
    width = max((len(shown(f.text)) for f in rest), default=0)
    for f in rest:
        detail = f"the data gives {f.recalculated}" if f.verdict == "correct" else ""
        print(
            f"{ICONS[f.verdict]} {LABELS[f.verdict]:<16} {f.id:<4} {shown(f.text):<{width}}  "
            f"{shown(detail or f.headline)}{_label(f)}"
        )
        for note in f.notes:
            print(_wrapped(f"Note: {note}"))
    print()
    _footer(prepared)
    a = result.answers
    model = f" ({', '.join(shown(m) for m in a.models)})" if a.models else ""
    print(f"Sentences read by {a.source}{model}, {a.blindness}. Second read: "
          f"{'yes' if a.second is not None else 'no'}.")  # fmt: skip
    if a.usage and a.usage.requests:
        print(
            f"Cost: ${a.usage.dollars:.2f} ({a.usage.input_tokens + a.usage.cache_read_tokens:,} "
            f"tokens in, {a.usage.output_tokens:,} out)."
        )
        for problem in a.usage.problems:
            print(f"Problem: {shown(problem)}")
    if args.json:
        args.json.write_bytes(export.as_json(result))
        print(f"Full record: {args.json}")
    if args.html:
        args.html.write_bytes(export.as_html(result, prepared))
        print(f"Report to read or print: {args.html}")
    if args.csv:
        args.csv.write_bytes(export.as_csv(result))
        print(f"Table: {args.csv}")
    return exit_code(result)


def exit_code(result: CheckResult) -> int:
    if any(f.no_answer for f in result.figures) or not result.figures:
        return FAILED
    fine = ("correct", "limit", "not_a_figure")
    return OK if all(f.verdict in fine for f in result.figures) else PROBLEMS


def _wrapped(text: str) -> str:
    return textwrap.fill(shown(text), width=100, initial_indent="    ", subsequent_indent="      ")


def _label(f: FigureResult) -> str:
    return "  [changed after the result was shown]" if f.changed_after_result else ""


def _problem(f: FigureResult, sentence: str, in_table: bool) -> None:
    print(f"{ICONS[f.verdict]} {LABELS[f.verdict]:<16} {f.id:<4} {shown(f.text)}{_label(f)}")
    if not in_table:
        print(_wrapped(f"“{sentence.strip()}”"))
    print(_wrapped(f.headline))
    if f.cause:
        print(_wrapped(f"Likely cause: {f.cause}."))
    if f.explanation:
        print(_wrapped(f.explanation))
    for reason in f.reasons:
        if reason not in f.headline:
            print(_wrapped(reason))
    for o in f.other_readings:
        print(_wrapped(f"Another reading ({o.why}): {o.explanation}"))
    for note in f.notes:
        print(_wrapped(f"Note: {note}"))
    print()


def _footer(prepared: Prepared) -> None:
    check = prepared.check
    others = check.findings.not_figures
    if others:
        listed = ", ".join(shown(x.text, 40) for x in others[:12])
        more = f" and {len(others) - 12} more" if len(others) > 12 else ""
        print(f"Not figures: {len(others)} ({listed}{more}).")
    print(f"Not read: {'; '.join(shown(x) for x in check.not_read) or 'nothing'}.")
    for notice in prepared.notices:
        print(f"Note: {shown(notice)}")
    for q in check.questions():
        print(f"Please tell NumberCheck: {q.text} For example: {q.option}")


if __name__ == "__main__":
    sys.exit(main())
