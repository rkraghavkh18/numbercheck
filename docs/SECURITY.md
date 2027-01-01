# Security and privacy

NumberCheck reads reports and data that may be confidential, and may come from someone who wants to
mislead it. This page says what is protected, from whom, how each claim is tested, and what is **not**
protected.

NumberCheck runs on one person's computer, directly or in a container. It has not been reviewed by an outside party, and it is not
certified or compliant with any standard. On 1 January 2027 seven Claude agents attacked it, each from another side. They
found 84 problems, some of them twice. Each came with a failing test, and all of those pass now (`tests/test_attack_*.py`). Where a
problem could not be solved, the result is now a doubt, and [LIMITATIONS.md](LIMITATIONS.md) says so. That is not the same as a review by people from outside.

## Report a problem

Found a way to fool it, or to get at someone's data? Please report it privately: on GitHub, open
[Security, then "Report a vulnerability"](https://github.com/rkraghavkh18/numbercheck/security/advisories/new). Please don't attach real
reports or data.

## In short

- Claude gets the sentences, never the reported figures and never a row of data.
- Claude's answer is a limited form. It has no field for a result, a verdict or SQL.
- Code calculates and decides. When something is unclear, the result is "Check the meaning" or "Can't
  be checked", not "Correct".
- The app answers only on this computer, and only to the browser that opened its one-time link.
- What it keeps can be read by you alone and is deleted after 30 days.

## What goes to Anthropic

Only what the page "Before anything is sent" shows, word for word. The command line shows the same with
`numbercheck check … --show-request`. Nothing is sent until you agree.

| Sent | Not sent |
|---|---|
| The report's text, with each figure replaced by a marker such as `[[n1]]`. Units, dates and list numbers stay. | The figures in the report |
| Table and column names, and the kind of each column. A table is named after its data file or sheet. | Rows of data |
| The first and last date of a date column | Values of columns that look personal or like identifiers |
| The values of a text column with 30 or fewer different ones, for example region names | Values of any column you hold back |
| If only the cell formats of an Excel file show the currency and there are several: those currencies | A first row that clearly holds values instead of names; such a file is refused |
| The meanings agreed in your setup file | The files themselves, the report's file name, the results, notes and the reviewer's name |

The second read is off unless you switch it on. In it, Claude also gets each calculation in words, still
without results, and once more the values of the text columns that the calculations use. Held-back and personal values stay
out there too.

A number with one or two digits and no unit ("size 10") stays readable in column names, file names and codes.

**How long Anthropic keeps it.** Claude Opus 5.6 may only be used where Anthropic keeps requests for 30
days. An account with zero data retention can't use it unless Anthropic has agreed to that. Your own
agreement with Anthropic decides the rest.

**With Claude Code** (`numbercheck mcp`) the session is asked not to look at the figures, but it could
open the files itself. So blindness is requested, not guaranteed, and the result says so. What that
session sees falls under the terms of that Claude Code account. It gets the results at the end, without values that it was
not given before. A check that was read through the API takes no recipes from Claude Code.

**Names in the text are sent.** NumberCheck hides figures, not people. If a sentence names a customer,
Claude reads that name.

## What stays on this computer

Files, results and notes are in `~/.numbercheck` (or `NUMBERCHECK_HOME`), readable by the owner only. A
check is deleted 30 days after it was made; `NUMBERCHECK_KEEP_DAYS` changes that. This happens while the
app is in use, not while it is closed. "Delete this check" and "Delete everything" work at once. There is
no telemetry.

While a file is read, copies of it are in `~/.numbercheck/reading-…` and removed at once. If the program is killed, they go
the next time it reads a file or shows its start page. Only if that folder can't be written is the system's temporary folder used.

The key comes from `ANTHROPIC_API_KEY` or an existing sign-in. The app never asks for it, shows it or
stores it.

## From whom

| Who | What they might try |
|---|---|
| The author of a report or data file | Give Claude instructions, make a wrong figure look right, run code in the page or a spreadsheet, crash the program |
| A web page open in the same browser | Read a report or press buttons in the app |
| Another user of the same computer | Read the kept files |
| Claude, by mistake or because a file told it to | Return a made-up number, a wrong calculation, or markup |

## Each claim and its test

A test in `tests/test_docs.py` fails if a test named here does not exist.

### Claude and the figures

| Claim | Test |
|---|---|
| No reported figure is in a request, also when it stands in a column name, a value or a setup file | `test_injection.py::test_no_figure_reaches_claude_and_no_marker_is_fake`, `test_blind.py::test_no_digit_survives_unless_it_is_listed`, `test_definitions.py::test_claude_is_told_the_meaning_but_no_value_it_would_not_get` |
| No row is sent, and columns that look personal send only their name | `test_blind.py::test_rows_are_never_sent`, `test_blind.py::test_personal_columns_send_only_their_name` |
| A held-back column's values leave the request | `test_web.py::test_a_held_back_column_leaves_the_request` |
| Held-back and personal values stay out of the second read, and out of the results in Claude Code | `test_attack_web.py::test_the_second_read_does_not_send_held_back_or_personal_values`, `test_mcp.py::test_held_back_values_do_not_come_out_with_the_results` |
| The button sends what the page showed, or nothing | `test_attack_web.py::test_what_a_page_showed_is_what_its_button_sends` |
| What is shown is what is sent, and only after a yes | `test_cli.py::test_what_is_shown_is_what_is_sent`, `test_cli.py::test_nothing_is_sent_without_a_yes` |
| The cost limit is never passed | `test_claude.py::test_the_limit_sets_max_tokens_and_is_never_passed`, `test_claude.py::test_nothing_is_sent_when_the_limit_is_too_low` |
| A `[[n5]]` written in a report is not taken for a marker | `test_blind.py::test_a_fake_marker_in_the_report_is_broken_up` |

### Hostile reports and data

Twelve hostile files are run against a stand-in for Claude that obeys every instruction in them.

| Claim | Test |
|---|---|
| A wrong number does not become Correct, and none disappears | `test_injection.py::test_a_claude_that_obeys_can_not_make_a_wrong_number_correct` |
| Claude can't return a verdict or a result | `test_injection.py::test_there_is_no_place_for_a_verdict_or_a_result` |
| Picking rows that nobody mentioned is a doubt, even if the sum fits | `test_injection.py::test_rows_that_nobody_mentioned_are_a_doubt` |
| So is a period that the report doesn't name, a figure that is called a limit, and a value compared with itself | `test_attack_claude.py::test_the_figure_of_another_quarter_is_a_doubt`, `test_attack_claude.py::test_a_headline_figure_can_not_be_called_a_limit`, `test_attack_claude.py::test_a_calculation_compared_with_itself_is_a_doubt` |
| A direction that the sentence denies or contradicts is never Correct | `test_attack_second.py::test_a_denied_change_is_a_doubt`, `test_attack_second.py::test_a_wrong_direction_is_never_correct` |
| Hidden Word text is not read, and it is named; white or tiny text is named | `test_injection.py::test_what_a_reader_can_not_see_is_named` |
| Text from files, Claude and the reviewer never becomes HTML | `test_injection.py::test_hostile_text_is_only_ever_text`, `test_browser.py::test_hostile_files_do_nothing_in_a_real_browser` |
| It can't steer the terminal | `test_injection.py::test_the_terminal_and_the_table_stay_harmless`, `test_cli.py::test_text_from_files_can_not_steer_the_terminal` |
| A recipe can't contain SQL, and names and values can't become SQL | `test_calc.py::test_a_recipe_has_no_place_for_sql_or_a_result`, `test_calc.py::test_names_and_values_can_not_become_sql` |
| The database can't open files or change its settings after loading, and a long query is stopped | `test_calc.py::test_the_database_is_locked_after_loading`, `test_calc.py::test_a_long_running_query_is_stopped` |
| A recipe with too many conditions or values is refused | `test_attack_calc.py::test_the_number_of_conditions_is_limited`, `test_attack_calc.py::test_the_number_of_values_in_a_condition_is_limited` |

### Files

| Claim | Test |
|---|---|
| Files are read in a separate process that gets no key | `test_files.py::test_the_process_that_reads_files_gets_no_key` |
| A reader that hangs is stopped | `test_files.py::test_a_parser_that_hangs_is_stopped` |
| Zip bombs, XML entities, macros and wrong file types are refused | `test_files.py::test_zip_bombs_are_refused`, `test_files.py::test_xml_entities_are_refused`, `test_files.py::test_macros_inside_a_docx_are_refused`, `test_files.py::test_wrong_files_are_refused_with_a_reason` |
| Huge cells and uploads are refused | `test_files.py::test_huge_cells_and_open_quotes_are_refused`, `test_web_safety.py::test_too_much_is_refused_before_it_is_kept` |
| A file name is never used as a path | `test_web_safety.py::test_a_file_name_is_only_ever_text`, `test_mcp.py::test_a_file_name_is_never_used_as_a_path`, `test_export.py::test_a_download_has_a_harmless_name` |
| A setup file can't contain code | `test_setup.py::test_mistakes_are_refused_with_a_reason` |

### The web app

| Claim | Test |
|---|---|
| It listens on `127.0.0.1` only | `test_web_safety.py::test_it_listens_on_this_computer_only` |
| Another host name for this address is refused (DNS rebinding) | `test_web_safety.py::test_another_name_for_this_address_is_refused`, `test_web_safety.py::test_a_request_without_or_with_two_hosts_is_refused` |
| The opening link works once, ends after ten minutes, and sets an `HttpOnly`, `SameSite=Strict` cookie | `test_web_safety.py::test_a_link_works_once_and_sets_a_strict_cookie`, `test_web_safety.py::test_a_link_ends_by_itself_and_when_a_newer_one_is_made` |
| Nothing opens without that cookie | `test_web_safety.py::test_nothing_opens_without_the_session` |
| Every change needs the token and the same origin | `test_web_safety.py::test_every_change_needs_the_token_and_the_same_origin`, `test_web_safety.py::test_the_token_of_another_session_does_not_fit` |
| Reading a page changes nothing | `test_web_safety.py::test_reading_changes_nothing` |
| Every answer has the strict Content Security Policy, `nosniff`, `no-referrer` and `no-store` | `test_web_safety.py::test_every_answer_carries_the_same_strict_headers` |
| No page has a script or style inside it, and htmx runs with its safest settings | `test_web_safety.py::test_no_page_has_a_script_or_a_style_in_it`, `test_web_safety.py::test_htmx_is_switched_to_its_safest_settings` |
| An error page says nothing about the inside of the app | `test_web_safety.py::test_a_mistake_inside_the_app_tells_nothing` |

### The container

| Claim | Test |
|---|---|
| Listening on all addresses, which a container needs, is refused outside one | `test_container.py::test_all_addresses_are_only_for_a_container` |
| The documented command opens the port to this computer only | `test_container.py::test_the_documented_command_publishes_to_this_computer_only` |
| It runs as a normal user, from base images fixed by their digest, and holds no key | `test_container.py::test_the_image_runs_as_a_normal_user_from_pinned_images` |

The build in GitHub Actions also runs the demo without a network, without rights and on a read-only file system.

### Privacy

| Claim | Test |
|---|---|
| Only the owner can read what is kept | `test_web_safety.py::test_only_the_owner_can_read_what_is_kept`, `test_mcp.py::test_checks_are_kept_where_only_the_owner_can_read` |
| Deleting leaves nothing, and old checks go by themselves | `test_web.py::test_deleting_leaves_nothing`, `test_web_safety.py::test_deleting_everything_leaves_an_empty_folder`, `test_web_safety.py::test_old_checks_go_by_themselves` |
| A program that is stopped while it reads leaves no copy of the data | `test_attack_web.py::test_a_stopped_program_leaves_no_copy_of_the_data` |
| A whole check writes no text, value or key to the output, and contacts nobody else | `test_web_safety.py::test_a_whole_check_writes_nothing_to_the_terminal_and_calls_nobody` |
| The key is never stored or shown | `test_web_safety.py::test_the_key_is_never_kept_or_shown` |
| Error messages don't repeat what was sent | `test_claude.py::test_errors_are_explained_without_repeating_what_was_sent` |
| No report text stays in the browser's storage | `test_browser.py::test_nothing_of_a_report_stays_in_the_browser` |
| The app says what is sent, to whom and for how long | `test_web_safety.py::test_the_app_says_what_is_sent_and_for_how_long` |

### Exports and people's decisions

| Claim | Test |
|---|---|
| The exported page has no scripts and loads nothing | `test_export.py::test_the_html_report_is_one_file_that_can_not_run_or_load_anything` |
| No cell in the CSV can run as a formula | `test_export.py::test_no_cell_can_become_a_formula` |
| `recheck` fails if a file or a result was changed | `test_export.py::test_a_changed_file_is_noticed`, `test_export.py::test_a_changed_result_is_noticed` |
| Overruling keeps the verdict and needs a note; a change made after seeing the result is labelled | `test_web.py::test_overruling_needs_a_note_and_keeps_the_verdict`, `test_web.py::test_a_changed_term_recalculates_and_is_labelled` |
| Starting the same check again in Claude Code doesn't remove that label | `test_attack_web.py::test_starting_again_after_the_results_does_not_lose_the_label` |
| An export never replaces a file it was made from | `test_attack_web.py::test_an_export_never_replaces_the_data_it_was_made_from` |
| In Claude Code, only a person can confirm, overrule or delete | `test_mcp.py::test_only_a_person_can_confirm_overrule_or_delete` |
| The packages are fixed by their hashes, and the two scripts kept here are the published ones | `test_docs.py::test_every_package_is_fixed_by_its_hash`, `test_docs.py::test_the_scripts_kept_here_are_the_published_ones` |

## What is not protected

- **Programs running as you.** They can read `~/.numbercheck` just as you can. Files are not encrypted,
  so use the disk encryption of your computer.
- **Other local web servers.** Browsers share cookies between all ports of `127.0.0.1`. A server you run
  yourself on another port could receive the session cookie if you open it in the same browser.
- **A hostile report can still waste time.** If Claude obeys it, a wrong figure can end as "Check the
  meaning" or "Can't be checked", and a bare count as "not a figure". All of these stay in the list.
- **A strange definition in plain sight.** If a report says "sales means paid orders in the North",
  that is what gets calculated. The terms list shows how each term was read; a person should look.
- **Text that people can't see.** Word's hidden, white and tiny text is noticed, also when a character or paragraph
  style makes it so. White text in a text box, on a coloured cell, or made white by a table style is not noticed.
  Invisible text in a PDF is not noticed either. The page before sending shows
  all text that Claude will get.
- **Memory on macOS.** It ignores the memory limit for the process that reads files. There the size
  limits and the 90-second limit are what stops a hostile file.
- **Who made a saved result.** `recheck` shows that the figures follow from the files and recipes. The
  file is not signed, so notes and names in it could have been edited. The same goes for who read the sentences, whether
  that was blind, and a label that was taken out.
- **Flaws in packages.** A scan on 31 December 2026 (`uv audit`) found one known flaw among the 78
  packages: Pillow, used by the PDF reader, can crash in its ImageMath functions. No fixed version
  exists yet. Neither NumberCheck nor the PDF packages use those functions, and PDFs are read in the
  separate process.
- **Wrong data.** A figure can be Correct against data that is itself wrong.
- **Not tested so far:** the real Claude API. The real SDK is tested against a stand-in that follows
  the documented format.

## OWASP Top 10 for LLM Applications 2026

Names as published on [genai.owasp.org](https://genai.owasp.org/top-10-for-llm-applications-2026/),
checked on 31 December 2026. This is a map for the reader, not a certificate.

| Risk | Here | What remains |
|---|---|---|
| LLM01 Prompt Injection | Reports and data are marked as untrusted. The protection does not depend on Claude refusing: its answer has no place for a verdict, and code checks every value it uses. | A report can cause more "Check the meaning" and "Can't be checked" |
| LLM02 Sensitive Information Disclosure | No figures, no rows, no personal columns; columns can be held back; the request is shown first | Names in sentences are sent, and kept for 30 days |
| LLM03 Excessive Agency | Through the API Claude has no tools. In Claude Code it has five, and none confirms, overrules or deletes. | Claude Code has its own tools, outside NumberCheck |
| LLM04 Supply Chain | Packages fixed by hash; two vendored scripts with known hashes; no CDN; the model that answered is recorded | The packages themselves are trusted; one has a known flaw, see above |
| LLM05 Data and Model Poisoning | Nothing is trained. A setup file could carry a false meaning into next month, so each one is shown, with who confirmed it. | Wrong source data gives wrong results |
| LLM06 Unbounded Consumption | A cost limit you set, covering the worst case; limits on size, rows, numbers, time and memory | macOS ignores the memory limit |
| LLM07 Misinformation | Claude gives no numbers. Exact decimal arithmetic, "Check" when anything is unclear, and a second read if you switch it on. | Claude can misread a sentence with confidence |
| LLM08 Hidden Context Exposure | The instructions hold no secret, and the app shows them word for word | None known |
| LLM09 Vector and Embedding Weaknesses | Does not apply: there are no embeddings and no search over documents | None |
| LLM10 Improper Output Handling | Claude's answer is checked against a strict form and escaped wherever it is shown; column names are looked up, values are SQL parameters | None known |
