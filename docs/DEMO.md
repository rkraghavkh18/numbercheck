# A three-minute demo

It needs no API key and no network: the example uses recorded answers. Practise it once.

**Before you start**

```sh
uv run numbercheck serve
```

The browser opens. Make the window at least 1,200 px wide.

## 0:00 The problem
> "Someone sends you a sales review an hour before the meeting. It has 33 numbers in it. Which ones are wrong?"

Open `examples/meridian/report.md` next to the browser and let people look for ten seconds. Hardly anyone
finds one.

## 0:20 What Claude sees
Press **Try the example**.

> "This is exactly what would go to Claude. Every figure is covered, and no row of the data is sent. Claude's
> job is to say what each sentence means, not whether it is right."

Point at `₹[[n1]] crore`, then at the list of columns. Press **Check the numbers**.

## 0:50 The result
> "33 numbers: 23 correct, 7 wrong, 1 to check, 1 that isn't in the data, and 1 that is a limit and not a claim.
> Nothing is left out of that sum."

Press `J` to go from problem to problem. Stop at three of them:

1. **39.5%** — "The data gives 35.9%. Someone swapped two digits."
2. **₹73.8 lakh** — "That is a real figure, but with the cancelled order in it. The report says that cancelled
   invoices don't count. This is the kind of mistake that checkers who see the figure can talk themselves into."
3. **1.5%** — "The margin moved from 26.9% to 28.4%. That is 1.5 percentage *points*, not percent."

## 1:50 Why you can believe it
Stay on the last one and open **Show the query**.

> "The words, the query and the number of rows are all here. Claude didn't write this SQL. It filled in a form, and code
> made the query and did the sum."

Scroll to **How we read your terms** and point at "net sales".

> "This is the one thing a person should look at: how each term was read. If I change it, every figure that uses it
> is worked out again, and it is labelled as changed after the result was shown."

## 2:30 What it can't do
> "Correct means that it matches the data. If the data is wrong, so is the answer. It doesn't check claims without a number.
> And in my own test, Claude with Python found the same mistakes for less money. What you get here is that the
> figures and rows stay private, the rules are fixed, and someone else can check the check."

## 2:50 Close
Press **Export** and download the marked report.

> "This is the page you attach to the email."

## Questions that come up
- **How well does it do?** On 16 made-up test reports it found all 80 planted mistakes, with no false alarm among 344
  right numbers. The rules are stricter now; today's version calls one of the 80 "Check the meaning". Real reports are messier. See [RESULTS.md](RESULTS.md).
- **What does it cost?** About $0.18 for a report with 30 numbers, estimated at list prices.
- **Can I use my own report?** Yes, with a Claude sign-in: **Start** takes a report and its data. Only use files that you are allowed to
  send to Anthropic; the page shows exactly what goes there.
- **What if the reading is wrong?** The calculation is there in words. You can change the term, or overrule the number
  with a note, and both are recorded.
