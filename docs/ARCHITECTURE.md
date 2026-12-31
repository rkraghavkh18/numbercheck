# How NumberCheck works

Claude says **which calculation a sentence means**. Code does everything else: it finds the numbers, hides them,
calculates, compares and decides.

```mermaid
flowchart TD
    R[Report<br/>md, txt, docx, pdf] --> P1
    D[Data<br/>csv, xlsx] --> P1
    S[setup.yaml<br/>facts and agreed meanings] --> H
    P1[Reader in a separate process<br/>document.py, data_reader.py] --> F[Find every number, same process<br/>finder.py, seen.py, hedges.py, years.py]
    F --> H[Hide the figures<br/>blind.py]
    H -->|sentences with n1, n2 …<br/>column names, short lists of values| C((Claude))
    C -->|one recipe for each number| V[Check the recipe<br/>recipe.py, origin.py, when.py, definitions.py]
    V --> Q[Calculate in a locked DuckDB<br/>calc.py]
    P1 -->|rows| Q
    Q --> J[Compare and decide<br/>judge.py, engine.py]
    F -->|the printed figures| J
    J --> O[Review page, terminal,<br/>exports, recheck]
    O -->|a person confirms, changes or overrules| V
```

The printed figures go around Claude, from the finder straight to the comparison. The rows never leave the box
on the left.

## Why Claude doesn't see the figures

Suppose a report says "East contributed ₹73.8 lakh". Paid sales in the East are ₹63.0 lakh. With the cancelled
order they are ₹73.8 lakh. A reader who knows the printed figure can find a calculation that fits it, and
will feel sure about it. That is how a mistake gets explained away.

So Claude gets "East contributed ₹[[n8]] lakh" and has to say what the sentence means. If its calculation then gives
the printed figure, that is evidence. Code tries the other explanations afterwards, only for numbers that
are already Wrong, and shows them as a likely cause: "it matches if cancelled rows are included".

Hiding has gaps on purpose: units, dates and quarters stay, because without them the sentence can't be
understood. Words such as "doubled" become `[[n7: change]]`.

The measurement does not show that hiding makes the result more accurate. In [RESULTS.md](RESULTS.md) Claude did as
well when it saw everything. Hiding is a safeguard that doesn't depend on how well Claude behaves, and it keeps the
figures private.

## Why recipes and not SQL

A recipe is a small form. This one says "sales in the East in the second quarter, without cancelled orders":

```json
{"formula": "value", "parts": [{
  "term": "net sales", "table": "sales", "function": "sum", "column": "net_amount",
  "filters": [
    {"column": "status", "op": "!=", "values": ["Cancelled"], "role": "definition"},
    {"column": "region", "op": "=", "values": ["East"], "role": "slice"},
    {"column": "invoice_date", "op": "=", "values": ["FY2027-Q2"], "role": "slice"}]}]}
```

- **It can be checked.** Column names are looked up in the real table, and values are passed as parameters. SQL
  from a model would have to be trusted or parsed.
- **It has no place for a made-up number.** The only values are filter values. Each must come from the report,
  the listed values or an agreed meaning; otherwise the result is a doubt. A period must be one that the report names, and
  a hidden number counts as a limit only if a word beside it says so. All of them are shown.
- **It can be put into words** by code: "Sum of net_amount where status is not Cancelled, region is East, 1 Jul to
  30 Sep 2026". These words are what the reviewer reads, and they can't differ from what is calculated.
- **It can be compared.** If "net sales" is calculated in two ways in one report, code notices it.

The price is that some sentences can't be expressed, such as rankings, running totals and joins. They are
marked "Can't be checked" instead of being forced into the form.

## The steps

1. **Read.** A separate process without the API key opens the files, with limits on size, time and memory. What it
   can't read is named. In Excel files it also reads the cell formats, because percent signs and currencies often stand only
   there. Rows that look like totals are noticed (`total_rows.py`).
2. **Find.** Every number gets an id. Dates, years and list numbers are recognised and left out. If a number could be a
   year or an amount, it is a figure with a doubt. This runs in the same separate process, under the same time limit.
3. **Hide.** The request is built from the hidden text, and the user sees it before it is sent.
4. **Ask.** At most 50 numbers per request, up to a cost limit that covers the worst case. If the answer doesn't fit
   the form, or an id is missing, Claude is asked about those once more. What is still missing can't be Correct.
5. **Calculate.** DuckDB runs in memory and is locked after loading: no files, no network, no changed settings. Amounts
   are exact decimals.
6. **Decide.** The result is rounded the way the figure was printed. A doubt can turn Correct into Check the meaning.
   Nothing turns a doubt into Correct except a person.
7. **Cross-check.** The same calculation with two different figures, or a total that is not the sum of its printed
   rows, is reported even when the data can't say which is right.
8. **Review.** Every decision is stored with the result. A calculation that was changed after its result was
   seen keeps that label, on screen and in exports. A review or an overruling counts only for the result it was given
   for; after a change it is shown as given for an earlier result.

## Ways in

| Way | Who reads the sentences |
|---|---|
| `numbercheck check`, `numbercheck serve` | The Claude API, through the official SDK |
| `numbercheck mcp` | The Claude Code session that calls it. It could open the report itself, so results are marked "not guaranteed blind" |
| `numbercheck demo`, `--replay` | Nobody: recorded answers |
| `numbercheck recheck` | Nobody: it repeats the calculations of a saved result |

All of them use the same code from step 5 on.

## The pieces

About 16,000 lines of Python in [`src/numbercheck`](../src/numbercheck). The packages it needs are listed in
[`pyproject.toml`](../pyproject.toml), and every version is fixed in `uv.lock`. The web pages use server-side templates and htmx, with no build
step and nothing loaded from other sites.

How each part is protected, and which test proves it: [SECURITY.md](SECURITY.md).
