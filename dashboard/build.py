#!/usr/bin/env python3
"""Build the dashboard's data from the existing skills. Standard library only.

    python3 dashboard/build.py --live FILE            # profile picked from the clock
    python3 dashboard/build.py --live FILE --profile intraday   # or premarket, portfolio, close, full
    python3 dashboard/build.py --holdings AAPL,KO,RY.TO --watch TSLA    # the first time, or to change the lists

FILE is the private page's stored sections (see publish.py). Your ticker lists and
the sectors already looked up are read from it, so neither is kept in this repository.

Writes one JSON file per dashboard section to trader/dashboard/out/ (ignored by
git: this repository is public, and the data is licensed for personal use).
publish.py then decides which sections may replace what the private page holds.

Nothing here reimplements a skill. scan.py is imported for the universe, the
Yahoo batches, the setups, the calendar and the Massive backup. The other tools
run as the command lines their SKILL.md documents, on files in a private work
folder, so trader/plan.json, trader/watchlist.json and friends are never touched.
trader-broker is never run: there is no order path here.

Sources: Yahoo Finance (unofficial, can lag), Massive free plan (completed days
only, 5 requests a minute, paced), Nasdaq Trader, SEC EDGAR, the House Clerk.
Exit code 0 when at least one section was built, 1 when none was.
"""

import argparse
import concurrent.futures
import datetime
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import analytics as an  # noqa: E402

# Your own tickers are not in this file: the repository is public. They are read from the private page
# (--live), or given once with --holdings and --watch.
HOLDINGS, WATCH = [], []
INDICES = [("SPY", "S&P 500"), ("QQQ", "Nasdaq 100"), ("DIA", "Dow Jones"), ("IWM", "Russell 2000")]
SECTORS = [("XLK", "Technology"), ("XLC", "Communication Services"), ("XLY", "Consumer Cyclical"),
           ("XLF", "Financial Services"), ("XLV", "Healthcare"), ("XLI", "Industrials"), ("XLE", "Energy"),
           ("XLP", "Consumer Defensive"), ("XLU", "Utilities"), ("XLB", "Basic Materials"), ("XLRE", "Real Estate")]
# Toronto listings and the same company's US listing, for SEC filings and news
SEC_TWIN = {"SHOP.TO": "SHOP", "RY.TO": "RY", "TD.TO": "TD", "ENB.TO": "ENB", "CNQ.TO": "CNQ", "BNS.TO": "BNS",
            "CNR.TO": "CNI", "CP.TO": "CP", "SU.TO": "SU", "BN.TO": "BN"}

AVG_SESSIONS = 10      # Massive days behind the whole market's average volume
MASSIVE_PACE = 12.6    # seconds between Massive requests: the free plan allows 5 a minute
LANES = 2              # Yahoo batches in flight at once, each with scan.PAUSE between requests
TREEMAP = 400          # stocks with a sector looked up, most dollars traded first
TAPE = 150             # stocks drawn in the intraday tape
SCREENER = 3500        # rows in the searchable table
DAILY_BARS = 126       # bars shipped per chart
MIN_COVERAGE = 0.8     # a market build with fewer usable quotes than this is refused
NEWS_EACH = 10         # headlines kept per ticker; verified filings and halts are all kept
CONGRESS_ROWS = 60     # newest disclosures shown, the total is said
MAX_PLANS = 6          # triggered setups carried through exit, budget, risk and the simulation
SKILLS = ["trader-scanner", "trader-news", "trader-analyst", "trader-entry", "trader-exit", "trader-timemachine",
          "trader-budget", "trader-risk", "trader-alerts", "trader-pelosi", "trader-broker"]
PROFILES = {
    # what each scheduled task refreshes. "sectors" follows market.
    "premarket": {"market", "tape", "stocks", "research", "setups"},
    "portfolio": {"stocks", "research"},
    "intraday": {"market", "tape", "stocks", "setups"},
    "close": {"market", "tape", "stocks", "research", "setups"},
    "full": {"market", "tape", "stocks", "research", "setups"},
}


