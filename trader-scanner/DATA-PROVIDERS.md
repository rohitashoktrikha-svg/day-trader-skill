# US stock price data: alternatives to Yahoo Finance

Compared on 2026-12-23. **Only Massive Basic has been added** (free, an optional
backup for missing daily closes, see SKILL.md) and nothing was bought.

How far to trust it: the Yahoo rows were measured by this project. The other
numbers come from search results that quote each provider's own pages, linked
below, unless marked (third party). The pages could not be opened directly from
the session that wrote this, and prices change: open the link before signing up.

## Why look: what Yahoo did (measured)

- On Dec 23 2026 the Dec 22 **daily** close was null on every chart checked, still
  so at 2 PM ET. The daily scan now refuses to run on that, so Yahoo's gap stops the scan.
- The same day, Yahoo's 5-minute bars for Dec 22 and its previous close were
  there (RKLB 56.25 and 56.24). The gap was in the daily bars only.
- The endpoints are unofficial: no contract, no published limit, no support.

## The comparison

| provider and plan | Coverage | Latency | Limits | Cost |
| --- | --- | --- | --- | --- |
| Yahoo (in use) | all US listings | seconds to minutes behind, unstated | unpublished; answers 429 | free, unofficial |
| [Alpaca Basic](https://docs.alpaca.markets/us/docs/about-market-data-api) | all US stocks; history since 2016 from all exchanges (SIP) | live from IEX only; all-exchange data once 15 minutes old | 200 calls a minute, 30 streamed symbols | free with an account |
| [Alpaca Algo Trader Plus](https://docs.alpaca.markets/us/docs/about-market-data-api) | all US exchanges | live | 10,000 calls a minute | $99 a month |
| [Massive Basic](https://massive.com/pricing) (was Polygon.io) | all US tickers, 2 years | end of day; the current day only after midnight ET | 5 calls a minute | free |
| [Massive Starter](https://massive.com/pricing) | all US tickers, 5 or 10 years (its pages disagree) | 15 minutes | unlimited calls | $29 a month |
| [Massive Developer](https://massive.com/pricing) | adds trades, 10 years | 15 minutes | unlimited calls | $79 a month |
| [Massive Advanced](https://massive.com/pricing) | all history | live | unlimited calls | $199 a month |
| [Tiingo Starter](https://www.tiingo.com/products/consolidated-real-time-stock-api) | 500 different symbols a month | live from IEX only | 50 calls an hour, 1,000 a day, 1 GB a month | free |
| [Tiingo Power](https://www.tiingo.com/products/consolidated-real-time-stock-api) | all symbols | live from IEX only | 10,000 calls an hour, 100,000 a day | $30 a month, personal use |
| [Twelve Data Basic](https://twelvedata.com/pricing) | US stocks and ETFs | stated as live | 800 credits a day; 8 a minute (third party) | free, not for commercial use |
| [Twelve Data Grow](https://twelvedata.com/pricing) | same | stated as live | from 55 credits a minute, no daily cap | $29 to $79 a month (its pages disagree) |
| [Financial Modeling Prep Starter](https://site.financialmodelingprep.com/developer/docs/pricing) | US | stated as live | 300 calls a minute; the free plan has 250 a day and no live data | $29 a month |
| [Finnhub free](https://finnhub.io/pricing) | US quotes; **price bars are a paid feature** | stated as live | 60 calls a minute | free; US market data from $49.99 a month |
| [Alpha Vantage](https://www.alphavantage.co/premium/) | US | free: end of day. Delayed or live needs a paid plan | free: 25 calls a day | from $49.99 a month (third party) |
| [Databento Standard](https://databento.com/pricing) | US equities, own consolidated feed | live | usage-based history, $125 of free credit | $199 a month |

IEX is one exchange with a small share of US volume. A bar built from IEX alone
can miss the true high or low, so it is **not good enough for an opening-range
breakout**, whose level is the range's exact high.

## What fits this project

A whole-universe daily scan covers about 5,900 symbols, and an opening-range
scan needs all-exchange 5-minute bars minutes after they close.

| need | free options that work | why others do not |
| --- | --- | --- |
| Daily closes, whole universe | Alpaca Basic: many symbols a request, all exchanges, fine once 15 minutes old. Massive Basic: one call returns a whole market day | Tiingo Starter (500 symbols), Alpha Vantage (25 calls), Finnhub (no bars), Twelve Data Basic (800 credits) |
| Opening-range breakouts, live | none. Yahoo stays, or pay | free live feeds are IEX only; Alpaca Basic's full data is 15 minutes late |

**Added: Massive Basic**, for *daily* closes only, used when Yahoo has a gap. The
user lives in Canada and reports that Alpaca's sign-up form does not support it,
so Alpaca Basic, the first choice here, is out. What was checked for Massive:

- [Grouped daily](https://massive.com/docs/rest/stocks/aggregates/daily-market-summary):
  one request returns open, high, low, close and volume for every US stock on one
  date, split-adjusted by default, OTC left out. Its pages list it in every Stocks plan.
- Free plan: 5 requests a minute, 2 years of history, end-of-day data.
- When a day appears: its pages disagree, 8:15 PM ET or after midnight ET. Before
  that the answer is HTTP 403. This project only asks for days before today.
- Tried live on 2026-12-23: one request returned 12,632 stocks for Dec 22, the day Yahoo
  lacks. A scan of 5,899 symbols used 5 requests, filled 609 of 627 liquid charts and
  refused 18. All 103 matches were compared with Yahoo's separate previous close: 101
  within 0.1 %, the furthest 0.5 % off.
- Canada: its [support article](https://massive.com/knowledge-base/article/can-i-us-massives-data-if-i-am-not-a-us-citizen)
  says nothing is geographically restricted, and the
  [individual terms](https://massive.com/legal/individuals-terms-of-service) bar only
  countries under US sanctions or embargo.
- Those terms allow personal, non-business use by one person, 18 or older. Showing the
  data to anyone else needs a business plan: never commit Massive's data to this public
  repository (`trader/` is ignored by git, and the tests use made-up answers).

If live opening-range scans from an official feed are wanted
later, Alpaca Algo Trader Plus at $99 a month is the cheapest plan here whose
own docs state live data from all US exchanges. Tiingo also offers a consolidated
feed (price not found), and the cheaper "stated as live" plans do not say which
exchanges they cover: ask before paying.

Before adding another provider:

1. Open its pricing and terms pages. Confirm the numbers above and that personal use is allowed.
2. Keep keys in environment variables, never in `trader/config.json` or the chat.
3. Compare its closes with Yahoo's on a day when both are complete. Adjusted
   and unadjusted closes differ, and mixing them can invent a breakout.
4. Say in the watchlist which source each close came from. Never fill one
   chart from two sources without saying so.
