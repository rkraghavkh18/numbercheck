# NumberCheck

Spell-check for the numbers in a report. Give it a report and the data behind it: it finds every number, works it out
again, and marks it **Correct**, **Wrong**, **Check the meaning** or **Can't be checked**, with the right figure and
how it was calculated.

**[Click through an example on the website](https://rkraghavkh18.github.io/numbercheck/)**

![A sales review with every number marked. The panel on the right shows that the data gives ₹63.0 lakh instead of ₹73.8 lakh, because a cancelled order was included.](docs/screenshots/review.png)

Claude reads the sentences and says which calculation each one means. **It doesn't see the figures or any row of your
data.** Code does the arithmetic and decides.

## Try it in two minutes

You need [uv](https://docs.astral.sh/uv/getting-started/installation/); it also gets the right Python. Then:

```sh
git clone https://github.com/rkraghavkh18/numbercheck.git
cd numbercheck
uv sync
uv run numbercheck demo      # checks the example report in the terminal
uv run numbercheck serve     # the same in your browser: press "Try the example"
```

The example uses recorded answers. It needs no key, sends nothing and costs nothing.

## Check your own report

1. Sign in to Claude, once:

   ```sh
   ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
   ```

2. Run `uv run numbercheck serve` and choose the files. Or stay in the terminal:

   ```sh
   uv run numbercheck check report.docx sales.xlsx --show-request   # exactly what would be sent, nothing more
   uv run numbercheck check report.docx sales.xlsx                  # asks before it sends anything
   ```

Reports can be Word, PDF with real text, Markdown or plain text; data can be CSV or Excel. A report with 30 numbers
costs about $0.18 and takes about a minute (estimates, see below). You set a limit that it can't pass.

It asks for facts it can't know, such as the month your fiscal year starts, or whether amounts are in rupees or lakhs.
Keep them, with the meanings you agreed on, in a `setup.yaml` ([example](examples/meridian/setup.yaml)) for next month.
Before you start, take rows such as "Total" out of the data: sums over them can't be Correct.

**With Claude Code instead of a key.** From this folder:

```sh
claude mcp add numbercheck -- uv run --directory "$PWD" numbercheck mcp
```

Then ask it to check the numbers in a report. It could open the report itself, so these results are marked "not guaranteed
blind". Instructions for it are in [skills/numbercheck](skills/numbercheck/SKILL.md).

**With Docker**, for the app in the browser:

```sh
docker build -t numbercheck .
docker run --rm -it -p 127.0.0.1:8717:8717 --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges numbercheck
```

Add `-e ANTHROPIC_API_KEY` to check your own reports. Keep the `127.0.0.1`, or others in your network can reach it. The
checks are gone when the container stops.

## How well it works

Measured on 16 made-up reports with 470 numbers, 80 of them wrong on purpose:

| | Wrong numbers found | Right numbers called wrong | Cost per report |
|---|---|---|---|
| NumberCheck | 80 of 80 | 0 of 344 | $0.18 |
| Claude alone, with all the data | 80 of 80 | 0 of 344 | $0.14 |
| Claude with Python and the files | 80 of 80 | 0 of 344 | about $0.07 |

This is the version that was tested. The rules are stricter now: with the same answers, today's version marks 79 of the 80
as Wrong and 1 as Check the meaning ([why](docs/RESULTS.md#the-program-today)).

**Claude with Python found just as much, for less.** NumberCheck is for when it also matters that figures and rows stay
private, that the rules are fixed, and that someone else can check the result. With about 6,000 rows, Claude without Python missed 2 of 20
mistakes and was unsure about 5; NumberCheck found all 20.

The answers came from Claude Code agents, not from the paid API, which **has not been tried yet**. The costs are
estimates at list prices. Real reports are messier than these. Everything about the measurement, and what went wrong
in it: [docs/RESULTS.md](docs/RESULTS.md).

## What it can't do

- Correct means "matches the data you gave". If the data is wrong, a figure can be Correct and not true.
- It doesn't check claims without a number, rankings ("the largest region"), causes or forecasts.
- It can't read pictures, charts or scans. It names what it didn't read.
- It isn't audit, accounting or legal advice, and nobody outside has reviewed it.

The full list: [docs/LIMITATIONS.md](docs/LIMITATIONS.md).

## Privacy

Sent to Anthropic, after you have seen it and agreed: the report's sentences with the figures hidden, table and column names,
and short lists of values such as region names. You can hold back any list. Names of people in the sentences are sent
too, and Anthropic keeps requests for 30 days.

Not sent: the figures, the rows, the files. They stay on your computer, readable only by you, and are deleted after 30 days.
There is no telemetry. Each of these claims names its test in [docs/SECURITY.md](docs/SECURITY.md).

## Alternatives

- **[DataSnipper](https://www.datasnipper.com/product/financial-statement-suite)** has a suite for financial statements. Its maker says that agents run the
  tick-and-tie checks and flag exceptions, with a link back to the source. It is an established product for audit teams.
- **[Workiva](https://aws.amazon.com/marketplace/pp/prodview-btaljbyewncp2)** goes at the problem from the other side: figures in documents, spreadsheets and slides
  are linked to one source and change with it, so they don't drift apart. That suits reports that a team writes there every
  quarter.
- **Claude with Python**, for example in Claude Code, if you may show it the files. See the table above.

NumberCheck is small, runs on your own computer, and is for a finished report that someone sends you with a spreadsheet.

## More

- [How it works](docs/ARCHITECTURE.md), and why Claude is kept blind
- [A three-minute demo](docs/DEMO.md)
- [Notes from the field](docs/FDE_NOTES.md): the customer's problem, unclear requirements, roll-out
- [How it is measured](evals/README.md)

The website is in [site](site); tests compare it with what the program says.

To work on it: `./check.sh` runs the linter, the types and all tests. The browser tests need Google Chrome.

[MIT licence](LICENSE). All companies and figures in this repository are made up.
