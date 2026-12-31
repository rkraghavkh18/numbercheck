# How NumberCheck is measured

24 made-up reports about three fictional companies, with their data. 8 are for development and 16 for
the final test. In 120 of the 683 numbers a mistake is planted; each one is recorded.

| Step | Command | Cost |
| --- | --- | --- |
| Make the reports again | `uv run python -m evals.generate dev` (or `final`) | nothing |
| Check the engine with perfect readings, on extra practice reports | `uv run python -m evals.perfect 12` | nothing |
| Ask Claude about the development reports | `uv run python -m evals.measure dev dev-1` | **real money** |
| Ask plain Claude about them | `uv run python -m evals.measure dev dev-1 --plain` | **real money** |
| The final test, once | `uv run python -m evals.measure final final`, then with `--plain` | **real money** |
| Count | `uv run python -m evals.score dev-1` (or `final`) | nothing |

Everything spent is written to `results/spent.json`. All runs together stop at $25.

## Rules
- **Nothing is tuned on the final set.** NumberCheck reads it once, in the run called `final`. Changes
  come from the development reports and from practice reports in the same wording.
- **The two sets share no sentence.** Both sets of templates are in `wording.py`.
- **The true answers don't come from NumberCheck.** `truth.py` adds up the rows in plain Python. A test
  checks that no file that makes the reports imports NumberCheck.
- **Code counts, not a model.** `score.py` compares each verdict with `truth.json`.
- **Every answer is kept** in `results/`, so anyone can count again without paying.
- **A failed request is not hidden.** What it cost is in `spent.json`, and its report is missing from the
  score until it is asked again.

## The planted mistakes
Wrong value, swapped digits, scale slip, wrong period, wrong place or product, wrong direction, percent
for percentage points, bad rounding, wrong table total, and left-out rows included (such as cancelled
orders). Each kind occurs 4 times in the development set and 8 times in the final set. Some numbers
can't be answered from the data ("customer satisfaction stood at 84%"), and some are limits
("orders above ₹5 lakh"), not claims.

## Plain Claude
The comparison uses the same model and effort. It gets the whole report, all the data and the setup file
in one request. It also gets some help: every number carries an id, so it can't overlook one. It has no
tools, so it adds up the rows itself.

## What this can't show
The reports are short and tidy, and the program and the sentence templates have the same author. Real
reports are messier. With 80 planted mistakes in the final set, even a perfect score only shows that the
true share of missed mistakes is probably below about 5%.
