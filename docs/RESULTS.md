# Results

Measured on 31 December 2026 with made-up reports. In short:

- On the 16 test reports, NumberCheck marked all 80 planted mistakes as Wrong. None became Correct, and no
  right number was called Wrong.
- **So did Claude alone.** On these short reports, Claude with the report and the data did as well, for less
  money. Claude with Python was the cheapest and fastest of all.
- With more data, Claude without tools began to miss mistakes. NumberCheck and Claude with Python did not.

So accuracy is not the reason to choose NumberCheck over Claude with Python. The reasons are listed
[further down](#what-this-means).

**The program has changed since.** With the same saved answers, the version in this folder marks 79 of the 80 mistakes as
Wrong and 1 as Check. [Why, and why that is no second test](#the-program-today).

## The final test

16 reports with 470 numbers. Each has 112 to 222 rows of data. NumberCheck was frozen first ([tag
`final-test`](https://github.com/rkraghavkh18/numbercheck/tree/final-test)), and then read them once.

| | Claude's part | Mistakes marked Wrong | Missed (marked Correct) | Right numbers marked Wrong | Right numbers marked Correct | Cost per report | Time per report |
|---|---|---|---|---|---|---|---|
| **NumberCheck, one read** (the default now) | reads sentences, sees no figures | 80 of 80 | 0 | 0 of 344 | 342 of 344 | $0.18 | 49 s |
| NumberCheck, two reads (the default then) | the same, twice | 80 of 80 | 0 | 0 of 344 | 341 of 344 | $0.21 | 56 s |
| Claude alone | gets the report and all rows, no tools | 80 of 80 | 0 | 0 of 344 | 344 of 344 | $0.14 | 37 s |
| Claude with Python | finds the same files in a folder | 80 of 80 | 0 | 0 of 344 | 344 of 344 | $0.07 or a little more | 23 s |

- Every system also said "not in the data" for all 30 numbers that can't be checked, and recognised all 16
  limits, such as "orders above ₹5 lakh". No number was overlooked.
- NumberCheck, Claude alone and Claude with Python gave the right figure for 80, 80 and 78 of the 80 mistakes.
- **What zero means.** With 80 mistakes and none missed, the true share of missed mistakes is probably below
  4.6%. With 344 right numbers and no false alarm, the true share is probably below 1.1% (95% Wilson intervals).

### Where NumberCheck was not perfect
With one read, two right numbers were not marked Correct. Both were mistakes in NumberCheck, not in
Claude's reading:

1. In "£52,041, 1,078.7% better than …", the percent sign was given to the first number too. Result: Can't be
   checked.
2. "Gave up 47.9%" was understood as a rise, because of the word "up". Result: Check the meaning.

Both are fixed now, each with a test. The table still shows the measured result: a program that was improved
after seeing the test can't be scored on it again.

With two reads, there was one more: the second read found "added a further ₹40.08 lakh" unclear.

### The program today

After the test, a review tried to trick the program into calling wrong numbers Correct ([what it
found](FDE_NOTES.md#what-went-wrong-during-the-build)). The rules became stricter. This is the same count with the saved
answers and today's program:

| | Mistakes marked Wrong | Marked Check | Missed | Right numbers marked Wrong | Right numbers marked Correct |
|---|---|---|---|---|---|
| One read, as measured | 80 of 80 | 0 | 0 | 0 of 344 | 342 of 344 |
| One read, today | 79 of 80 | 1 | 0 | 0 of 344 | 342 of 344 |
| Two reads, today | 79 of 80 | 1 | 0 | 0 of 344 | 341 of 344 |

- The three numbers that one read leaves at Check come from "better" and "worse". The program now accepts these words as a
  direction only if it knows whether more is good for the thing described. That could be made cleverer, but not because of
  these 16 reports: improving a program on its own test makes the test worthless.
- **This count is information, not a second test.** The two mistakes above were fixed after seeing them here. And the
  agent that rewrote the rules for direction words had opened the file with the final test's sentence patterns by mistake,
  so those rules are not independent of the test. A fair new score needs new sentences.

## More data

The same kind of report, with more rows. 4 reports per size, written with the development set's
sentences, so these are extra tests and not part of the final one.

| Rows | System | Mistakes marked Wrong | Missed | Right numbers marked Correct | Cost per report | Time |
|---|---|---|---|---|---|---|
| about 1,500 | NumberCheck, one read | 20 of 20 | 0 | 80 of 80 | $0.18 | 50 s |
| | Claude alone | 19 of 20 | **1** | 80 of 80 | $0.54 | 133 s |
| about 6,000 | NumberCheck, one read | 20 of 20 | 0 | 67 of 67 | $0.15 | 43 s |
| | Claude alone | 13 of 20, 5 more as Check | **2** | 54 of 67, 13 as Check | $0.73 | 60 s |
| | Claude with Python | 20 of 20 | 0 | 67 of 67 | $0.06 or a little more | 21 s |

Claude alone has to add up thousands of rows without a calculator. NumberCheck's cost doesn't grow with the
rows, because rows are never sent.

## Is the second read worth it?

No, so it is **off by default** now. `--second-read` or a checkbox in the app switches it on.

- In all 32 reports it caught no mistake that the first read had missed, because the first read missed none.
- It costs about 19% more, takes about 7 seconds longer, and turned 9 right numbers into Check. (Three of these were
  in the first development run, before the text it gets was improved.)
- It isn't useless. In a separate test, 47 readings were made wrong on purpose. It noticed 46 of them, and
  doubted 4 of the 144 readings that were right. So it may help with a new kind of report, where the first
  read is less reliable.

## What this means

If you only want to know which numbers are wrong, and may give Claude your files, **Claude with Python is a
good choice**, and cheaper. NumberCheck is for when you also need this:

- **Claude doesn't see the figures**, so it can't lean towards an explanation that fits a printed number.
- **Rows stay on your computer.** Only sentences, column names and short lists of values are sent.
- **The rules are fixed.** Rounding, "about", percent and percentage points, and what counts as a doubt are in
  code and tested. The same reading always gives the same verdict.
- **Someone else can check it.** Each result has its calculation in words, its SQL and its rows, and
  `numbercheck recheck` works it all out again without Claude.
- **People decide, and it is recorded:** confirmed terms, overruled verdicts with a note, and any calculation
  that was changed after its result was seen.

## How it was measured

- **The reports** come from a generator: three fictional companies, about 25 to 30 numbers in most reports, varied
  sentences. 8 were for development and 16 for the final test. The two sets share no sentence.
- **The true answers** come from separate plain Python that never uses NumberCheck. Code compares, no model.
- **The planted mistakes:** wrong value, swapped digits, scale slip, wrong period, wrong place or product, wrong
  direction, percent for percentage points, bad rounding, wrong table total, and left-out rows included. 8 of each in the
  final test.
- **Who read:** `claude-opus-5-6` with medium effort, as fresh Claude Code agents. **It was not the paid API**,
  because no key was set up. Each agent got exactly the text that the API would get, and was told to use no
  tools. The logs were checked: none of the counted ones did. Still, they ran on the computer that holds the reports, so
  the label is "blindness requested, not guaranteed".
- **Cost and time** are therefore estimates: the length of the same text and answers at list prices, and the
  agents' own time. For Claude with Python, repeated reading of its own conversation is not counted, so its real
  cost is a little higher.

The files behind every table are in [`evals/results`](../evals/results), and
[`evals/README.md`](../evals/README.md) shows how to count them again.

## What this can't show

- The reports are short and tidy, and one author wrote the program, the sentences and the mistakes. **Expect worse on real
  reports.**
- One model, one run. Another run could differ by a few numbers.
- The mistakes are of ten known kinds. Reports can be wrong in other ways, such as a claim without a number,
  which NumberCheck doesn't check at all. See [LIMITATIONS.md](LIMITATIONS.md).
