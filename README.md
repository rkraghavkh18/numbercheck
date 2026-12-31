# NumberCheck

Spell-check for the numbers in a report. Give it a report and the data behind it: it finds every
number, recalculates it, and marks it **Correct**, **Wrong**, **Check the meaning** or **Can't be
checked**, with the right figure and how it was worked out.

Claude reads the sentences, code does the arithmetic. Claude never sees the reported figures, never
produces a number and never decides a verdict.

*In development. This page is completed at the end of the build.*

```sh
uv sync
uv run numbercheck demo        # the example report, with recorded answers; needs no key
uv run numbercheck check REPORT DATA... --show-request   # exactly what would be sent
uv run numbercheck check REPORT DATA...                  # asks before it sends anything
uv run numbercheck serve       # the same in the browser, with a page to review and export the result
uv run numbercheck recheck RESULT.json REPORT DATA...    # works a saved result out again, offline
```

What goes to Anthropic, what stays on your computer and what is not protected:
[docs/SECURITY.md](docs/SECURITY.md).
