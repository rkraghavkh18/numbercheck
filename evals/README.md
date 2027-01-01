# How NumberCheck is measured

24 made-up reports about three fictional companies, with their data. 8 are for development and 16 for
the final test. In 120 of the 683 numbers a mistake is planted; each one is recorded. Two extra sets, `larger`
and `largest`, have 4 reports each with about 1,500 and 6,000 rows.

The results are in [docs/RESULTS.md](../docs/RESULTS.md).

## Count the results again
This costs nothing and needs no key:

```sh
uv run python -m evals.score final        # or dev-1, dev-2, larger, largest
```

It works out NumberCheck's verdicts again from the saved answers, **with the program as it is now**. The published
result of `final` was measured at the tag `final-test`, before two mistakes that it showed were fixed. So the count for
`final` can differ from `results/final/score.json`, which is not overwritten.

## The other steps

| Step | Command | Cost |
| --- | --- | --- |
| Make the reports again | `uv run python -m evals.generate dev` (or `final`, `larger`, `largest`) | nothing |
| Check the engine with perfect readings, on extra practice reports | `uv run python -m evals.perfect 12` | nothing |
| Ask the Claude API about the development reports | `uv run python -m evals.measure dev dev-3` | **real money** |
| Ask Claude alone about them | `uv run python -m evals.measure dev dev-3 --plain` | **real money** |
| The same through Claude Code agents, without an API key | see `evals/agents.py` | usage of the Claude Code account |
| Spoil some readings and see if the second read notices | see `evals/traps.py` | usage of the Claude Code account |

`evals.measure` writes everything it spends to `results/spent.json`. All its runs together stop at $25. It has only been
tested against a stand-in: all published results come from Claude Code agents.

## Rules
- **Nothing is tuned on the final set.** NumberCheck read it once, in the run called `final`. Changes
  came from the development reports and from practice reports in the same wording.
- **The two sets share no sentence.** Both sets of templates are in `wording.py`. A test compares them, and another
  one notices if a file of the final set changes.
- **The true answers don't come from NumberCheck.** `truth.py` adds up the rows in plain Python. A test
  checks that no file that makes the reports imports NumberCheck.
- **Code counts, not a model.** `score.py` compares each verdict with `truth.json`.
- **The commit ids in `results/*/run.json`** are from before private notes were taken out of this repository's history, so they
  don't exist here. The code of the final test is the tag `final-test`.
- **Every answer is kept** in `results/`, so anyone can count again without paying.
- **An agent that broke the rules doesn't count.** The logs are read: if it used a tool that it was told not to
  use, its answer is thrown away and a fresh agent is asked.

## The planted mistakes
Wrong value, swapped digits, scale slip, wrong period, wrong place or product, wrong direction, percent
for percentage points, bad rounding, wrong table total, and left-out rows included (such as cancelled
orders). Each kind occurs 4 times in the development set and 8 times in the final set. Some numbers
can't be answered from the data ("customer satisfaction stood at 84%"), and some are limits
("orders above ₹5 lakh"), not claims.

## What NumberCheck is compared with
- **Claude alone** (`plain`): the same model and effort, with the whole report, all the data and the setup file in one
  request. It has no tools, so it adds up the rows itself.
- **Claude with Python** (`code`): it finds the same files in an empty folder of their own and may write and run Python.

Both get some help: every number carries an id, so they can't overlook one.

## What this can't show
The reports are short and tidy, and the program and the sentence templates have the same author. Real
reports are messier. With 80 planted mistakes in the final set, even a perfect score only shows that the
true share of missed mistakes is probably below about 5%.
