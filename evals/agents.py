"""The same measurement without an API key: each request goes to a fresh Claude Code agent.

    uv run python -m evals.agents write dev dev-1 first tasks.js    the tasks, as a workflow script
    uv run python -m evals.agents read dev dev-1 first LOGS         the answers, from the agents' logs

The steps are `first`, then `second` (which needs the answers of `first`), `plain`, and `code`, which is
plain Claude with a computer: it finds the files in a folder of their own and may use Python. An agent gets
exactly the text that the API would get. It is asked to use no tools, and its log is checked: the
answer of an agent that used one is thrown away. Still, it runs on a computer that holds the reports,
so these runs are labelled "blindness requested, not guaranteed".

Time and cost are not those of the API. The cost is what the same text and the same answers, with
their thinking, would cost there at list prices.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from numbercheck import run
from numbercheck.claude import EFFORT, FORMAT_TOKENS
from numbercheck.prices import cost, price_of, tokens
from numbercheck.recipe import Answer
from numbercheck.second_read import Opinions

from . import measure, plain
from .generate import HERE

FORMS: dict[str, tuple[type[BaseModel], str]] = {
    "first": (Answer, "recipes"), "second": (Opinions, "opinions"), "plain": (plain.Verdicts, "answers"),
    "code": (plain.Verdicts, "answers"),
}  # fmt: skip
ALONE = """\
Answer from the text below alone. Use no tool except the one that returns your answer: open no file, \
run no command, search nothing. Everything you need is here."""
WITH_FILES = """\
The data files are in the folder {folder}. Work with Python there, and with nothing else on this \
computer: open no other folder and don't use the network."""
ASK_AT_MOST = 2  # as NumberCheck does: once, and once more for what is missing


