# Notes from the field

How this would go with a real customer: the problem, the questions, the unclear requirements, the roll-out, and what
went wrong while building it. The customer here is made up. **No real customer has used NumberCheck yet.**

## The customer's problem

Meridian Home sells furniture. Every month an analyst exports invoices and writes a sales review, partly with an AI
assistant. The finance lead has an hour to check it before it goes to the board.

Checking means finding each number in a spreadsheet again. There are 33 on one page. In practice the lead checks the
five that look odd, and signs. Last quarter the board got a figure with a cancelled order in it, and the next meeting
was about that figure and not about the business.

So the wish is not "an AI that checks reports". It is: **"tell me which numbers I still have to look at, and don't tell me a
number is fine when it isn't."** The second half decides the design.

## Ten questions to ask first

1. Show me the last report that went out with a mistake. How was it found, and what did it cost you?
2. Who signs the report, and what do they check today? How long does it take?
3. Where do the numbers come from? Can I see the export exactly as the analyst gets it?
4. What does "net sales" leave out? Is that written down anywhere? Would two people here answer the same?
5. When does your fiscal year start? Are the amounts in rupees, thousands or lakhs?
6. How do you round, and when is a difference too small to matter?
7. Which is worse: a wrong number that slips through, or a right one that you have to look at again?
8. What may leave your computers? Who decides that, and do they know about names in the text?
9. Which reports are always the same, and which are written new each time?
10. If this works, what would you stop doing? What would you have to see before you rely on it?

Question 7 sets the rules for doubtful cases. Question 4 usually takes the longest.

## Three unclear requirements, and the rule each one became

**"Net sales" without a definition.** One sentence says that net sales exclude cancelled invoices. Another gives "units
sold" and says nothing.
*Rule:* what a report says about a term applies everywhere that the term is used. If it says nothing and another reading gives
another result, the figure is "Check the meaning" and not Correct. A person confirms the term once, and it's kept in
`setup.yaml` for next month.

**"Improved by 1.5%", when a margin goes from 26.9% to 28.4%.** Some people write percent and mean percentage points.
*Rule:* a change between two percentages is in points. "1.5%" is Wrong, and the likely cause says "percent written for
percentage points". It is a strict rule, so it's explained every time.

**"About ₹42 lakh."** How far off may "about" be?
*Rule:* the figure has to be right as it is printed. A softening word allows a difference of up to 5%. The customer can change that number, and it is
shown. A number without such a word gets no allowance, however small the difference.

## Setting up a new customer

Allow half a day, with the person who writes the report and the one who signs it.

1. Take one past report that everybody agrees is right, and one with a known mistake.
2. Write the facts in `setup.yaml`: fiscal year, currency, scale, number style.
3. Look at the page "Before anything is sent" together with whoever is responsible for data protection. Hold back
   columns until they are content.
4. Run the right report. Each number that isn't Correct is a term to agree on, a sentence that can't be checked, or a
   mistake that nobody knew about. Go through "How we read your terms" and confirm each one.
5. Run the report with the mistake. If it isn't found, stop and find out why.
6. Export the setup file. Next month starts from there.

## Roll-out and measuring

| Weeks | What happens | Go on if |
|---|---|---|
| 1 and 2 | Past reports only. Someone who knows the answers compares. | No known mistake was marked Correct |
| 3 to 6 | Next to the manual check. Nobody relies on it yet. | It finds at least what people find, and people agree that its "Wrong" is wrong |
| From week 7 | It comes first. People look at everything that isn't Correct, and at a sample of what is. | The sample stays clean |

What to count each month:
- **Mistakes that were marked Correct**, from the sample and from later corrections. One is enough to stop and look.
- False alarms. If there are many, people stop reading them.
- How many numbers needed a person, and the minutes from draft to signature.
- Overruled verdicts, with their notes. They show which rule or term is missing.

What would end the project: the export can't be trusted, most of the numbers come from systems nobody can export, or
the report has mostly text and few numbers.

## What went wrong during the build

**The comparison did as well as the product.** On short reports, Claude with Python found every planted mistake too,
faster and for less money. That was not the hoped-for result. It is in the README, and it changed what the product claims:
privacy, fixed rules and a check that others can repeat, not better accuracy.

**The second read didn't pay for itself.** A second look by Claude at every calculation seemed an obvious safeguard. In 32
reports it caught nothing extra, cost about 19% more, and made some right numbers doubtful. It is off by default now.

**The final test still found two mistakes in the program.** "Gave up 47.9%" was read as a rise because of the word
"up". And in "£52,041, 1,078.7% better" the percent sign went to the wrong number. Both made a right number doubtful, none made a wrong one
Correct. They are fixed, and the published score is still the one from before.

**One fix was too generous.** Two calculations for the same term may differ in their filters and still mean the same.
The first version of that comparison also accepted a real conflict. An older test failed and showed it. Conditions now
count as the same only when they pick the same values.

**All tests passed, and there were still 84 ways to trick it.** At the end, seven agents attacked the program, each from
another side: the finder, the comparison, the data, the files, the request, the web app, the calculator. Each had to prove a
problem with a failing test. "Sales fell 9–11%" was Correct when sales had risen. `₹(55,800)` lost its minus. "No fewer than
46" was read as "fewer than 46". A "Total" row in the data was added to its own parts. The tests written during the build had missed these,
because the same author had the same blind spots. A last look after the fixes found "sales did not rise 10%" marked Correct. So a
review like this belongs before a roll-out, and there will be more to find.

**One reviewer's helper saw the test.** The agent that rewrote the rules for directions opened a file that also held the final
test's sentence patterns, and said so. The published score is older than that, so it stands. A new score needs new sentences.

**There was no API key.** So the answers came from fresh Claude Code agents without tools. That gave a full
measurement for no API cost, but the real API calls have only been tested against a stand-in. This is said wherever
results are shown.

**Changing one word can cost a recording.** The example's recorded answers belong to the exact text that was sent. A small
improvement to the instructions makes them invalid. A test notices that, so instructions are now changed rarely and
together.
