"""What NumberCheck gives when every sentence is read perfectly. Costs nothing.

    uv run python -m evals.perfect 25     25 extra practice sets in the development wording

The recipes come from the generator, not from Claude. Every verdict that differs from the truth is
a bug in the engine, in truth.py or in the generator. This is never run on the final set.
"""

from __future__ import annotations

import json
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from numbercheck import run
from numbercheck.recipe import Recipe
from numbercheck.setup_file import read_setup

from .align import pair
from .generate import Report, build
from .truth import Amount, Calc, Rows

FORMULA = {
    "value": "value", "gap": "difference", "change": "change", "share": "ratio",
    "moved": "ratio_change",
}  # fmt: skip
FUNCTION = {
    "sum": "sum", "average": "avg", "largest": "max", "rows": "count_rows",
    "different": "count_distinct",
}  # fmt: skip


def _filters(rows: Rows, limit: str) -> list[dict[str, Any]]:
    months = [f"{y}-{m:02d}" for y, m in rows.months]
    out: list[dict[str, Any]] = [
        {"column": rows.date, "op": "in", "values": months, "role": "slice"}
    ]
    out += [{"column": c, "op": "=", "values": [v], "role": "slice"} for c, v in rows.where]
    out += [{"column": c, "op": "!=", "values": [v], "role": "definition"} for c, v in rows.leave_out]  # fmt: skip
    if rows.above:
        out.append({"column": rows.above[0], "op": ">", "values": [{"ref": limit}], "role": "slice"})  # fmt: skip
    return out


def _part(name: str, a: Amount, limit: str) -> dict[str, Any]:
    return {
        "name": name, "term": a.column or "count", "table": a.rows.table,
        "function": FUNCTION[a.how], "column": a.column or None,
        "combine": "minus" if a.minus else "none", "other_column": a.minus or None,
        "filters": _filters(a.rows, limit),
    }  # fmt: skip


def recipe(id: str, entry: dict[str, Any], calc: Calc | None, limit: str) -> Recipe:
    status = {"figure": "calculate", "limit": "condition", "outside": "not_in_data"}[entry["role"]]
    up = (entry["true"] or "0").startswith("-") == (entry["mistake"] == "wrong direction")
    word = entry["direction_word"]
    return Recipe.model_validate({
        "id": id, "status": status, "reason": "", "formula": FORMULA[calc.formula] if calc else None,
        "parts": [_part("abcd"[i], a, limit) for i, a in enumerate(calc.parts)] if calc else [],
        "direction": ("up" if up else "down") if word else "none", "direction_word": word,
        "other_readings": [],
    })  # fmt: skip


def read_perfectly(report: Report, prepared: run.Prepared) -> tuple[list[Recipe], dict[int, str]]:
    figures = prepared.check.findings.figures
    partner = pair(report.shown, [(f.id, f.text) for f in figures])
    out = []
    for i, id in partner.items():
        near = [j for j, e in enumerate(report.shown) if e["role"] == "limit" and j in partner]
        limit = partner[min(near, key=lambda j: abs(j - i))] if near else ""
        out.append(recipe(id, report.shown[i], report.meant[i], limit))
    return out, partner


def problems(first_seed: int) -> tuple[Counter[str], list[str]]:
    with tempfile.TemporaryDirectory() as into:
        return _problems(first_seed, Path(into))


def _problems(first_seed: int, into: Path) -> tuple[Counter[str], list[str]]:
    counts: Counter[str] = Counter()
    lines = []
    for report in build("dev", into, first_seed):
        folder = into / report.name
        facts = json.loads((folder / "truth.json").read_text())
        prepared = run.prepare(
            (facts["report"], (folder / facts["report"]).read_bytes()),
            [(n, (folder / n).read_bytes()) for n in facts["data"]],
            read_setup((folder / "setup.yaml").read_bytes()),
        )
        recipes, partner = read_perfectly(report, prepared)
        answers = run.Answers(
            source="Claude API", blindness="blind", recipes=recipes,
            fingerprint=prepared.request.fingerprint(),
        )  # fmt: skip
        verdicts = {f.id: f for f in run.finish(prepared, answers).figures}
        prepared.close()
        for i, e in enumerate(report.shown):
            if i not in partner:
                counts["never found"] += 1
                lines.append(f"{report.name} never found: {e['text']}")
                continue
            f = verdicts[partner[i]]
            wanted = {"limit": "limit", "outside": "unchecked"}.get(e["role"]) or (
                "wrong" if e["mistake"] else "correct"
            )
            counts[f"{wanted} as {f.verdict}"] += 1
            if f.verdict != wanted:
                lines.append(
                    f"{report.name} {e['text']!r} true {e['true']} {e['mistake']!r}: {f.verdict}; "
                    f"{f.headline} {f.reasons} | {f.sentence[:110]}"
                )
        for f in verdicts.values():
            if f.id not in partner.values():
                counts[f"extra as {f.verdict}"] += 1
                lines.append(f"{report.name} extra: {f.text!r} {f.verdict} | {f.sentence[:110]}")
    return counts, lines


def main() -> None:
    sets = int(sys.argv[1]) if len(sys.argv) > 1 else 5
    total: Counter[str] = Counter()
    with ProcessPoolExecutor(6) as pool:
        for counts, lines in pool.map(problems, [1_000_000 * (i + 1) for i in range(sets)]):
            total += counts
            print("\n".join(lines[: int(sys.argv[2]) if len(sys.argv) > 2 else 40]))
    print(dict(total))


if __name__ == "__main__":
    main()
