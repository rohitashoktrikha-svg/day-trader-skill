---
name: trader-news
description: >-
  News Monitor. Tracks breaking news on every stock you watch and flags what
  moves it: Yahoo Finance headlines with their publisher, exchange trading
  halts, each company's material SEC filings (earnings, share offerings and
  dilution, financing, debt defaults, delisting, late reports, deals, CEO
  changes, restatements, bankruptcy) and how far each stock is from
  yesterday's close. Keeps verified facts apart from interpretation. Shows only what is new since the
  last check, newest first, in New York time, tags each item (earnings,
  analyst, deal, halt, regulatory, macro...) and never repeats one. Use when
  the user says "any news on TSLA", "why is this moving", "what's the news on
  my watchlist", "morning briefing", "pre-market news", "monitor the news",
  "did anything break", "check the 8-Ks", or after /trader-scanner finds setups.
argument-hint: "[tickers]"
---

# trader-news

A chart can look perfect and still be about to gap on an earnings date, a
halt or a share offering. Before a setup becomes a trade, this skill reads the
feeds that carry those first, for every stock on the watchlist, and tells you
only what is new. It also prints how far each stock has moved today, so a
headline and a move sit side by side.

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/news.py"                         # watchlist + plan + portfolio
python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers TSLA NVDA --hours 12
python3 "${CLAUDE_SKILL_DIR}/news.py" --no-sec --json
```

## What it reads and writes

| file / feed | what |
| --- | --- |
| `--tickers`, else `trader/watchlist.json` | the scanner's hits (trader-scanner). A list made for another day is skipped as OUTDATED |
| `trader/plan.json` | the trade you are planning (trader-exit). An older day's plan is skipped |
| `trader/portfolio.json` | what you hold (trader-broker records fills there) |
| Yahoo Finance headline RSS | `https://feeds.finance.yahoo.com/rss/2.0/headline?s=TSLA&region=US&lang=en-US` |
| Yahoo Finance chart endpoint | the last price against yesterday's close (unofficial, can lag) |
| Yahoo Finance news search | more headlines, each with its publisher; only stories Yahoo ties to the ticker |
| Nasdaq Trader halt feed | trading halts on every US exchange; one with no resumption time is shown every time |
| SEC EDGAR filing list | every form that can move a stock: 8-K, 6-K, 10-Q, 10-K, 424B, S-1, S-3, F-1, F-3, NT, 25, 15, 13D, tender and merger documents (`--forms 8-K,10-Q` for only some). If it fails, the 8-K feed is read and a note says so |
| the filing itself | the text of up to 12 new 8-Ks and 6-Ks and their press releases (`--max-docs`), searched for the events below |
| | SEC reads need `sec_user_agent` in `trader/config.json` or `SEC_USER_AGENT`, else filings are skipped with a note |
| `trader/state/news.json` | what has been shown (kept 30 days) and each ticker's CIK |

## Facts and interpretation

The output keeps them apart. Keep them apart in the brief too.

| label | what it is | how to say it |
| --- | --- | --- |
| `FACT` | a filing was made, its form and items, a halt was posted | state it, link it |
| `QUOTE` | the filing's own sentence, word for word | quote it: the company said it to the SEC |
| `PRESS RELEASE` | the sender's own words over a wire: check who sent it, it may not be the company | "the company says", if it was the company |
| `REPORTED` | a publisher's headline | "Reuters reports": not verified |
| `INTERPRETATION`, `!`, tags | a keyword or form rule's reading | "may mean": never as a fact |

The rules look for default (missed payments, default notices, forbearance,
bankruptcy, going-concern doubt), dilution (share and convertible sales,
at-the-market programs), financing, delisting, regulatory (FDA, SEC, DOJ, FTC),
accounting (restatements) and earnings events. They skip conditional sentences
("if an event of default occurs"). They miss things and they can be wrong: a
shelf registration (S-3) permits a sale, it is not one. "Text not read" means
nobody looked, not that nothing is there.

## The rules

- **Headlines are leads, not facts.** Before telling the user something
  happened, open the story or the filing and read it. Quote the source and
  link it. Never summarise a paywalled story you could not read: say so.
- **Filings beat headlines.** If an 8-K and a headline disagree, the 8-K is
  what the company told the SEC.
- **Say what it touches.** Every item lists the tickers it touches and its
  tags: earnings, analyst, legal, deal, capital, dilution, financing, default,
  delisting, accounting, people, risk, halt, regulatory, macro. `!` marks a
  halt, a key form (an offering, a late-report notice, a delisting, a 10-Q or
  10-K), a matched event, or a key 8-K item: earnings results (2.02), new debt
  (2.03), a default trigger (2.04), an unregistered share sale (3.02), an
  officer change (5.02), an impairment (2.06), a delisting notice (3.01), past
  financials no longer reliable (4.02), bankruptcy (1.03) or a cyber incident (1.05).
- **Read the notes.** "Nothing new" with a note that a source failed means it
  was not checked. Say so.
- **MOVING** marks a stock 3 % or more from yesterday's close (`--move-pct`).
  Before the open or on a weekend the line says NOT a price from today.
  A move with no headline is worth saying out loud too.
- **No predictions.** Report what was published and how far the price is from
  yesterday's close. Never say what the stock will do next.

## Steps

1. Run the check: `python3 "${CLAUDE_SKILL_DIR}/news.py"`. Exit code 1 means
   nothing new. `--all` shows items already seen, `--json` gives everything
   machine readable, `--dry-run` leaves the state alone.
2. Read the items that matter: every `!` filing, anything tagged earnings,
   halt, legal, regulatory or risk, and every MOVING ticker first.
3. Write a short brief, per ticker, in two parts with these headings:
   - **Verified facts**: only what a filing, a halt notice or a price line
     shows, each with its link and time. Then, marked "reported by", headlines.
   - **AI interpretation**: why it may matter to the setup (for example
     "earnings are this week: an overnight gap can jump past any stop"), and
     what is not known. Never put a guess, a tag or a headline under facts.
4. If a story changes the picture, say so before `/trader-entry` and
   `/trader-exit`: an earnings date inside the trade, a halt, an offering.
   Never act on a headline alone.

During the session: `/loop 15m /trader-news`, or a scheduled task each
morning before the open.

## Example: the reel

Monday 2026-10-19, TSLA broke its opening range at 10:15 AM ET. The check at
10:15 (Yahoo Finance's TSLA feed, 16 headlines since 8:00) leads with the
morning's real stories: "Meta and Musk earnings and September pending home
sales: What to Watch" (8:00, earnings), "Tesla-SpaceX Merger Mania Strikes
Wall Street Ahead of Earnings" (8:04, earnings, deal), "Tech Stock Rebound
Nudges US Equity Futures Mostly Higher Pre-Bell" (8:02, macro). The brief:
"Tesla reports this week, so the stock can gap overnight; today's trade is
in and out before the close. No new 8-K." At 10:52 the price line reads
`TSLA 366.48 +3.31% vs yesterday's close 354.72 at 10:52 ET  MOVING`. When a
ticker has no news, say so rather than padding the brief.

## What it never does

- Never invents or embellishes a story, a quote or a number.
- Never trades on news, and never tells the user to buy or sell because of a
  headline.
- Never hammers a server: one request per feed per ticker, a pause between
  calls, and SEC's 10 requests a second limit stays far away.

## Safety

Education and tooling, not financial advice. This skill only reads and
reports. Nothing places an order except `/trader-broker`, after
`/trader-risk` passes and the user types an explicit yes for that order.
