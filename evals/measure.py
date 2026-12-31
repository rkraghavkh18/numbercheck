"""Asks the real Claude API about the made-up reports, and keeps every answer.

    uv run python -m evals.measure dev dev-1             NumberCheck on the 8 development reports
    uv run python -m evals.measure dev dev-1 --plain     plain Claude on them
    uv run python -m evals.measure final final           the final test, once

This costs money. Everything spent is written to results/spent.json, and no request is sent that
could take the total over the limit. Reports that already have an answer are not asked again.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

from numbercheck import run
from numbercheck.claude import EFFORT, Reader
from numbercheck.second_read import Opinion, SecondRequest
from numbercheck.setup_file import read_setup

from . import plain
from .generate import HERE

RESULTS = HERE / "results"
SPENT = RESULTS / "spent.json"
LIMIT = Decimal(25)  # dollars, for everything in this folder together
MOST = {"numbercheck": Decimal("1.50"), "plain": Decimal("2.00")}  # for one report


class Purse:
    """What may still be spent. A check only starts when the most it could cost is still there."""

    def __init__(self, path: Path = SPENT, limit: Decimal = LIMIT) -> None:
        self.path, self.limit = path, limit
        self.entries: list[dict[str, Any]] = json.loads(path.read_text()) if path.exists() else []
        self._held = Decimal(0)
        self._lock = threading.Lock()

    @property
    def spent(self) -> Decimal:
        return sum((Decimal(e["dollars"]) for e in self.entries), Decimal(0))

    def hold(self, amount: Decimal) -> bool:
        with self._lock:
            if self.spent + self._held + amount > self.limit:
                return False
            self._held += amount
            return True

    def pay(self, held: Decimal, entry: dict[str, Any]) -> None:
        with self._lock:
            self._held -= held
            self.entries.append(entry)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.entries, indent=1) + "\n")


class Timed(Reader):
    """The normal reader, which also notes what the first read alone took."""

    first: tuple[float, Decimal] = (0.0, Decimal(0))
    began = 0.0

    def compare(self, request: SecondRequest) -> list[Opinion]:
        self.first = (time.monotonic() - self.began, self.usage.dollars)
        return super().compare(request)


def facts_of(folder: Path) -> dict[str, Any]:
    facts: dict[str, Any] = json.loads((folder / "truth.json").read_text(encoding="utf-8"))
    return facts


def open_report(folder: Path) -> run.Prepared:
    facts = facts_of(folder)
    return run.prepare(
        (facts["report"], (folder / facts["report"]).read_bytes()),
        [(name, (folder / name).read_bytes()) for name in facts["data"]],
        read_setup((folder / "setup.yaml").read_bytes()),
    )


def ask(folder: Path, system: str, reader: Timed) -> dict[str, Any]:
    reader.began = began = time.monotonic()
    if system == "plain":
        answers = plain.ask(reader, folder, facts_of(folder))
        out: dict[str, Any] = {"answers": [a.model_dump() for a in answers]}
    else:
        prepared = open_report(folder)
        try:
            out = {"answers": run.ask(prepared, reader, second=True).model_dump(mode="json")}
        finally:
            prepared.close()
        out["first_read"] = {"seconds": reader.first[0], "dollars": str(reader.first[1])}
    usage = reader.usage
    return out | {
        "seconds": time.monotonic() - began, "dollars": str(usage.dollars),
        "usage": usage.model_dump(mode="json"),
    }  # fmt: skip


def measure(folder: Path, system: str, where: Path, purse: Purse, reader: Any = Timed) -> str:
    path = where / f"{folder.name}.{system}.json"
    if path.exists():
        return f"{folder.name}: answered before"
    if not purse.hold(MOST[system]):
        return f"{folder.name}: NOT ASKED, the limit of ${purse.limit} would not hold"
    asked = reader(MOST[system])
    problem = ""
    try:
        out = ask(folder, system, asked)
    except Exception as exc:
        problem, out = f"{type(exc).__name__}: {exc}", {}
    finally:
        purse.pay(MOST[system], {
            "run": where.name, "report": folder.name, "system": system,
            "dollars": str(asked.usage.dollars), "at": run.now(),
        })  # fmt: skip
    if problem:
        return f"{folder.name}: FAILED, {problem}"
    where.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    trouble = "; ".join(out["usage"]["problems"])
    return f"{folder.name}: {out['seconds']:.0f} s, ${Decimal(out['dollars']):.2f} {trouble}"


def about(where: Path, split: str, how: str = "the Claude API") -> None:
    """Which version was measured."""
    git = ["git", "-C", str(HERE)]
    commit = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)  # noqa: S603
    changes = subprocess.run([*git, "status", "--porcelain", "../src"], capture_output=True, text=True, check=True)  # noqa: S603  # fmt: skip
    where.mkdir(parents=True, exist_ok=True)
    path = where / "run.json"
    if path.exists():
        return
    path.write_text(json.dumps({
        "set": split, "read_by": how, "commit": commit.stdout.strip(), "source_changed": bool(changes.stdout),
        "model": Reader(Decimal(1)).model, "effort": EFFORT, "at": run.now(),
    }, indent=1) + "\n")  # fmt: skip


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("set", choices=["dev", "final", "larger", "largest"])
    parser.add_argument("run")
    parser.add_argument("--plain", action="store_true")
    parser.add_argument("--only", default="", help="numbers of reports, such as 1,4")
    parser.add_argument("--at-once", type=int, default=4)
    args = parser.parse_args()
    if (args.set == "final") != (args.run == "final"):
        raise SystemExit("The final set has one run, called final.")
    system = "plain" if args.plain else "numbercheck"
    where = RESULTS / args.run
    about(where, args.set)
    chosen = {int(x) for x in args.only.split(",") if x}
    folders = [
        f
        for f in sorted((HERE / "sets" / args.set).iterdir())
        if f.is_dir() and (not chosen or int(f.name[:2]) in chosen)
    ]
    purse = Purse()
    print(f"{system}: {len(folders)} reports. Spent so far ${purse.spent:.2f} of ${purse.limit}")
    with ThreadPoolExecutor(args.at_once) as pool:
        for line in pool.map(lambda f: measure(f, system, where, purse), folders):
            print(line, flush=True)
    print(f"Spent in all ${purse.spent:.2f}")


if __name__ == "__main__":
    main()