def load_scan():
    spec = importlib.util.spec_from_file_location("trader_scan_dash", os.path.join(ROOT, "trader-scanner", "scan.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


scan = load_scan()
say_lock = threading.Lock()


def say(msg):
    with say_lock:
        print(msg, file=sys.stderr, flush=True)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def ts_iso(ts):
    return iso(datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(ts)))


# ---------------------------------------------------------------- the skills

class Skills(object):
    """Runs a skill's own command line and records what happened to each of the eleven."""

    def __init__(self, work):
        self.work = work
        self.log = {s: {"name": s, "status": "skipped", "reason": "not part of this refresh", "runs": 0,
                        "errors": [], "seconds": 0.0, "summary": "", "ran_at": None} for s in SKILLS}
        self.lock = threading.Lock()
        self.log["trader-broker"]["reason"] = "disabled here on purpose: research only, no order can be sent"

    def skip(self, skill, reason):
        with self.lock:
            if self.log[skill]["status"] == "skipped":
                self.log[skill]["reason"] = reason

    def done(self, skill, summary, seconds=None, error=None):
        """seconds given = one real run of the tool; None = only a note on what the runs added up to."""
        with self.lock:
            r = self.log[skill]
            r["runs"] += seconds is not None
            r["seconds"] = round(r["seconds"] + (seconds or 0), 1)
            r["ran_at"] = iso(scan.parse_now(None))
            r["reason"] = ""
            if summary:
                r["summary"] = summary
            if error:
                r["errors"] = (r["errors"] + [error])[:8]
            r["status"] = "error" if r["errors"] and not r["summary"] else "partial" if r["errors"] else "ran"

    def run(self, skill, script, args, timeout=240):
        """-> parsed JSON or None. The tool's own refusal text becomes the recorded error."""
        assert skill != "trader-broker", "order execution is disabled in the dashboard"
        t0 = time.time()
        cmd = [sys.executable, os.path.join(ROOT, skill, script)] + args
        try:
            p = subprocess.run(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
        except subprocess.TimeoutExpired:
            self.done(skill, "", time.time() - t0, "%s took over %d seconds" % (script, timeout))
            return None
        out = p.stdout.decode("utf-8", "replace")
        err = " ".join(p.stderr.decode("utf-8", "replace").split())
        try:
            doc = json.loads(out)
        except ValueError:
            self.done(skill, "", time.time() - t0, (err or " ".join(out.split()) or "no output")[:300])
            return None
        self.done(skill, "", time.time() - t0)
        doc = doc if isinstance(doc, dict) else {"list": doc}
        doc["_stderr"] = err[:600]
        return doc

    def path(self, name):
        return os.path.join(self.work, name)


# ---------------------------------------------------------------- Massive, paced and read once

class Massive(object):
    """scan.massive_get behind a clock and a cache, so the scanner's backup and the average volumes
    share requests and never pass the free plan's five a minute."""

    def __init__(self, getter=None, pace=MASSIVE_PACE):
        self.getter, self.pace = getter or scan.massive_get, pace
        self.cache, self.lock, self.last, self.requests = {}, threading.Lock(), 0.0, 0
        self.stop = False   # set when the market build failed: no more requests for it

    def get(self, day, key):
        with self.lock:
            if day in self.cache:
                return self.cache[day]
            wait = self.last + self.pace - time.time()
            if self.last and wait > 0:
                scan.SLEEP(wait)
            self.last = time.time()
            self.requests += 1
            self.cache[day] = self.getter(day, key)
            return self.cache[day]

    def averages(self, days, key):
        """-> ({SYM: (average volume, sessions)}, {SYM: last close of days[-1]}, sessions read, error)."""
        total, closes, used, error = {}, {}, 0, ""
        for d in reversed(days):
            if self.stop:
                break
            try:
                doc = self.get(d, key)
                scan.parse_grouped(doc, d)   # the scanner's own shape and date checks
            except scan.ScanError as e:
                error = str(e)
                if not used:
                    break                    # the newest day failed: do not spend the other requests
                continue
            used += 1
            for b in doc.get("results") or []:
                s, v = b.get("T"), b.get("v")
                if s and v is not None:
                    a = total.setdefault(s, [0.0, 0])
                    a[0] += v
                    a[1] += 1
                if d == days[-1] and s and b.get("c"):
                    closes[s] = float(b["c"])
        need = max(1, used // 2)
        return {s: (t / n, n) for s, (t, n) in total.items() if n >= need}, closes, used, error


# ---------------------------------------------------------------- the market

def quote(meta):
    """Yahoo's batch meta -> the numbers used here. The change is Yahoo's own regular-session percent."""
    p, chg = meta.get("regularMarketPrice"), meta.get("regularMarketChangePercent")
    t = meta.get("regularMarketTime")
    if p is None or t is None or p <= 0:
        return None
    return {"p": float(p), "chg": None if chg is None else float(chg), "h": meta.get("regularMarketDayHigh"),
            "l": meta.get("regularMarketDayLow"), "v": meta.get("regularMarketVolume"), "t": int(t),
            "prev": None if chg is None or chg <= -100 else p / (1 + chg / 100.0),
            "name": meta.get("longName") or meta.get("shortName") or "", "cur": meta.get("currency"),
            "ex": meta.get("fullExchangeName"), "h52": meta.get("fiftyTwoWeekHigh"),
            "l52": meta.get("fiftyTwoWeekLow")}


def live_session(now_utc):
    """(session date the newest quotes belong to, share of it elapsed, open now)."""
    now = scan.to_eastern(now_utc)
    s = scan.session(now.date())
    if s and now.time() >= s[0]:
        mins = (datetime.datetime.combine(now.date(), min(now.time(), s[1]))
                - datetime.datetime.combine(now.date(), s[0])).total_seconds() / 60
        full = (s[1].hour - s[0].hour) * 60 + s[1].minute - s[0].minute
        return now.date(), max(0.01, min(1.0, mins / full)), now.time() < s[1]
    return scan.completed_sessions(now_utc, 1)[0], 1.0, False


def market_rows(data, day, elapsed, now_utc, averages, prev_closes):
    """{SYM: series} -> (rows, exclusions). A quote from another day is not today's market."""
    rows, out = [], {"no price": 0, "quote from an earlier session": 0, "change not verified": 0}
    for sym in sorted(data):
        q = quote(data[sym].get("meta") or {})
        if not q:
            out["no price"] += 1
            continue
        if scan.ts_to_eastern(q["t"]).date() != day:
            out["quote from an earlier session"] += 1
            continue
        closes = [c for d, c in scan.daily_closes(data[sym], now_utc) if d < day]
        chg, ref = q["chg"], prev_closes.get(sym) or (closes[-1] if closes else None)
        # Yahoo's previous close must match a second reading of it, or a split is being read as a move
        if chg is not None and (not ref or abs(q["prev"] / ref - 1) > 0.02):
            chg = None
            out["change not verified"] += 1
        sig = an.day_sigma(closes)
        avg = averages.get(sym)
        dv = q["p"] * q["v"] if q["v"] else None
        rv = an.relative_volume(q["v"], avg[0], elapsed) if avg else None
        pr = an.pressure(chg, sig, q["p"], q["h"], q["l"], None, rv)
        rows.append({"s": sym, "n": q["name"], "p": an.rnd(q["p"], 4 if q["p"] < 1 else 2), "chg": an.rnd(chg),
                     "v": q["v"], "dv": round(dv) if dv else None, "rv": an.rnd(rv),
                     "pr": pr["score"] if pr else None, "clv": an.rnd(an.close_location(q["p"], q["h"], q["l"])),
                     "z": an.rnd(abs(chg) / sig, 1) if chg is not None and sig else None, "t": q["t"],
                     "why": an.unusual(chg, sig, rv, dv)})
    return rows, out


def fetch_batches(symbols, rng, interval):
    """scan.fetch_spark in a few lanes."""
    size = scan.SPARK_MAX * 10
    chunks = [symbols[i:i + size] for i in range(0, len(symbols), size)]
    data, failed = {}, {}
    with concurrent.futures.ThreadPoolExecutor(LANES) as ex:
        for k, (d, f) in enumerate(ex.map(lambda c: scan.fetch_spark(c, rng, interval, scan.PAUSE), chunks)):
            data.update(d)
            failed.update(f)
            if len(chunks) > 5 and (k + 1) % 5 == 0:
                say("  %d of %d charts" % (len(data), len(symbols)))
    return data, failed


def sector_of(sym):
    """Yahoo's sector for one stock, or None. Only an exact symbol match counts."""
    doc = json.loads(scan.yahoo_get("/v1/finance/search?q=%s&quotesCount=3&newsCount=0"
                                    % urllib.parse.quote(scan.to_yahoo(sym))))
    for q in doc.get("quotes") or []:
        if q.get("symbol") == scan.to_yahoo(sym):
            return q.get("sectorDisp") or q.get("sector")
    return None


def look_up_sectors(symbols, known, limit=TREEMAP):
    """Known sectors are reused, the rest looked up. -> (map, how many were looked up)."""
    out = dict(known)
    todo = [s for s in symbols if s not in out][:limit]

    def one(s):
        try:
            x = sector_of(s)
        except (scan.ScanError, ValueError):
            x = None
        scan.SLEEP(scan.PAUSE)
        return s, x
    with concurrent.futures.ThreadPoolExecutor(LANES) as ex:
        for s, x in ex.map(one, todo):
            if x:
                out[s] = x
    return out, len(todo)


def strength(data, now_utc, day):
    """Index and sector funds: today, 5 and 20 sessions, from closes that are complete plus the live price."""
    out = []
    for etf, name in INDICES + SECTORS:
        s = data.get(etf)
        q = quote((s or {}).get("meta") or {})
        if not q or scan.ts_to_eastern(q["t"]).date() != day:
            out.append({"s": etf, "n": name, "p": None, "d1": None, "d5": None, "d20": None, "t": None})
            continue
        c = [x for d, x in scan.daily_closes(s, now_utc) if d < day]
        out.append({"s": etf, "n": name, "p": an.rnd(q["p"]), "d1": an.rnd(q["chg"]),
                    "d5": an.rnd(an.pct(q["p"], c[-5])) if len(c) >= 5 else None,
                    "d20": an.rnd(an.pct(q["p"], c[-20])) if len(c) >= 20 else None, "t": q["t"],
                    "line": [an.rnd(x) for x in c[-30:]] + [an.rnd(q["p"])]})
    return out


def sector_flow(rows, sectors):
    """Dollars traded per sector, split by direction and by the close-location proxy."""
    out = {}
    for r in rows:
        x = out.setdefault(sectors.get(r["s"]) or "Unclassified",
                           {"up": 0, "down": 0, "flat": 0, "buy": 0, "sell": 0, "n": 0, "adv": 0, "dec": 0})
        if not r["dv"] or r["chg"] is None:
            continue
        x["n"] += 1
        x["adv"] += r["chg"] > 0
        x["dec"] += r["chg"] < 0
        x["up" if r["chg"] > 0 else "down" if r["chg"] < 0 else "flat"] += r["dv"]
        if r["clv"] is not None:
            x["buy"] += r["dv"] * (r["clv"] + 1) / 2
            x["sell"] += r["dv"] * (1 - r["clv"]) / 2
    return [dict({"sector": k}, **{a: round(b) for a, b in v.items()})
            for k, v in sorted(out.items(), key=lambda kv: -(kv[1]["up"] + kv[1]["down"]))]


def tape(symbols, day, now_utc, prev):
    """Percent move from the previous close every 15 minutes, for the intraday picture."""
    cut = scan.to_eastern(now_utc)
    data, _ = fetch_batches(symbols, "1d", "5m")
    lines, newest = [], None
    for s in symbols:
        if s not in data or not prev.get(s):
            continue
        bars = scan.session_bars(data[s], day, cut)
        by = {b["start"]: b["c"] for b in bars}
        if len(bars) < 3:
            continue
        pts = []
        for k in range(2, 78, 3):   # the bar that closes on each quarter hour
            t = scan.slot(day, k)
            if t > bars[-1]["start"]:
                break
            pts.append(an.rnd(an.pct(by[t], prev[s])) if t in by else None)
        newest = max(newest or bars[-1]["start"], bars[-1]["start"])
        lines.append({"s": s, "y": pts})
    return lines, newest


# ---------------------------------------------------------------- one stock in depth

def chart_doc(sym, rng, interval, events=False):
    path = scan.chart_path(sym, rng, interval) if not sym.endswith(".TO") else \
        "/v8/finance/chart/%s?range=%s&interval=%s" % (sym, rng, interval)
    doc = json.loads(scan.yahoo_get(path + ("&events=div%2Csplits" if events else "")))
    res = (doc.get("chart") or {}).get("result")
    if not res:
        raise scan.ScanError("no data for %s" % sym)
    return res[0]


def bars_of(res, daily=True):
    s = scan.series_from_result(res)
    out = []
    for i, t in enumerate(s["t"]):
        row = [s[k][i] if s[k] else None for k in "ohlc"]
        if None in row:
            continue
        et = scan.ts_to_eastern(t)
        out.append({"d": et.date(), "start": et, "o": row[0], "h": row[1], "l": row[2], "c": row[3],
                    "v": (s["v"][i] or 0) if s["v"] else 0})
    if daily:   # a late duplicate of today's bar (the live tick) wins
        out = [b for i, b in enumerate(out) if i + 1 == len(out) or out[i + 1]["d"] != b["d"]]
    return out


def stock_detail(sym, now_utc, daily_res, intra_res, flags=()):
    """Everything the page shows for one stock. Pure: feed it Yahoo's two chart answers."""
    day, elapsed, is_open = live_session(now_utc)
    q = quote(daily_res.get("meta") or {})
    if not q:
        raise scan.ScanError("no price for %s" % sym)
    canada = sym.endswith(".TO")
    notes, nd = [], 4 if q["p"] < 1 else 2
    bars = bars_of(daily_res)
    qday = scan.ts_to_eastern(q["t"]).date()
    fresh = qday == day
    if not fresh:
        notes.append("the last quote is from %s, not the current session" % qday.isoformat())
    done = [b for b in bars if b["d"] < day or (b["d"] == day and not is_open)]
    closes = [b["c"] for b in done]
    if canada:
        notes.append("Toronto listing, prices in %s; the TSX holiday calendar is not checked" % (q["cur"] or "CAD"))
    else:
        have = {b["d"] for b in done}
        gaps = [d.isoformat() for d in scan.completed_sessions(now_utc, scan.SETUP_SESSIONS) if d not in have]
        if gaps:
            notes.append("Yahoo has no close for %s: indicators and levels are withheld" % ", ".join(gaps))
            closes = []
    if any(max(a / b, b / a) >= scan.SPLIT_JUMP for a, b in zip(closes[-60:], closes[-59:]) if a > 0 and b > 0):
        notes.append("a one-day jump of %gx or more in the last 60 closes: news, or a split not adjusted yet"
                     % scan.SPLIT_JUMP)
    allc = [b["c"] for b in bars]
    e20, e50 = an.ema(allc, 20), an.ema(allc, 50)
    rs, (mac, sig) = an.rsi_series(allc), an.macd(allc)
    full = done[-len(closes):] if closes else []
    a = an.atr([b["h"] for b in full], [b["l"] for b in full], closes)
    last20 = [b["v"] for b in done if b["d"] < day][-20:]
    avg = an.mean(last20) if len(last20) == 20 else None
    rv = an.relative_volume(q["v"], avg, elapsed) if fresh else None
    prior = [b["c"] for b in bars if b["d"] < day]
    sg = an.day_sigma(prior)
    chg = q["chg"] if fresh else None
    if chg is not None and prior and abs(q["prev"] / prior[-1] - 1) > 0.02:
        notes.append("Yahoo's previous close does not match its own chart: the daily change is withheld")
        chg = None
    mins = [b for b in bars_of(intra_res, False)] if intra_res else []
    cut = scan.to_eastern(now_utc)
    mins = [b for b in mins if b["d"] == day and scan.OPEN <= b["start"].time() < scan.CLOSE and
            b["start"].minute % 5 == 0 and not b["start"].second and
            b["start"] + datetime.timedelta(minutes=5) <= cut]
    vw = an.vwap_series([b["h"] for b in mins], [b["l"] for b in mins], [b["c"] for b in mins],
                        [b["v"] for b in mins])
    v_last = vw[-1] if vw else None
    sup, res = an.levels([b["h"] for b in full[-126:]], [b["l"] for b in full[-126:]], closes[-1], a) if closes else ([], [])
    ce20, ce50, ce200 = an.ema(closes, 20), an.ema(closes, 50), an.ema(closes, 200)
    cm, cs = an.macd(closes)
    splits = [{"date": scan.ts_to_eastern(int(k)).date().isoformat(), "ratio": v.get("splitRatio")}
              for k, v in sorted(((daily_res.get("events") or {}).get("splits") or {}).items())]
    dv = q["p"] * q["v"] if q["v"] else None
    ship = bars[-DAILY_BARS:]
    k0 = len(bars) - len(ship)

    def lastof(x):
        return x[-1] if x else None
    pr = an.pressure(chg, sg, q["p"], q["h"], q["l"], v_last, rv) if fresh else None
    crossed = None
    if fresh and sup and q["p"] < sup[0]["price"]:
        crossed = "below support %s" % sup[0]["price"]
    elif fresh and res and q["p"] > res[0]["price"]:
        crossed = "above resistance %s" % res[0]["price"]
    return {
        "s": sym, "n": q["name"], "ex": q["ex"], "cur": q["cur"], "p": an.rnd(q["p"], nd), "t": ts_iso(q["t"]),
        "fresh": fresh, "prev": an.rnd(q["prev"], nd), "chg": an.rnd(chg), "h": an.rnd(q["h"], nd), "l": an.rnd(q["l"], nd),
        "v": q["v"], "dv": round(dv) if dv else None, "avg20": round(avg) if avg else None, "rv": an.rnd(rv),
        "h52": an.rnd(q["h52"], nd), "l52": an.rnd(q["l52"], nd), "pressure": pr, "vwap": an.rnd(v_last, nd),
        "trend": an.trend(closes, lastof(ce20), lastof(ce50), lastof(ce200)),
        "ema20": an.rnd(lastof(ce20), nd), "ema50": an.rnd(lastof(ce50), nd), "ema200": an.rnd(lastof(ce200), nd),
        "rsi": an.rnd(scan.rsi(closes), 1), "macd": an.rnd(lastof(cm), 3), "macd_signal": an.rnd(lastof(cs), 3),
        "atr": an.rnd(a, nd + 1), "indicators_as_of": full[-1]["d"].isoformat() if full else None,
        "support": sup, "resistance": res, "crossed": crossed,
        "swing": an.swing_scenarios(closes[-1], a, sup, res) if closes else None,
        "risk": an.risk_view(q["p"], a, q["h52"], dv / elapsed if dv and fresh else None, list(flags)),
        "splits": splits, "notes": notes,
        "daily": {"t": [b["d"].isoformat() for b in ship], "o": [an.rnd(b["o"], nd) for b in ship],
                  "h": [an.rnd(b["h"], nd) for b in ship], "l": [an.rnd(b["l"], nd) for b in ship],
                  "c": [an.rnd(b["c"], nd) for b in ship], "v": [b["v"] for b in ship],
                  "e20": [an.rnd(x, nd) for x in e20[k0:]], "e50": [an.rnd(x, nd) for x in e50[k0:]],
                  "rsi": [an.rnd(x, 1) for x in rs[k0:]], "macd": [an.rnd(x, 3) for x in mac[k0:]],
                  "sig": [an.rnd(x, 3) for x in sig[k0:]],
                  "live": bool(ship and is_open and ship[-1]["d"] == day)},
        "intraday": {"day": day.isoformat(), "t": [b["start"].strftime("%H:%M") for b in mins],
                     "o": [an.rnd(b["o"], nd) for b in mins], "h": [an.rnd(b["h"], nd) for b in mins],
                     "l": [an.rnd(b["l"], nd) for b in mins], "c": [an.rnd(b["c"], nd) for b in mins],
                     "v": [b["v"] for b in mins], "vw": [an.rnd(x, nd) for x in vw]} if mins else None,
    }


def details(symbols, now_utc, flags):
    """-> ({SYM: detail}, {SYM: error}). Two Yahoo requests a stock, a few stocks at a time."""
    def one(s):
        try:
            d = chart_doc(s, "1y", "1d", True)
            scan.SLEEP(scan.PAUSE)
            try:
                m = chart_doc(s, "1d", "5m")
            except (scan.ScanError, ValueError):
                m = None
            scan.SLEEP(scan.PAUSE)
            return s, stock_detail(s, now_utc, d, m, flags.get(s, ())), None
        except (scan.ScanError, ValueError, KeyError, TypeError) as e:
            return s, None, str(e)
    good, bad = {}, {}
    with concurrent.futures.ThreadPoolExecutor(LANES) as ex:
        for s, d, e in ex.map(one, symbols):
            if d:
                good[s] = d
            else:
                bad[s] = e
    return good, bad


# ---------------------------------------------------------------- research: news, filings, earnings, Congress

def research(sk, tickers):
    out = {"news": [], "facts": {}, "congress": [], "errors": []}
    us = [SEC_TWIN.get(s, s) for s in tickers]

    def news():
        doc = sk.run("trader-news", "news.py", ["--tickers"] + us + [
            "--all", "--hours", "72", "--json", "--dry-run", "--no-moves", "--max-docs", "12",
            "--state", sk.path("news-state.json")])
        if not doc:
            return
        for it in doc.get("items") or []:
            out["news"].append({
                "tk": it.get("ticker"), "title": (it.get("title") or "")[:240], "t": it.get("time"),
                "link": it.get("link") if str(it.get("link") or "").startswith("https://") else None,
                "kind": it.get("kind"), "src": it.get("publisher") or it.get("source"),
                "fact": (it.get("evidence") or {}).get("status") == "verified",
                "note": (it.get("evidence") or {}).get("note"),
                "tags": (it.get("interpretation") or {}).get("tags") or [],
                "imp": bool((it.get("interpretation") or {}).get("important"))})
        out["news"].sort(key=lambda x: x["t"] or "", reverse=True)
        total, seen, keep = len(out["news"]), {}, []
        for x in out["news"]:
            seen[x["tk"]] = seen.get(x["tk"], 0) + (not x["fact"])
            if x["fact"] or seen[x["tk"]] <= NEWS_EACH:
                keep.append(x)
        out["news"], out["news_total"] = keep, total
        notes = [str(e) for e in doc.get("notes") or []]   # some only say that a long list was cut short
        errs = [e[:200] for e in notes if "not listed" not in e and "were listed but" not in e]
        out["sec_read"] = not any("SEC filings skipped" in e or "SEC ticker list" in e for e in notes)
        out["errors"] += errs
        sk.done("trader-news", "%d items in 72 hours on %d tickers, %d verified filings or halts" % (
            total, len(us), sum(x["fact"] for x in out["news"])), None, errs[0] if errs else None)

    def facts():
        doc = sk.run("trader-analyst", "facts.py", us + ["--quarters", "5", "--json"])
        if not doc:
            return
        for r in doc.get("list") or []:
            x = r.get("result") or {}
            f = r.get("filings") or {}
            rows = [{k: q.get(k) for k in ("fiscal", "end", "revenue", "net_income", "eps_diluted", "gross_margin",
                                           "operating_margin", "net_margin", "revenue_yoy", "derived")}
                    for q in x.get("rows") or []]
            out["facts"][r.get("ticker")] = {"entity": x.get("entity"), "rows": rows, "ttm": x.get("ttm"),
                                             "changes": r.get("changes") or [],
                                             "report": f.get("report"), "earnings": f.get("earnings_8k")}
        miss = [s for s in us if s not in out["facts"]]
        note = doc["_stderr"] or ("no XBRL quarters for " + ", ".join(miss) if miss else "")
        sk.done("trader-analyst", "filed results for %d of %d companies" % (len(out["facts"]), len(us)), None,
                note[:300] if miss else None)

    def congress():
        since = (scan.to_eastern(scan.parse_now(None)).date() - datetime.timedelta(days=14)).isoformat()
        doc = sk.run("trader-pelosi", "ptr.py", ["new", "--since", since, "--read", "--json", "--dry-run", "--state",
                                                 sk.path("pelosi-state.json"), "--pdf-dir", sk.path("ptr")])
        if not doc:
            return
        reports, total = doc.get("reports") or [], 0
        for r in reports:
            rep, f = r.get("report") or {}, r.get("filing") or {}
            for t in rep.get("rows") or []:
                total += 1
                if t.get("ticker") in us or t.get("ticker") in dict(INDICES):
                    out["congress"].append({
                        "who": f.get("name"), "district": f.get("district"), "filed": f.get("filed"),
                        "url": f.get("url"), "tk": t.get("ticker"), "type": t.get("type_name"), "date": t.get("date"),
                        "amount": t.get("amount"), "owner": t.get("owner_name"), "days": t.get("days_to_disclose")})
        mine = len(out["congress"])
        out["congress_total"] = mine
        out["congress"] = sorted(out["congress"], key=lambda x: (x["filed"] or "", x["date"] or ""),
                                 reverse=True)[:CONGRESS_ROWS]
        unread = len([r for r in reports if not (r.get("report") or {}).get("rows")])
        sk.done("trader-pelosi", "%d House filings since %s, %d trades read, %d in your names" % (
            len(doc.get("new") or []), since, total, mine), None,
            "%d filings could not be turned into rows (often scans)" % unread if unread else None)
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        for f in [ex.submit(x) for x in (news, facts, congress)]:
            f.result()
    return out


def risk_flags(news):
    """Risk notes from verified items only: halts and filings tagged as dilution, default or delisting."""
    out = {}
    back = {v: k for k, v in SEC_TWIN.items()}
    for it in news:
        if not it["fact"]:
            continue
        for tag in it["tags"]:
            if re.search(r"halt|dilut|offering|default|going|delist|bankrupt|restat|^risk$", str(tag)):
                s = back.get(it["tk"], it["tk"])
                note = "%s in the last 72 hours" % ("trading halt" if tag == "halt" else "SEC filing the news skill tagged as %s" % tag)
                if note not in out.setdefault(s, []):
                    out[s].append(note)
    return out


# ---------------------------------------------------------------- intraday setups through the skill chain

def setups(sk, now_utc, liquid, stocks):
    """scanner orb -> entry -> exit -> alerts quote -> budget -> risk -> time machine."""
    out = {"orb": None, "entries": [], "plans": []}
    et = scan.to_eastern(now_utc)
    if not scan.session(et.date()):
        for s in ("trader-entry", "trader-exit", "trader-timemachine", "trader-budget", "trader-risk"):
            sk.skip(s, "the market is closed today: no intraday setup can exist")
        return out
    if et.time() < datetime.time(9, 50):
        for s in ("trader-entry", "trader-exit", "trader-timemachine", "trader-budget", "trader-risk"):
            sk.skip(s, "before 9:50 AM ET the opening range is not complete")
        return out
    names = [s for s in HOLDINGS + WATCH if not s.endswith(".TO")]
    if liquid:
        doc = sk.run("trader-scanner", "scan.py", ["orb", "--symbols", ",".join(liquid), "--json", "--no-write",
                                                   "--max-confirm", "60"])
        if doc:
            hits = doc.get("hits") or []
            out["orb"] = {"as_of": doc.get("as_of"), "scanned": doc.get("scanned"), "error": doc.get("error"),
                          "unconfirmed": doc.get("unconfirmed"), "hits": hits[:40], "total": len(hits)}
            order = {s: i for i, s in enumerate(liquid)}
            names += [h["symbol"] for h in sorted(hits, key=lambda h: order.get(h["symbol"], 9999))
                      if h["symbol"] not in names][:6]

    def entry(s):
        return s, sk.run("trader-entry", "entry.py", ["check", s, "--json", "--write", sk.path("entry-%s.json" % s)])
    with concurrent.futures.ThreadPoolExecutor(LANES) as ex:
        got = list(ex.map(entry, names))
    for s, e in got:
        if e:
            out["entries"].append({"s": s, "status": e.get("status"), "reason": e.get("reason"),
                                   "level": e.get("level"), "trigger": e.get("trigger"), "as_of": e.get("data_time")})
    hot = [e for e in out["entries"] if e["status"] == "triggered"]
    sk.done("trader-entry", "%d names checked, %d closed above their opening range" % (len(out["entries"]), len(hot)))
    if not hot:
        for s in ("trader-exit", "trader-timemachine", "trader-budget", "trader-risk"):
            sk.skip(s, "no opening-range trigger to plan")
        return out
    with concurrent.futures.ThreadPoolExecutor(LANES) as ex:
        out["plans"] = [p for p in ex.map(lambda e: plan_one(sk, e, stocks, et), hot[:MAX_PLANS]) if p]
    ok = out["plans"]
    sims = [p for p in ok if p.get("sim")]
    if ok:
        sk.done("trader-exit", "%d hypothetical plans (opening-range midpoint stop, 2R target)" % len(ok))
    if sims:
        sk.done("trader-timemachine", "%d setups replayed, 10,000 paths each" % len(sims))
    sized = [p for p in ok if p.get("size")]
    if sized:
        sk.done("trader-budget", "%d hypothetical sizes from the example limits in trader/config.json" % len(sized))
    judged = [p for p in ok if p.get("risk")]
    if judged:
        sk.done("trader-risk", "%d checked: %d pass, %d blocked" % (
            len(judged), sum(p["risk"]["verdict"] == "PASS" for p in judged),
            sum(p["risk"]["verdict"] != "PASS" for p in judged)))
    return out


def plan_one(sk, e, stocks, et):
    s = e["s"]
    f = {k: sk.path("%s-%s.json" % (k, s)) for k in ("entry", "plan", "prices", "orders")}
    plan = sk.run("trader-exit", "exit.py", ["plan", "--from", f["entry"], "--write", f["plan"], "--json"])
    if not plan or not plan.get("stop"):
        return None
    out = {"s": s, "entry": plan["entry"], "entry_time": plan.get("entry_time"), "stop": plan["stop"],
           "target": plan["target"], "rr": plan.get("reward_risk"), "flat_by": plan.get("flat_by"),
           "stop_label": plan.get("stop_label"), "target_label": plan.get("target_label"),
           "warnings": plan.get("warnings") or [], "state": None, "size": None, "risk": None, "sim": None}
    try:
        day = et.date()
        bars = scan.session_bars(scan.parse_chart(scan.yahoo_get(scan.chart_path(s, "1d", "5m")), s), day, et)
        at = next((i for i, b in enumerate(bars) if b["start"].strftime("%H:%M") == e["trigger"]["bar_start"]), None)
        if at is not None:
            what, when = an.first_touch(bars, at, plan["stop"], plan["target"])
            out["state"] = {"what": what, "at": when.strftime("%H:%M") if when else None}
    except scan.ScanError:
        pass
    sim = sk.run("trader-timemachine", "timemachine.py", ["run", "--plan", f["plan"], "--json"])
    mc = (sim or {}).get("mc") or {}
    if mc.get("replays") == 10000:
        h = sim.get("history") or {}
        out["sim"] = {k: mc.get(k) for k in ("replays", "seed", "p_target", "p_stop", "p_neither", "avg_R", "until",
                                             "median_close", "p5_close", "p95_close", "pool_sessions", "pool_from",
                                             "pool_to", "bands", "band_times")}
        out["sim"].update(verdict=sim.get("verdict"), created_at=sim.get("created_at"),
                          history={k: h.get(k) for k in ("sessions", "triggered", "target", "stop", "close", "avg_R")})
    t0 = time.time()   # alerts.py quote has no JSON mode: it writes the price file the next two tools read
    p = subprocess.run([sys.executable, os.path.join(ROOT, "trader-alerts", "alerts.py"), "quote", s, "--write",
                        f["prices"]], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    ok = p.returncode == 0 and os.path.exists(f["prices"])
    sk.done("trader-alerts", "", time.time() - t0, None if ok else "no quote for %s" % s)
    if not ok:
        return out
    size = sk.run("trader-budget", "size.py", ["--plan", f["plan"], "--prices", f["prices"], "--write", f["orders"],
                                               "--json", "--portfolio", sk.path("none.json")])
    z = (size or {}).get("sizing") or {}
    if z:
        out["size"] = {k: z.get(k) for k in ("qty", "cost", "max_loss", "bound_by", "refusal", "budget")}
    if os.path.exists(f["orders"]):
        chk = sk.run("trader-risk", "check.py", ["--orders", f["orders"], "--prices", f["prices"], "--no-write",
                                                 "--json", "--portfolio", sk.path("none.json"),
                                                 "--state", sk.path("none.json")])
        r = ((chk or {}).get("results") or [None])[0]
        if r:
            out["risk"] = {"verdict": r.get("verdict"), "reasons": r.get("reasons") or [],
                           "warnings": r.get("warnings") or []}
    return out


def alerts(sk, stocks):
    """Price conditions at yesterday's nearest support and resistance, checked by trader-alerts."""
    rules = []
    for s, d in stocks.items():
        if s.endswith(".TO"):
            continue
        if d["support"]:
            rules.append({"id": s.lower() + "-support", "symbol": s, "type": "below", "price": d["support"][0]["price"]})
        if d["resistance"]:
            rules.append({"id": s.lower() + "-resistance", "symbol": s, "type": "above",
                          "price": d["resistance"][0]["price"]})
    if not rules:
        sk.skip("trader-alerts", "no support or resistance levels to watch")
        return []
    path = sk.path("rules.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"rules": rules}, fh)
    doc = sk.run("trader-alerts", "alerts.py", ["check", "--rules", path, "--state", sk.path("alerts-state.json"),
                                                "--no-write", "--json"])
    if not doc:
        return []
    rings = [{"id": r.get("id"), "s": r.get("symbol"), "msg": r.get("message")} for r in doc.get("rings") or []]
    sk.done("trader-alerts", "%d level conditions checked, %d hit" % (len(rules), len(rings)), None,
            str(doc["errors"][0])[:200] if doc.get("errors") else None)
    return rings


# ---------------------------------------------------------------- the build

def read_live(path):
    """The page's stored sections, as publish.py reads them. {} when there are none yet."""
    if not path:
        return {}
    import publish
    return publish.read_live(path)


def section(name, payload, data_as_of, source, profile, day):
    return dict({"section": name, "data_as_of": data_as_of, "generated_at": iso(scan.parse_now(None)), "source": source,
                 "profile": profile, "session": day.isoformat()}, **payload)


def parse_tickers(text):
    """"AAPL, ry.to" -> ["AAPL", "RY.TO"]. US tickers, and Toronto ones ending in .TO."""
    out = []
    for t in re.split(r"[,\s]+", (text or "").upper()):
        if not t or t in out:
            continue
        if not re.match(r"^[A-Z]{1,5}(\.[A-Z])?$|^[A-Z]{1,6}(-[A-Z]{1,2})?\.TO$", t):
            raise scan.ScanError("%s is not a US ticker or a Toronto one ending in .TO" % t)
        out.append(t)
    return out


def set_tickers(a, live):
    """Fill HOLDINGS and WATCH from the command line, else from the page's stored lists."""
    def stored(name):
        return parse_tickers(" ".join(((live.get(name) or {}).get("data") or {}).get("order") or []))
    HOLDINGS[:] = parse_tickers(a.holdings) if a.holdings else stored("holdings")
    WATCH[:] = [s for s in (parse_tickers(a.watch) if a.watch else stored("watchlist")) if s not in HOLDINGS]
    if not HOLDINGS:
        raise scan.ScanError("no holdings: pass --live FILE (the page's stored sections) or --holdings")


def pick_profile(now_utc):
    et = scan.to_eastern(now_utc)
    s = scan.session(et.date())
    if not s:
        return "full"
    return "premarket" if et.time() < s[0] else "intraday" if et.time() < s[1] else "close"


def build(a):
    now = scan.parse_now(None)
    t0 = time.time()
    profile = a.profile or pick_profile(now)
    want = PROFILES[profile]
    day, elapsed, is_open = live_session(now)
    live = read_live(a.live)          # before the old output goes: the file may sit next to it
    set_tickers(a, live)
    if os.path.isdir(a.out):
        if os.listdir(a.out) and not os.path.isdir(os.path.join(a.out, "work")):
            raise scan.ScanError("%s holds files this tool did not make: give another --out" % a.out)
        shutil.rmtree(a.out)
    work = os.path.join(a.out, "work")
    os.makedirs(work)
    sk, problems, docs = Skills(work), {}, {}
    known = ((live.get("sectors") or {}).get("data") or {}).get("map") or {}
    say("Profile %s, session %s, %s." % (profile, day, "open" if is_open else "closed"))
    pool = concurrent.futures.ThreadPoolExecutor(4)

    res_job = pool.submit(research, sk, HOLDINGS + WATCH) if "research" in want else None
    for s in ("trader-news", "trader-analyst", "trader-pelosi"):
        if not res_job:
            sk.skip(s, "the %s refresh does not include research" % profile)

    massive = Massive()
    rows, prev, hits, liquid, m_job, u_job = [], {}, [], [], None, None
    key = os.environ.get(scan.MASSIVE_KEY, "").strip()
    if "market" in want:
        back = [d for d in scan.completed_sessions(now, AVG_SESSIONS + 1) if d < day][-AVG_SESSIONS:]
        m_job = pool.submit(massive.averages, back, key) if key else None
        u_job = pool.submit(universe, sk, a)

    def stocks_part():
        flags = risk_flags(res_job.result()["news"]) if res_job else \
            risk_flags((((live.get("research") or {}).get("data")) or {}).get("news") or [])
        return details(HOLDINGS + WATCH + [s for s, _ in INDICES], now, flags)
    s_job = pool.submit(stocks_part)

    if u_job:
        try:
            names, counts = u_job.result()
            if a.limit:
                names = names[:a.limit]
            etfs = [s for s, _ in INDICES + SECTORS]
            say("Reading %d charts from Yahoo..." % len(names))
            data, failed = fetch_batches(names + etfs, "3mo", "1d")
            say("Charts read in %d seconds. Waiting for Massive's %d sessions..." % (time.time() - t0, AVG_SESSIONS))
            avg, closes, used, m_err = m_job.result() if m_job else ({}, {}, 0, "%s is not set" % scan.MASSIVE_KEY)
            stocks_only = {s: data[s] for s in names if s in data}
            rows, out = market_rows(stocks_only, day, elapsed, now, avg, closes)
            good = [r for r in rows if r["chg"] is not None]
            cover = len(rows) / float(len(names)) if names else 0
            if cover < MIN_COVERAGE:
                raise scan.ScanError("only %d of %d stocks have a quote from %s" % (len(rows), len(names), day))
            hits = daily_scan(sk, stocks_only, names, now, massive)
            prev = {s: quote(data[s]["meta"])["prev"] for s in [r["s"] for r in good]}
            by_dollars = sorted((r for r in rows if r["dv"]), key=lambda r: -r["dv"])
            liquid = [r["s"] for r in by_dollars if r["p"] >= 5][:300]
            sectors, looked = look_up_sectors([r["s"] for r in by_dollars[:TREEMAP]] +
                                              [s for s in HOLDINGS + WATCH], known)
            lead = an.leaders(rows)
            named = {s for v in lead.values() if isinstance(v, list) for s in v}
            when = ts_iso(max(r["t"] for r in rows))
            cols = ["s", "p", "chg", "v", "dv", "rv", "pr", "z"]
            table = [r for r in by_dollars][:SCREENER]
            strength_rows = strength(data, now, day)
            docs["market"] = section("market", {
                "coverage": {"listed_rows": counts.get("rows"), "universe": len(names), "fetched": len(stocks_only),
                             "used": len(rows), "with_change": len(good), "limit": a.limit or None,
                             "not_common_stock": {k: v for k, v in counts.items() if k not in ("keep", "rows")},
                             "excluded": dict(out, **{"no answer from Yahoo": len(names) - len(stocks_only)})},
                "averages": {"sessions": used, "asked": AVG_SESSIONS, "requests": massive.requests, "error": m_err,
                             "stocks": len(avg)},
                "elapsed": an.rnd(elapsed, 3), "open": is_open, "breadth": an.breadth(rows),
                "indices": strength_rows[:len(INDICES)], "sectors": strength_rows[len(INDICES):],
                "flow": sector_flow(by_dollars[:TREEMAP], sectors), "flow_stocks": min(TREEMAP, len(by_dollars)),
                "leaders": lead, "rows": {r["s"]: {k: r[k] for k in ("n", "p", "chg", "v", "dv", "rv", "pr", "why")}
                                          for r in rows if r["s"] in named},
                "map": [[r["s"], r["dv"], r["chg"], r["pr"], r["rv"], r["p"]] for r in by_dollars[:TREEMAP]],
                "calendar": {"holidays": scan.NYSE_HOLIDAYS, "early": scan.NYSE_EARLY_CLOSE},
            }, when, "Yahoo Finance; average volume from Massive" if used else "Yahoo Finance", profile, day)
            docs["screener"] = section("screener", {
                "cols": cols, "total": len(rows), "rows": [[r[c] for c in cols] for r in table]},
                when, docs["market"]["source"], profile, day)
            docs["sectors"] = section("sectors", {"map": sectors, "looked_up": looked}, iso(now),
                                      "Yahoo Finance", profile, day)
        except scan.ScanError as e:
            problems["market"] = str(e)
            massive.stop = True
            sk.done("trader-scanner", "", None, str(e))
    else:
        sk.skip("trader-scanner", "the %s refresh does not scan the market" % profile)

    if "tape" in want and rows:
        pick = [r["s"] for r in sorted((r for r in rows if r["dv"] and r["chg"] is not None),
                                       key=lambda r: -r["dv"])][:TAPE]
        pick += [s for s in HOLDINGS + WATCH if s in prev and s not in pick]
        lines, newest = tape(pick, day, now, prev)
        if len(lines) >= len(pick) * MIN_COVERAGE:
            end = newest + datetime.timedelta(minutes=5)
            docs["tape"] = section("tape", {"lines": lines}, iso(scan.eastern_to_utc(end)),
                                   "Yahoo Finance 5-minute closes", profile, day)
        else:
            problems["tape"] = "only %d of %d intraday charts came back" % (len(lines), len(pick))

    stocks, bad = s_job.result()
    for name, syms in (("holdings", HOLDINGS), ("watchlist", WATCH), ("indexes", [s for s, _ in INDICES])):
        part = {s: stocks[s] for s in syms if s in stocks}
        miss = {s: bad[s] for s in syms if s in bad}
        if part:
            docs[name] = section(name, {"order": syms, "stocks": part, "missing": miss},
                                 max(d["t"] for d in part.values()), "Yahoo Finance", profile, day)
        if miss:
            problems[name] = "no data for " + ", ".join(sorted(miss))

    mine = {s: stocks[s] for s in HOLDINGS + WATCH if s in stocks}
    plan = {"orb": None, "entries": [], "plans": []}
    if "setups" in want:
        say("Running the setup chain...")
        plan = setups(sk, now, liquid, stocks)
    else:
        for s in ("trader-entry", "trader-exit", "trader-timemachine", "trader-budget", "trader-risk"):
            sk.skip(s, "the %s refresh does not look for intraday setups" % profile)
    rings = alerts(sk, mine)
    if res_job:
        docs["research"] = section("research", res_job.result(), iso(now),
                                   "SEC EDGAR, Nasdaq Trader, Yahoo Finance headlines, House Clerk", profile, day)
        if not docs["research"]["news"] and not docs["research"]["facts"]:
            problems["research"] = "no news and no filings came back"
            del docs["research"]
        else:
            gaps = [] if docs["research"].get("sec_read") else ["SEC filings were not read"]
            if sk.log["trader-analyst"]["status"] == "error":
                gaps.append("trader-analyst failed: %s" % sk.log["trader-analyst"]["errors"][-1][:160])
            if gaps:
                problems["research"] = "; ".join(gaps)
    if "setups" in want:   # its own section, so a portfolio refresh does not wipe the day's setups
        docs["setups"] = section("setups", {"daily_hits": hits or None, "setups": plan}, iso(now),
                                 "trader-scanner, entry, exit, timemachine, budget and risk", profile, day)
    docs["skills"] = section("skills", {"skills": [sk.log[s] for s in SKILLS], "alerts": rings}, iso(now),
                             "the 11 project skills", profile, day)
    for name, d in docs.items():
        with open(os.path.join(a.out, name + ".json"), "w", encoding="utf-8") as fh:
            json.dump(d, fh, separators=(",", ":"), ensure_ascii=False)
    summary = {"profile": profile, "started_at": iso(now), "seconds": round(time.time() - t0), "problems": problems,
               "sections": sorted(docs)}
    with open(os.path.join(a.out, "_summary.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=1)
    pool.shutdown()
    return summary, docs, sk


def universe(sk, a):
    path = sk.path("universe.txt")
    for wait in (0, 5, 15):   # nasdaqtrader.com now and then answers with a web page instead of the file
        if wait:
            scan.SLEEP(wait)
        doc = sk.run("trader-scanner", "scan.py", ["universe", "--json", "--out", path])
        if doc:
            break
    else:
        raise scan.ScanError("the stock list could not be read: %s" % (sk.log["trader-scanner"]["errors"] or ["?"])[-1])
    return scan.symbols_from_file(path), dict(doc.get("dropped") or {}, rows=doc.get("rows"), keep=doc.get("count"))


def daily_scan(sk, data, names, now, massive):
    """The scanner's daily setups on the charts already read, with its own Massive backup and checks."""
    stale = []
    hits, counts, last = scan.scan_daily(data, names, now, 5.0, 1000000, stale)
    note = ""
    if stale:
        keep = scan.massive_get
        scan.massive_get = massive.get
        try:
            filled, rep = scan.massive_backup(data, stale, counts["missing"], now)
        finally:
            scan.massive_get = keep
        if rep["filled"]:
            hits, counts, last = scan.scan_daily(filled, names, now, 5.0, 1000000)
        note = " " + " ".join(scan.backup_lines(rep))
    if not counts["scanned"]:
        sk.done("trader-scanner", "", None, scan.stale_line(counts) + note)
        return {"as_of": None, "hits": [], "counts": counts, "note": note.strip()}
    sk.done("trader-scanner", "%d liquid charts scanned on closes through %s, %d matched a setup" % (
        counts["scanned"], last.isoformat(), len(hits)))
    counts["split_suspects"] = counts["split_suspects"][:20]
    return {"as_of": last.isoformat(), "hits": hits[:60], "total": len(hits), "counts": counts, "note": note.strip()}


def publish_error():
    import publish
    return publish.PlanError


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the dashboard's data from the project's skills.")
    ap.add_argument("--profile", choices=sorted(PROFILES))
    ap.add_argument("--out", default=os.path.join(ROOT, "trader", "dashboard", "out"))
    ap.add_argument("--live", help="the page's stored sections, saved from its database (see publish.py)")
    ap.add_argument("--holdings", help="tickers you hold, comma separated (default: the page's stored list)")
    ap.add_argument("--watch", help="tickers you watch, comma separated (default: the page's stored list)")
    ap.add_argument("--limit", type=int, help="testing: only the first N stocks; such a build is never published")
    a = ap.parse_args(argv)
    try:
        summary, docs, sk = build(a)
    except (scan.ScanError, publish_error()) as e:
        print("build: %s" % e, file=sys.stderr)
        return 1
    print("Built %s in %d seconds: %s." % (summary["profile"], summary["seconds"], ", ".join(summary["sections"])))
    for k, v in summary["problems"].items():
        print("NOT BUILT or incomplete, %s: %s" % (k, v))
    for s in SKILLS:
        r = sk.log[s]
        print("  %-19s %-8s %s" % (s, r["status"], r["summary"] or r["reason"] or (r["errors"] or [""])[0]))
    return 0 if len(docs) > 1 else 1


if __name__ == "__main__":
    sys.exit(main())
