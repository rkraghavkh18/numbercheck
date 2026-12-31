# What NumberCheck can't do

Read this before you rely on a result.

## What "Correct" means, and what it doesn't
- **Correct means: it matches the data you gave.** If an invoice is missing from the file, or an amount was
  typed in wrongly, a figure can be Correct and still not be true.
- **It isn't audit, accounting or legal advice**, and it doesn't replace the person who signs the report. It
  has had no outside review.
- **Claude can misread a sentence** in a way that happens to give the printed figure. That is rare, because
  Claude doesn't know the figure, but it can happen. Every result shows its calculation in words, so you can
  check the reading.
- **A wrong reading can also make a right figure Wrong.** Look at the explanation before you change a report.

## What is not checked
- **Claims without a number.** "Sales were strong" and "the best quarter so far" are not looked at.
- **Rankings.** In "South was the largest region with ₹1.64 crore" the amount is checked, but not whether
  South really was the largest.
- **Causes and forecasts.** "Because of the new price list" isn't checked. A target or forecast is "Can't be
  checked" unless it is in the data.
- **Pictures, charts and scans.** They are listed under "Not read". There is no OCR.
- **Whether the data is complete.** Odd things in the files are pointed out, such as empty cells, hidden rows
  and formulas without a saved value. A row that was never exported can't be noticed.

## What it can work out
Sums, averages, medians, counts, different values, the smallest and largest, and these built from them:
differences, changes in percent, shares, ratios, and changes in percentage points. Each part uses one table.

It can't join tables, follow running totals or balances, convert currencies, adjust for inflation, or work out
growth per year over several years. Such figures come out as "Can't be checked".

## Files
- Reports: `.md`, `.txt`, `.docx` and `.pdf` with real text, up to 20 MB, 300 pages and 1,500 numbers.
- Data: `.csv` and `.xlsx`, up to 100 MB and one million rows in a table. Old `.xls` files, macros and files
  with a password are refused.
- Tables in PDF files depend on how the PDF was made. Merged or missing lines can hide a heading. Word is safer.
- The numbers are read in Western, Indian and common European styles, with English words around them. Reports in
  other languages are not supported.

## The measurement
- It was measured on made-up reports. They are shorter and tidier than real ones, and the program and the test
  have the same author. See [RESULTS.md](RESULTS.md).
- **It hasn't been run with a paid API key yet.** The calls are tested against a stand-in, and the measured
  answers came from Claude Code agents that got the same text.

## Privacy
Sentences, column names and short lists of values go to Anthropic. Names of people in the text go with them.
[SECURITY.md](SECURITY.md) says exactly what is sent, and how to hold a column back.