def flat(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema without references, which not every checker follows."""
    names = schema.pop("$defs", {})

    def fill(x: Any) -> Any:
        if isinstance(x, list):
            return [fill(i) for i in x]
        if not isinstance(x, dict):
            return x
        if "$ref" in x:
            more = {k: v for k, v in x.items() if k != "$ref"}
            return fill(names[x["$ref"].rpartition("/")[2]] | more)
        return {k: fill(v) for k, v in x.items() if k != "title" or not isinstance(v, str)}

    out: dict[str, Any] = fill(schema)
    return out


class Task(BaseModel):
    """What one agent is asked, and for which numbers."""

    report: str
    ids: list[str]
    system: str
    text: str
    folder: str = ""

    @property
    def prompt(self) -> str:
        if self.folder:
            return f"{WITH_FILES.format(folder=self.folder)}\n\n<instructions>\n{self.system}\n</instructions>\n\n{self.text}"
        return f"{ALONE}\n\n<instructions>\n{self.system}\n</instructions>\n\n{self.text}"


class Step(BaseModel):
    """The answers to one step for one report, after one or two asks."""

    asked: int = 0
    items: dict[str, dict[str, Any]] = {}
    models: list[str] = []
    seconds: float = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def dollars(self) -> Decimal:
        return cost(price_of("claude-opus-5-6"), input=self.input_tokens, output=self.output_tokens)


def step_path(where: Path, report: str, step: str) -> Path:
    return where / "steps" / f"{report}.{step}.json"


def load(where: Path, report: str, step: str) -> Step:
    path = step_path(where, report, step)
    return Step.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else Step()


def task(folder: Path, step: str, where: Path) -> Task | None:
    """The next request for a report, or None when everything was answered or asked twice."""
    done = load(where, folder.name, step)
    if done.asked >= ASK_AT_MOST:
        return None
    files = ""
    if step in ("plain", "code"):
        facts = measure.facts_of(folder)
        ids = [f"n{e['index'] + 1}" for e in facts["numbers"]]
        system, text = plain.SYSTEM, plain.message(folder, facts, rows=step == "plain")
        files = str(files_for(folder, facts)) if step == "code" else ""
        if done.asked:
            text += f"\n\nOnly these are still missing: {', '.join(i for i in ids if i not in done.items)}"
    else:
        prepared = measure.open_report(folder)
        try:
            if step == "first":
                request = prepared.request
                [part] = request.parts  # these reports are short enough for one request
                ids = part.ids
                system = request.instructions
                missing = [i for i in ids if i not in done.items]
                text = f"{request.data_message}\n\n{request.message(part, missing)}"
            else:
                second = prepared.second_request(recipes(where, folder.name))
                ids = [q.id for q in second.questions]
                system = second.instructions
                text = second.message([q for q in second.questions if q.id not in done.items])
        finally:
            prepared.close()
    missing = [i for i in ids if i not in done.items]
    if not missing:
        return None
    return Task(report=folder.name, ids=missing, system=system, text=text, folder=files)


def files_for(folder: Path, facts: dict[str, Any]) -> Path:
    """Copies of the data alone, far from the true answers."""
    out = Path(tempfile.gettempdir()) / "check-numbers" / folder.parent.name / folder.name
    out.mkdir(parents=True, exist_ok=True)
    for name in facts["data"]:
        shutil.copy((folder / name).with_suffix(".csv"), out)
    return out


def recipes(where: Path, report: str) -> list[Any]:
    first = load(where, report, "first")
    if not first.asked:
        raise SystemExit(f"{report} has no first read yet.")
    return Answer.model_validate({"recipes": list(first.items.values())}).recipes


def script(name: str, step: str, tasks: list[Task]) -> str:
    asks = [{"label": f"{step}:{t.report}", "prompt": t.prompt} for t in tasks]
    return f"""export const meta = {{
  name: {json.dumps(f"numbercheck-{name}-{step}")},
  description: {json.dumps(f"NumberCheck {name}, step {step}: one fresh agent for each report, no tools")},
  phases: [{{ title: 'Read' }}],
}}
const schema = {json.dumps(flat(FORMS[step][0].model_json_schema()))}
const asks = {json.dumps(asks)}
const answers = await parallel(asks.map(a => () =>
  agent(a.prompt, {{ label: a.label, phase: 'Read', schema, effort: {json.dumps(EFFORT)} }})))
return answers.map((x, i) => asks[i].label + (x ? ' answered' : ' NO ANSWER'))
"""


# Reading the logs -------------------------------------------------------------------------------


class Log(BaseModel):
    """What an agent did."""

    answer: dict[str, Any] | None = None
    other_tools: list[str] = []
    commands: str = ""  # everything those tools were given
    models: list[str] = []
    seconds: float = 0
    output_tokens: int = 0


def read_log(path: Path) -> Log:
    out = Log()
    spent: dict[str, int] = {}
    times = []
    for line in path.read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if entry.get("type") != "assistant":
            if entry.get("type") == "api-request" and "timestamp" in entry:
                times.append(entry["timestamp"])
            continue
        times.append(entry["timestamp"])
        said = entry["message"]
        spent[said["id"]] = said["usage"]["output_tokens"]
        if said["model"] not in out.models:
            out.models.append(said["model"])
        for block in said["content"]:
            if block["type"] == "tool_use":
                if block["name"] == "StructuredOutput":
                    out.answer = block["input"]
                else:
                    out.other_tools.append(block["name"])
                    out.commands += json.dumps(block["input"]) + "\n"
    if times:
        first, last = (dt.datetime.fromisoformat(t) for t in (min(times), max(times)))
        out.seconds = (last - first).total_seconds()
    out.output_tokens = sum(spent.values())
    return out


def take(where: Path, step: str, asked: Task, log: Log) -> str:
    """Adds an agent's answers to the step of its report."""
    done = load(where, asked.report, step)
    done.asked += 1
    done.models = sorted({*done.models, *log.models})
    done.seconds += log.seconds
    done.input_tokens += tokens(asked.system) + tokens(asked.text) + FORMAT_TOKENS
    done.output_tokens += log.output_tokens
    problem = ""
    looked = re.search(r"evals|truth|numbercheck|https?:|~/|/Users", log.commands)
    if step == "code" and looked:
        problem = f"THROWN AWAY, it looked elsewhere ({looked.group()})"
    elif step != "code" and log.other_tools:
        problem = f"THROWN AWAY, it used {', '.join(sorted(set(log.other_tools)))}"
    elif log.answer is None:
        problem = "NO ANSWER"
    else:
        form, field = FORMS[step]
        try:
            items = form.model_validate(log.answer).model_dump(mode="json")[field]
        except ValueError as exc:
            problem, items = f"NOT IN THE AGREED FORM ({exc})", []
        given = [i["id"] for i in items]
        for item in items:
            if item["id"] in asked.ids and given.count(item["id"]) == 1:
                done.items[item["id"]] = item
    path = step_path(where, asked.report, step)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(done.model_dump_json(indent=1) + "\n", encoding="utf-8")
    missing = [i for i in asked.ids if i not in done.items]
    return (
        f"{asked.report}: {len(asked.ids) - len(missing)} of {len(asked.ids)} answered, "
        f"{log.seconds:.0f} s, {log.output_tokens} tokens written {problem}"
    )


def combine(folder: Path, where: Path) -> None:
    """The files that score.py reads, in the same form as after a paid run."""
    first, second = (load(where, folder.name, s) for s in ("first", "second"))
    if first.asked and second.asked:
        prepared = measure.open_report(folder)
        try:
            read = recipes(where, folder.name)
            opinions = Opinions.model_validate({"opinions": list(second.items.values())}).opinions
            answers = run.Answers(
                created=run.now(), source="a separate Claude Code agent without tools",
                blindness="blindness requested, not guaranteed",
                models=sorted({*first.models, *second.models}),
                fingerprint=prepared.request.fingerprint(), recipes=read,
                second=run.saved(prepared.second_request(read), opinions),
            )  # fmt: skip
        finally:
            prepared.close()
        _write(where / f"{folder.name}.numbercheck.json", {
            "answers": answers.model_dump(mode="json"),
            "first_read": {"seconds": first.seconds, "dollars": str(first.dollars)},
            "seconds": first.seconds + second.seconds, "dollars": str(first.dollars + second.dollars),
        })  # fmt: skip
    for step in ("plain", "code"):
        alone = load(where, folder.name, step)
        if alone.asked:
            _write(where / f"{folder.name}.{step}.json", {
                "answers": list(alone.items.values()), "seconds": alone.seconds,
                "dollars": str(alone.dollars), "models": alone.models,
            })  # fmt: skip


def _write(path: Path, content: dict[str, Any]) -> None:
    path.write_text(json.dumps(content, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def main() -> None:
    action, split, name, step, other = sys.argv[1:6]
    chosen = {int(x) for x in sys.argv[6].split(",")} if len(sys.argv) > 6 else set()
    if (split == "final") != (name == "final"):
        raise SystemExit("The final set has one run, called final.")
    where = measure.RESULTS / name
    folders = [
        f
        for f in sorted((HERE / "sets" / split).iterdir())
        if not chosen or int(f.name[:2]) in chosen
    ]
    if action == "write":
        measure.about(where, split, "Claude Code agents without tools")
        tasks = [t for f in folders if (t := task(f, step, where))]
        Path(other).write_text(script(name, step, tasks), encoding="utf-8")
        print(f"{len(tasks)} tasks for {sum(len(t.ids) for t in tasks)} numbers")
        return
    labels = {}
    for line in (Path(other) / "journal.jsonl").read_text(encoding="utf-8").splitlines():
        entry = json.loads(line)
        if entry["type"] == "started":  # the last start counts, should one have been repeated
            labels[entry["label"]] = entry["agentId"]
    for folder in folders:
        asked, agent = task(folder, step, where), labels.get(f"{step}:{folder.name}")
        if asked and agent:
            print(take(where, step, asked, read_log(Path(other) / f"agent-{agent}.jsonl")))
            combine(folder, where)


if __name__ == "__main__":
    main()
