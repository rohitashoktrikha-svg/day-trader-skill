# The private dashboard

One page on claude.ai that only you can open, refreshed by Claude from the
project's skills. Research only: nothing here can place an order.

| file | job |
| --- | --- |
| `build.py` | runs the skills, reads the market, writes one JSON file per section to `trader/dashboard/out/` |
| `analytics.py` | the arithmetic: pressure, indicators, levels, breadth. Pure functions |
| `publish.py` | decides which sections may replace the stored ones, and prints the exact write |
| `page/index.html` | the page. It ships empty and reads its data from its own private database |
| `SCHEDULED-TASKS.md` | the text to add to each scheduled task |

## Why the address never changes

The page and its data are separate. A refresh writes documents into the page's
database (`sections/...`). It does not publish the page again, so the link, the
layout and your saved positions stay as they are.

## Refresh it

1. Save the stored sections: `db_list` on the page, collection `sections`, with `as_file`.
2. `python3 dashboard/build.py --live FILE` (two to five minutes; add `--profile` to pick one)
3. `python3 dashboard/publish.py plan --live FILE`
4. Send the printed list as ONE `db_write_files` call.

If step 4 is refused because a version changed, another task wrote first: repeat 1, 3 and 4.
If step 2 fails, `publish.py note --live FILE --error "..."` logs the failure and touches no data.

| profile | when | refreshes |
| --- | --- | --- |
| `premarket` | before the open | last session's market, holdings, news, filings, Congress |
| `portfolio` | any time | holdings and watchlist, news, filings, results |
| `intraday` | from 10:00 AM ET | market, tape, holdings, opening-range setups and simulations |
| `close` | after the close | everything, on the day's final prices |

## What keeps the data honest

- Each section carries its own data time. An older section never replaces a newer one,
  and a stock that failed today keeps its stored numbers with their own time.
- Every write names the version it replaces, so two tasks cannot overwrite each other.
- A quote from an earlier session is left out of the market and counted. Under 80 %
  coverage the market build is refused.
- A change is withheld when Yahoo's previous close disagrees by more than 2 % with a
  second reading (Massive's close, else Yahoo's own chart): often a split.
- RSI, averages and levels use completed closes, and are withheld when a recent close is missing.
- The scanner's own checks (stale closes, split suspects, the Massive backup) run unchanged.
- The page warns when a section is old, from a past session, or a mid-session reading after the close.

## The pressure score is a proxy

Price bars do not say who started a trade. True buying and selling needs trades and
quotes, which this project does not have. The score is `100 x base x volume`, capped at 100:

- base = 45 % today's change / (2 x the stock's normal day), 35 % close location in the
  day's range, 20 % distance from VWAP / (half a normal day). Missing parts drop out and the
  weights rescale; with fewer than two parts the score is N/A.
- volume = the square root of relative volume, held between 0.6 and 1.4.

## Massive

Free plan: completed days only, 5 requests a minute. `build.py` spaces requests 12.6
seconds apart and reads each day once. Ten days give the average volumes, and the scanner's
backup shares them. One session's answer covers the whole market. If two tasks run at the
same minute they share the key's limit: keep them at least five minutes apart.

## Private by design

- `trader/dashboard/` is ignored by git. Never commit it: the market data is licensed for
  personal use, and showing it to others needs another plan. For the same reason do not share the page.
- Your tickers are not in the code. They live on the page and are read back with `--live`.
- Quantities and purchase prices are typed into the page, stored in `portfolio/positions`,
  and readable by you alone. The refresh never reads or writes them, and `publish.py`
  refuses a section that carries such a field.
- To change the lists: `build.py --live FILE --holdings ... --watch ...` once.

## First-time setup

Publish `page/index.html` as a private artifact, then declare its database with owner-only rules:

```json
{"db": {"rules": [{"path": "sections", "read": "owner", "write": "owner"},
                  {"path": "portfolio", "read": "owner", "write": "owner"}]}}
```

Then build with `--holdings` and `--watch`, and plan with `publish.py plan --first`.

## Tests

`python3 -m unittest discover -s tests` runs everything offline, on made-up data.

## Buy and sell lines

The page works these out from the stored daily bars. Buy: a close above the highest close of
the 20 days before it. Sell: a close below the lowest close of the 10 days before it. Each day
sees only earlier days, and results assume the next day's open, with no costs or taxes. It is a
fixed research rule: the page shows its own record, losses included, and sends no order.

## Learn page

Six beginner lessons. Every example is picked from the live holdings by a fixed condition, so no
ticker or position is written in this repository. The calculator runs in the page and saves nothing.
