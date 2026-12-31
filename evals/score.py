"""Counts how the answers compare with the truth. No model is involved, and it costs nothing.

    uv run python -m evals.score dev-1

Prints the tables. NumberCheck's verdicts are calculated again from the saved answers, with and without
the second read, so a changed program can give another score than the one that was measured. That is
why results/<run>/score.json is only written the first time, or with --save.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Any, NamedTuple

from numbercheck import run

from .align import digits, pair
from .generate import HERE, MISTAKES
from .measure import RESULTS, facts_of, open_report

SYSTEMS = {
    "numbercheck": "NumberCheck",
    "one read": "NumberCheck without the second read",
    "plain": "Plain Claude",
    "code": "Claude with Python and the files",
}
VERDICTS = ("correct", "wrong", "check", "unchecked", "limit", "not_a_figure", "not found")


class Seen(NamedTuple):
    """What a system said about one number of a report."""

    report: str
    entry: dict[str, Any]
    verdict: str
    right_figure: bool  # it also gave the figure that the data gives
    note: str


def _number(text: str) -> Decimal | None:
    found = re.search(r"\d[\d,]*(?:\.\d+)?", text)
    return Decimal(found.group().replace(",", "")) if found else None


def _same(entry: dict[str, Any], value: Decimal | None) -> bool:
    """Whether a value in the printed unit is the true one, as exactly as it was printed."""
    if value is None or entry["true"] is None:
        return False
    text = digits(entry["digits"])
    step = Decimal(1).scaleb(-len(text.partition(".")[2]))
    return abs(abs(value) - abs(Decimal(entry["true"]))) <= step * Decimal("0.51")


def by_numbercheck(folder: Path, saved: dict[str, Any], second: bool) -> tuple[list[Seen], Counter[str]]:  # fmt: skip
    entries = facts_of(folder)["numbers"]
    answers = run.Answers.model_validate(saved["answers"])
    if not second:
        answers.second = None
    prepared = open_report(folder)
    try:
        result = run.finish(prepared, answers)
        figures = {f.id: f for f in prepared.check.findings.figures}
    finally:
        prepared.close()
    partner = pair(entries, [(f.id, f.text) for f in figures.values()])
    verdicts = {f.id: f for f in result.figures}
    out = []
    for e in entries:
        f = verdicts.get(partner.get(e["index"], ""))
        if f is None:
            out.append(Seen(folder.name, e, "not found", False, ""))
            continue
        single = Decimal(e["true_in_single_units"].split("/")[0]) if e["true"] else None
        if single is not None and "/" in e["true_in_single_units"]:
            single /= Decimal(e["true_in_single_units"].split("/")[1])
        right = f.value is not None and single is not None and bool(single) and (
            abs(abs(f.value) / abs(single) - 1) < Decimal("1e-9")
        )  # fmt: skip
        out.append(Seen(folder.name, e, f.verdict, right, " ".join([f.headline, *f.reasons, f.explanation])))  # fmt: skip
    extra = Counter[str](f.verdict for f in result.figures if f.id not in partner.values())
    return out, extra


def by_plain(folder: Path, saved: dict[str, Any]) -> list[Seen]:
    names = {"unsure": "check", "cannot_check": "unchecked"}
    given = {a["id"]: a for a in saved["answers"]}
    out = []
    for e in facts_of(folder)["numbers"]:
        a = given.get(f"n{e['index'] + 1}")
        if a is None:
            out.append(Seen(folder.name, e, "not found", False, "no answer"))
            continue
        verdict = names.get(a["verdict"], a["verdict"])
        right = _same(e, _number(a["right_value"]))
        out.append(
            Seen(folder.name, e, verdict, right, f"{a['calculation']} -> {a['right_value']}")
        )
    return out


def interval(hits: int, of: int) -> tuple[float, float]:
    """Wilson's 95% interval for a share, in percent."""
    if not of:
        return 0.0, 100.0
    z, p = 1.96, hits / of
    middle = (p + z * z / (2 * of)) / (1 + z * z / of)
    half = z * ((p * (1 - p) / of + z * z / (4 * of * of)) ** 0.5) / (1 + z * z / of)
    return max(0.0, 100 * (middle - half)), min(100.0, 100 * (middle + half))


