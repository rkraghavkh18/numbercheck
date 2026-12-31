"""Does the second read notice a wrong reading? Its real job, which the planted mistakes don't test.

    uv run python -m evals.traps write dev-2 tasks.js      some readings are made wrong, on purpose
    uv run python -m evals.traps read dev-2 LOGS           how many of them it noticed

In the development reports, every fourth calculation is changed in one of four ways that a careless
reader could choose too. The second read doesn't know this. The other calculations stay as they were,
so its needless doubts are counted as well.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

from numbercheck.recipe import Recipe
from numbercheck.second_read import Opinions, SecondRequest

from . import agents, measure
from .generate import HERE

SPOILT = ("left-out rows counted", "another period", "another place or kind", "another measure")


def spoil(recipe: Recipe, how: str, columns: dict[str, list[str]]) -> Recipe | None:
    """The recipe with one wrong turn in its first part, or None when that isn't possible."""
    out = recipe.model_copy(deep=True)
    if not out.parts:
        return None
    part = out.parts[0]
    if how == "left-out rows counted":
        kept = [f for f in part.filters if f.op != "!="]
        if len(kept) == len(part.filters):
            return None
        for p in out.parts:
            p.filters = [f for f in p.filters if f.op != "!="]
    elif how == "another period":
        found = [
            f
            for f in part.filters
            if len(f.values) == 1 and str(f.values[0])[:2] in ("FY", "CY", "20")
        ]
        if not found:
            return None
        code = str(found[0].values[0])
        last = int(code[-1])
        found[0].values = [code[:-1] + str(last - 1 if last > 1 else last + 1)]
    elif how == "another place or kind":
        found = [
            f for f in part.filters if f.op == "=" and f.values[0] in columns.get(f.column, [])
        ]
        if not found:
            return None
        others = [v for v in columns[found[0].column] if v != found[0].values[0]]
        found[0].values = [others[0]]
    else:
        if part.function != "sum" or part.combine != "none":
            return None
        for p in out.parts:
            p.function = "avg"
    return out


def requests(run: str) -> dict[str, tuple[SecondRequest, dict[str, str]]]:
    """For each report the questions, and which of them are traps."""
    out = {}
    turn = 0
    for folder in sorted((HERE / "sets" / "dev").iterdir()):
        prepared = measure.open_report(folder)
        columns = {
            c.name: c.values
            for t in prepared.check.tables.values()
            for c in t.columns
            if c.name != "status"
        }
        recipes = agents.recipes(measure.RESULTS / run, folder.name)
        traps = {}
        for i in range(0, len(recipes), 4):
            for place in range(i, min(i + 4, len(recipes))):
                changed = spoil(recipes[place], SPOILT[turn % len(SPOILT)], columns)
                if changed:
                    recipes[place], traps[changed.id] = changed, SPOILT[turn % len(SPOILT)]
                    break
            turn += 1
        # with an agreed meaning, code puts the left-out rows back; such a trap is none
        true = {q.id: q.text for q in prepared.second_request(agents.recipes(measure.RESULTS / run, folder.name)).questions}  # fmt: skip
        asked = prepared.second_request(recipes)
        same = {q.id for q in asked.questions if true.get(q.id) == q.text}
        out[folder.name] = (asked, {i: how for i, how in traps.items() if i not in same})
        prepared.close()
    return out


def main() -> None:
    action, run, other = sys.argv[1:4]
    asked = requests(run)
    where = measure.RESULTS / f"{run}-traps"
    if action == "write":
        tasks = [
            agents.Task(report=name, ids=[q.id for q in r.questions], system=r.instructions, text=r.message(r.questions))
            for name, (r, _) in asked.items()
        ]  # fmt: skip
        Path(other).write_text(agents.script(f"{run}-traps", "second", tasks), encoding="utf-8")
        print(Counter(how for _, traps in asked.values() for how in traps.values()))
        return
    noticed: Counter[str] = Counter()
    set_up: Counter[str] = Counter()
    doubted = others = 0
    lines = []
    labels = {}
    for line in (Path(other) / "journal.jsonl").read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if entry["type"] == "started":
            labels[entry["label"]] = entry["agentId"]
    for name, (request, traps) in asked.items():
        log = agents.read_log(Path(other) / f"agent-{labels[f'second:{name}']}.jsonl")
        assert not log.other_tools
        given = {o.id: o for o in Opinions.model_validate(log.answer).opinions}
        for q in request.questions:
            opinion = given[q.id].answer if q.id in given else "missing"
            how = traps.get(q.id)
            if how:
                set_up[how] += 1
                noticed[how] += opinion != "same"
            else:
                others += 1
                doubted += opinion != "same"
            if (opinion == "same") == bool(how):
                lines.append(
                    f"{name} {q.id} {how or 'left as it was'}: {opinion} | {q.text} | {given[q.id].reason}"
                )
    result = {
        "wrong readings": dict(set_up), "noticed": dict(noticed),
        "right readings": others, "doubted for no reason": doubted,
    }  # fmt: skip
    where.mkdir(parents=True, exist_ok=True)
    (where / "score.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    (where / "differences.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
