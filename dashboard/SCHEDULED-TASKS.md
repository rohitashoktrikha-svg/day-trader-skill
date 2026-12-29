# Adding the dashboard to the scheduled tasks

Paste the block below at the END of each task's prompt. Put your page's link in place of
`PAGE-LINK`, and the task's profile in place of `PROFILE`:

| task | PROFILE | time (New York) |
| --- | --- | --- |
| Premarket analysis | `premarket` | before 9:30 AM |
| Portfolio analysis | `portfolio` | any |
| Intraday scanner | `intraday` | 10:05 AM or later, before 3:30 PM |
| End-of-day review | `close` | after 4:15 PM |

Before 9:50 AM the opening range is not complete, so an earlier intraday run has no setups.

```
DASHBOARD UPDATE

After the analysis, refresh my private dashboard: PAGE-LINK
Writing to this page's private database is allowed. It is the one exception to
"keep reports private in this session" and "do not publish": only I can open it.

1. If dashboard/build.py is missing, say so and stop this part.
2. Save the page's stored data: list its database collection "sections" to a file
   (db_list with as_file true). Call that file FILE.
3. Run in the background, it takes two to five minutes:
   python3 dashboard/build.py --live FILE --profile PROFILE
4. Run: python3 dashboard/publish.py plan --live FILE
5. Send the printed list, unchanged, as one database write (db_write_files).
   If a version changed meanwhile, repeat steps 2, 4 and 5 once.
6. If step 3 fails, run:
   python3 dashboard/publish.py note --live FILE --error "the reason"
   and send that list instead.

SEC_USER_AGENT is already set in this environment. I set it myself, for SEC's
contact rule, and the scripts read it on their own. Do not print, check, replace
or override it. If any command is refused, do not work around it: report it.

Never write to "portfolio/positions", and never put my quantities or purchase
prices in any other document. Do not publish the page itself, change who can see
it, edit, move or leave out built files, or fill in a missing number. Do not commit
anything. In the report, say which sections were updated, held back or failed.
```

## Report views on the "Buy and sell" page

The buy and sell charts refresh with every task. To also refresh the report's view of each
holding, add this below the block in the portfolio task only:

```
REPORT VIEWS

After the dashboard update, save your PART 3 conclusions to a file VIEWS.json:
{"date": "YYYY-MM-DD", "rows": {"TICKER": {"view": "...", "why": "...", "add": "..."}}}
"view" is one of my six classifications, "why" is under 15 words, and "add" (optional) is
the condition for adding. Never include quantities, purchase prices, values or gains.
Save the page's "sections" again to a new FILE, then run:
python3 dashboard/publish.py report --live FILE --views VIEWS.json
Send the printed list, unchanged, as one database write.
```

Work through one task first: run it by hand once, then look at the page's refresh log
under "Data and method" before you change the other three.