def tally(seen: list[Seen]) -> dict[str, Any]:
    groups: dict[str, list[Seen]] = defaultdict(list)
    for s in seen:
        role = s.entry["role"]
        groups[role if role != "figure" else "planted" if s.entry["mistake"] else "right"].append(s)

    def count(name: str) -> dict[str, int]:
        found = Counter(s.verdict for s in groups[name])
        return {v: found[v] for v in VERDICTS if found[v]}

    caught = [s for s in groups["planted"] if s.verdict == "wrong"]
    return {
        "numbers": len(seen),
        "planted": count("planted"),
        "right": count("right"),
        "outside": count("outside"),
        "limit": count("limit"),
        "caught_with_the_right_figure": sum(s.right_figure for s in caught),
        "by_mistake": {
            m: dict(Counter(s.verdict for s in groups["planted"] if s.entry["mistake"] == m))
            for m in MISTAKES
        },
    }


def row(label: str, hits: int, of: int) -> str:
    if not of:
        return f"{label} | 0 of 0"
    low, high = interval(hits, of)
    return (
        f"{label} | {hits} of {of} ({100 * hits / of:.1f}%; 95% interval {low:.1f} to {high:.1f}%)"
    )


def main() -> None:
    name = sys.argv[1]
    where = RESULTS / name
    split = json.loads((where / "run.json").read_text())["set"]
    seen: dict[str, list[Seen]] = defaultdict(list)
    extras: dict[str, Counter[str]] = defaultdict(Counter)
    spent: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for folder in sorted((HERE / "sets" / split).iterdir()):
        path = where / f"{folder.name}.numbercheck.json"
        if path.exists():
            saved = json.loads(path.read_text(encoding="utf-8"))
            for system, second in (("numbercheck", True), ("one read", False)):
                found, extra = by_numbercheck(folder, saved, second)
                seen[system] += found
                extras[system] += extra
            spent["numbercheck"].append((saved["seconds"], float(saved["dollars"])))
            first = saved["first_read"]
            spent["one read"].append((first["seconds"], float(first["dollars"])))
        for system in ("plain", "code"):
            path = where / f"{folder.name}.{system}.json"
            if path.exists():
                saved = json.loads(path.read_text(encoding="utf-8"))
                seen[system] += by_plain(folder, saved)
                spent[system].append((saved["seconds"], float(saved["dollars"])))
    out: dict[str, Any] = {}
    for system, title in SYSTEMS.items():
        if not seen[system]:
            continue
        t = tally(seen[system])
        seconds, dollars = zip(*spent[system], strict=True)
        t |= {
            "reports": len(seconds), "extra_numbers": dict(extras[system]),
            "dollars": round(sum(dollars), 4), "seconds_median": round(median(seconds), 1),
            "seconds_longest": round(max(seconds), 1),
        }  # fmt: skip
        out[system] = t
        planted, right = sum(t["planted"].values()), sum(t["right"].values())
        outside = sum(t["outside"].values())
        print(f"\n## {title}: {t['reports']} reports, {t['numbers']} numbers")
        print(
            row("Missed: planted mistakes marked Correct", t["planted"].get("correct", 0), planted)
        )
        print(row("Planted mistakes marked Wrong", t["planted"].get("wrong", 0), planted))
        print(row("Planted mistakes marked Check", t["planted"].get("check", 0), planted))
        print(row("False alarms: right numbers marked Wrong", t["right"].get("wrong", 0), right))
        print(row("Right numbers marked Correct", t["right"].get("correct", 0), right))
        print(row("Right numbers marked Check", t["right"].get("check", 0), right))
        print(row("Not in the data, and said so", t["outside"].get("unchecked", 0), outside))
        print(
            f"${t['dollars'] / t['reports']:.2f} a report, {t['seconds_median']:.0f} s (median), "
            f"{t['seconds_longest']:.0f} s at most"
        )
        print({k: t[k] for k in ("planted", "right", "outside", "limit", "caught_with_the_right_figure", "extra_numbers", "by_mistake")})  # fmt: skip
    lines = []
    for system in seen:
        for s in seen[system]:
            wanted = {"limit": "limit", "outside": "unchecked"}.get(s.entry["role"]) or (
                "wrong" if s.entry["mistake"] else "correct"
            )
            if s.verdict != wanted:
                lines.append(
                    f"{system} | {s.report} | n{s.entry['index'] + 1} {s.entry['text']} | true "
                    f"{s.entry['true']} | {s.entry['mistake'] or s.entry['role']} | {s.verdict} | {s.note}"
                )
    print(f"\n{len(lines)} differences from the ideal")
    if (where / "score.json").exists() and "--save" not in sys.argv:
        print("\n".join(lines))
        print(f"{where.name}/score.json was left as it was measured. --save would replace it.")
        return
    (where / "score.json").write_text(json.dumps(out, indent=1) + "\n")
    (where / "differences.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"They are listed in {where.name}/differences.txt")


if __name__ == "__main__":
    main()
