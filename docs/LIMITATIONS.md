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

## When you get "Check the meaning" although the figure is right
NumberCheck prefers a needless doubt to a wrong "Correct". Expect one here:

- **The data has total rows.** Rows such as "Total" are noticed by their name, by a missing label, or because the last row
  adds up. Every figure from that table then gets a doubt, so take them out. A total with an unusual name in the middle of
  a table is not noticed.
- **The data doesn't say the currency or the scale.** A header such as "Net sales (INR)" names a currency, but not whether
  the amounts are in rupees or lakhs. Say both in the setup. A general scale isn't applied to a price or cost per unit.
- **The direction isn't clear:** "better" or "worse" where NumberCheck doesn't know if more is good, "fell -10%", "fell
  threefold", words for up and down that it doesn't know, a loss that the data stores as a positive amount.
- **A "not" stands before the figure**, as in "sales did not rise 10%".
- **The number can be read in two ways:** "1.2L" without a currency, a number from 1900 to 2099, "three quarters of", a dash right
  after a number, "5 points", or digits with formatting marks between them.
- **"Higher than", "short of" or "up to"** can be a limit or a comparison. If only the limit fits, it is Check.
- **Percentages without a % in the header or the cells**, and dates or numbers in a file that fit two styles.
- **A limit that leaves nothing out**, such as "46 orders were above ₹5,000" when all 46 are.

## Mistakes it can still make
- **A period that the sentence doesn't name.** NumberCheck accepts any period that the report names somewhere. The same goes
  for one region, status or customer that Claude picks without the sentence naming it. The explanation shows both; read it.
- **Different spellings.** Capitals, spaces and invisible characters are noticed. "Cancelled" and "Canceled" count as two
  different values without a notice.
- **Hidden rows in Excel are counted.** If the report leaves them out, a right figure can come out as Wrong. The reason
  names them.
- **Tables without lines in a PDF** are recognised only when the gaps between the columns are wide. Otherwise the figures
  lose the unit in the heading, and a right figure can come out as Wrong.
- **A column whose numbers all look like 1.234**, in a file that doesn't show whether the dot marks decimals or thousands,
  can make a right figure Wrong. It is never Correct.
- **Strict words.** "Almost 10%" is Wrong if it was exactly 10%. "Rose 9 to 10%" is Wrong at 10.04%.

## Files
- Reports: `.md`, `.txt`, `.docx` and `.pdf` with real text, up to 20 MB, 300 pages and 1,500 numbers.
- Data: `.csv` and `.xlsx`, up to 100 MB and one million rows in a table. Old `.xls` files, macros and files
  with a password are refused.
- Tables in PDF files depend on how the PDF was made. Merged or missing lines can hide a heading. Word is safer.
  Columns of text are read one after the other only where they are clearly columns.
- Drawings with text, WordArt, equations and inserted files in Word, and slanted text, comments, form fields and attached files in PDF, are listed under
  "Not read". A number beside a character that can't be identified is "Can't be checked".
- A data file needs a row with column names. A first row that clearly holds values is refused. If it holds only words and
  whole numbers, it can be taken for names, so look at the page before sending.
- A calculation with more than 12 conditions, or a condition with more than 500 values, can't be checked. Neither can ratios
  such as 3:2, numbers such as 3.3e6, or a change in percent that starts from zero or from a loss.
- The numbers are read in Western, Indian and common European styles, with English words around them. Reports in
  other languages are not supported.

## The measurement
- It was measured on made-up reports. They are shorter and tidier than real ones, and the program and the test
  have the same author. See [RESULTS.md](RESULTS.md).
- **The rules became stricter after the measurement.** The published score belongs to the version before that.
- **It hasn't been run with a paid API key yet.** The calls are tested against a stand-in, and the measured
  answers came from Claude Code agents that got the same text.

## Repeating a check
`numbercheck recheck` repeats the calculations. It can't confirm who read the sentences, with which model, whether that was
blind, or whether a label such as "changed after the result was shown" was taken out of the file. After an update of
NumberCheck, a kept check may have to be started again.

## Privacy
Sentences, column names and short lists of values go to Anthropic. Names of people in the text go with them.
[SECURITY.md](SECURITY.md) says exactly what is sent, and how to hold a column back.
