"""The dashboard: its arithmetic, what may be published, and what must never leave. Synthetic data only."""

import argparse
import datetime
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from _load import ROOT

DASH = os.path.join(ROOT, "dashboard")
sys.path.insert(0, DASH)
import analytics as an  # noqa: E402
import build  # noqa: E402
import publish  # noqa: E402

scan = build.scan
NOW = scan.parse_now("2026-12-29 12:45")      # a Tuesday, mid session
DAY = datetime.date(2026, 12, 29)


def ts(day, hh=9, mm=30):
    at = scan.eastern_to_utc(datetime.datetime.combine(day, datetime.time(hh, mm)))
    return int((at - datetime.datetime(1970, 1, 1)).total_seconds())


def sessions(n, last=DAY):
    out, d = [], last
    while len(out) < n:
        if scan.session(d):
            out.append(d)
        d -= datetime.timedelta(days=1)
    return out[::-1]


def daily(sym="AAA", n=250, price=100.0, chg=1.0, skip=(), cur="USD", events=None):
    """A made-up v8 daily chart: a slow wave, today's bar still moving."""
    days = [d for d in sessions(n) if d not in skip]
    c = [price * (1 + 0.05 * math.sin(i / 6.0)) for i in range(len(days))]
    c[-1] = c[-2] * (1 + chg / 100)
    q = {"close": c, "open": [x * 0.995 for x in c], "high": [x * 1.01 for x in c], "low": [x * 0.98 for x in c],
         "volume": [1000000 + 1000 * i for i in range(len(c))]}
    return {"meta": {"symbol": sym, "currency": cur, "regularMarketPrice": c[-1], "regularMarketChangePercent": chg,
                     "regularMarketTime": ts(DAY, 12, 44), "regularMarketDayHigh": c[-1] * 1.01,
                     "regularMarketDayLow": c[-1] * 0.98, "regularMarketVolume": 900000, "longName": sym + " Inc.",
                     "fullExchangeName": "Test", "fiftyTwoWeekHigh": price * 1.2, "fiftyTwoWeekLow": price * 0.8},
            "timestamp": [ts(d) for d in days], "indicators": {"quote": [q]}, "events": events or {}}


def five(n=39, price=100.0):
    t = [ts(DAY) + 300 * i for i in range(n)]
    c = [price + i * 0.1 for i in range(n)]
    return {"meta": {}, "timestamp": t, "indicators": {"quote": [{
        "close": c, "open": c, "high": [x + 0.2 for x in c], "low": [x - 0.2 for x in c], "volume": [1000] * n}]}}


def series(**kw):
    return scan.series_from_result(daily(**kw))


def doc(name="market", as_of="2026-12-29T17:00:00Z", **kw):
    return dict({"section": name, "data_as_of": as_of, "generated_at": "2026-12-29T17:05:00Z"}, **kw)


class Arithmetic(unittest.TestCase):
    def test_rsi_series_ends_where_the_scanner_does(self):
        c = [100 + 5 * math.sin(i / 3.0) + i * 0.1 for i in range(80)]
        s = an.rsi_series(c)
        self.assertAlmostEqual(s[-1], scan.rsi(c), 9)
        self.assertAlmostEqual(s[40], scan.rsi(c[:41]), 9)
        self.assertIsNone(s[13])

    def test_ema_and_macd_wait_for_enough_bars(self):
        self.assertEqual(an.ema([1, 2, 3, 4], 3), [None, None, 2.0, 3.0])
        self.assertEqual(an.ema([1, 2], 3), [None, None])
        line, sig = an.macd([float(i) for i in range(60)])
        self.assertIsNone(line[24])
        self.assertAlmostEqual(line[-1], 7.0, 6)        # a straight line: the averages sit 7 bars apart
        self.assertIsNone(sig[32])
        self.assertAlmostEqual(sig[-1], 7.0, 6)

    def test_vwap(self):
        self.assertEqual(an.vwap_series([2, 4], [2, 4], [2, 4], [1, 3]), [2.0, 3.5])
        self.assertEqual(an.vwap_series([2], [2], [2], [0]), [None])

    def test_atr_of_a_steady_range(self):
        self.assertAlmostEqual(an.atr([11.0] * 30, [9.0] * 30, [10.0] * 30), 2.0)
        self.assertIsNone(an.atr([1] * 5, [1] * 5, [1] * 5))

    def test_pressure_formula(self):
        p = an.pressure(2.0, 2.0, 11.0, 11.0, 9.0, None, 1.0)      # half the change part, top of the range
        want = 100 * (0.45 * 0.5 + 0.35 * 1.0) / 0.80
        self.assertEqual(p["score"], round(want))
        q = an.pressure(-2.0, 2.0, 9.0, 11.0, 9.0, None, 1.0)
        self.assertEqual(q["score"], -p["score"])

    def test_pressure_volume_factor_is_bounded(self):
        self.assertEqual(an.pressure(1, 2, 10.5, 11, 9, None, 100)["volume_factor"], 1.4)
        self.assertEqual(an.pressure(1, 2, 10.5, 11, 9, None, 0.01)["volume_factor"], 0.6)
        x = an.pressure(1, 2, 10.5, 11, 9)
        self.assertEqual((x["volume_factor"], x["rvol_known"]), (1.0, False))
        self.assertLessEqual(abs(an.pressure(50, 1, 11, 11, 9, 5, 100)["score"]), 100)

    def test_pressure_is_na_with_one_part(self):
        self.assertIsNone(an.pressure(2.0, 2.0, 10, 10, 10))       # no range, no VWAP
        self.assertIsNone(an.pressure(None, None, 10, 11, 9))

    def test_relative_volume_is_scaled_by_the_session(self):
        self.assertEqual(an.relative_volume(500, 1000, 0.5), 1.0)
        self.assertIsNone(an.relative_volume(500, None, 0.5))
        self.assertIsNone(an.relative_volume(None, 1000, 0.5))

    def test_unusual_needs_dollars(self):
        self.assertEqual(an.unusual(1, 2, 9, 1e6), [])
        self.assertEqual(len(an.unusual(9, 2, 9, 1e7)), 2)
        self.assertEqual(an.unusual(1, 2, 1, 1e9), [])

    def test_levels_are_split_around_the_price(self):
        h = [10, 11, 12, 15, 12, 11, 10, 11, 12, 15.1, 12, 11, 10, 9, 8]
        lo = [x - 1 for x in h]
        sup, res = an.levels(h, lo, 12, 1.0)
        self.assertEqual(res, [{"price": 15.05, "touches": 2}])
        self.assertTrue(all(z["price"] < 12 for z in sup))
        self.assertEqual(an.levels(h, lo, 12, None), ([], []))

    def test_swing_scenarios_carry_no_probability(self):
        s = an.swing_scenarios(100, 2.0, [{"price": 95, "touches": 1}], [{"price": 104, "touches": 2}])
        self.assertEqual(s["plan"]["stop_ref"], 101.0)
        self.assertEqual((s["plan"]["target1_ref"], s["plan"]["target2_ref"]), (107.0, 110.0))
        self.assertNotRegex(json.dumps(s), r"prob|odds|p_target")
        self.assertIsNone(an.swing_scenarios(100, None, [], []))
        self.assertIsNone(an.swing_scenarios(100, 2.0, [{"price": 95, "touches": 1}], [])["plan"])

    def test_first_touch_counts_the_stop_first(self):
        b = [{"start": i, "h": h, "l": lo} for i, (h, lo) in enumerate([(9, 1), (10.5, 9.5), (12, 8)])]
        self.assertEqual(an.first_touch(b, 0, 9, 11), ("stop", 2))
        self.assertEqual(an.first_touch(b[:2], 0, 9, 11), ("open", None))   # the entry bar itself is not looked at

    def test_breadth_and_leaders(self):
        rows = [{"s": "UP", "chg": 5.0, "p": 10, "dv": 2e6, "v": 2e5, "rv": 4, "clv": 1.0, "z": 1, "why": ["x"]},
                {"s": "DN", "chg": -3.0, "p": 10, "dv": 2e6, "v": 2e5, "rv": 1, "clv": -1.0, "z": 1, "why": []},
                {"s": "FLAT", "chg": 0.0, "p": 10, "dv": 0, "v": 0, "rv": None, "clv": None, "z": 0, "why": []},
                {"s": "PENNY", "chg": 900.0, "p": 0.03, "dv": 9e6, "v": 3e8, "rv": 9, "clv": 0, "z": 9, "why": ["x"]},
                {"s": "UNSURE", "chg": None, "p": 10, "dv": 5e6, "v": 5e5, "rv": 1, "clv": 0, "z": None, "why": []}]
        b = an.breadth(rows)
        self.assertEqual((b["advancing"], b["declining"], b["unchanged"], b["counted"]), (2, 1, 1, 4))
        self.assertEqual(b["est_buy_pct"], 50.0)
        top = an.leaders(rows)
        self.assertEqual(top["gainers"], ["UP"])           # the 3-cent stock is under the floor
        self.assertEqual(top["losers"], ["DN"])
        self.assertEqual(top["volume"][0], "PENNY")        # raw volume has no floor
        self.assertNotIn("UNSURE", top["gainers"] + top["losers"])


class Market(unittest.TestCase):
    def test_a_quote_from_another_day_is_left_out(self):
        good, old = series(sym="AAA"), series(sym="OLD")
        old["meta"]["regularMarketTime"] = ts(datetime.date(2026, 12, 28), 15, 59)
        rows, out = build.market_rows({"AAA": good, "OLD": old, "NIL": {"t": [], "c": [], "meta": {}}}, DAY, 0.5, NOW,
                                      {"AAA": (900000.0, 10)}, {})
        self.assertEqual([r["s"] for r in rows], ["AAA"])
        self.assertEqual(rows[0]["rv"], 2.0)
        self.assertEqual((out["quote from an earlier session"], out["no price"]), (1, 1))

    def test_a_change_that_looks_like_a_split_is_withheld(self):
        s = series()
        real = s["c"][-2]
        rows, out = build.market_rows({"AAA": s}, DAY, 0.5, NOW, {}, {"AAA": real / 10})
        self.assertIsNone(rows[0]["chg"])
        self.assertEqual(out["change not verified"], 1)
        self.assertIsNone(rows[0]["rv"])                   # no average volume: N/A, not a guess

    def test_live_session(self):
        self.assertEqual(build.live_session(NOW), (DAY, 0.5, True))
        self.assertEqual(build.live_session(scan.parse_now("2026-12-29 08:00")), (datetime.date(2026, 12, 28), 1.0, False))
        self.assertEqual(build.live_session(scan.parse_now("2026-12-29 20:00")), (DAY, 1.0, False))
        self.assertEqual(build.live_session(scan.parse_now("2026-12-26 12:00"))[0], datetime.date(2026, 12, 24))

    def test_massive_is_paced_cached_and_stops(self):
        waits, asked = [], []

        def answer(day, key):
            asked.append(day)
            if day == datetime.date(2026, 12, 22):
                raise scan.ScanError("Massive answered HTTP 403")
            return {"status": "OK", "adjusted": True, "results": [{"T": "AAA", "c": 5.0, "v": 100, "t": ts(day, 16) * 1000}]}
        m = build.Massive(answer, 12.6)
        days = [datetime.date(2026, 12, d) for d in (22, 23, 28)]
        with mock.patch.object(scan, "SLEEP", waits.append):
            avg, closes, used, err = m.averages(days, "k")
            m.get(days[-1], "k")
        self.assertEqual((avg["AAA"], closes["AAA"], used), ((100.0, 2), 5.0, 2))
        self.assertIn("403", err)
        self.assertEqual(len(asked), 3)                    # the repeat came from the cache
        self.assertTrue(waits and all(w > 12 for w in waits))   # under five a minute
        m2 = build.Massive(lambda d, k: (_ for _ in ()).throw(scan.ScanError("no")), 0)
        self.assertEqual(m2.averages(days, "k")[2], 0)
        self.assertEqual(m2.requests, 1)                   # the newest day failed: the rest are not spent

    def test_the_pace_respects_the_free_plan(self):
        self.assertGreater(build.MASSIVE_PACE * 5, 60)

    def test_sector_flow_adds_up(self):
        rows = [{"s": "A", "dv": 100, "chg": 1, "clv": 0.5}, {"s": "B", "dv": 50, "chg": -1, "clv": None}]
        f = build.sector_flow(rows, {"A": "Energy"})
        self.assertEqual([(x["sector"], x["up"], x["down"], x["buy"], x["sell"]) for x in f],
                         [("Energy", 100, 0, 75, 25), ("Unclassified", 0, 50, 0, 0)])


class Detail(unittest.TestCase):
    def test_a_full_detail(self):
        d = build.stock_detail("AAA", NOW, daily(), five())
        self.assertTrue(d["fresh"])
        self.assertEqual(d["indicators_as_of"], "2026-12-28")    # today's unfinished bar is not in the indicators
        self.assertTrue(d["daily"]["live"])
        self.assertEqual(len(d["daily"]["t"]), build.DAILY_BARS)
        self.assertEqual(len(d["intraday"]["t"]), 39)
        for k in ("rsi", "atr", "vwap", "rv", "pressure"):
            self.assertIsNotNone(d[k], k)
        self.assertEqual(d["t"], "2026-12-29T17:44:00Z")

    def test_a_missing_close_withholds_the_indicators(self):
        d = build.stock_detail("AAA", NOW, daily(skip=(datetime.date(2026, 12, 22),)), five())
        self.assertIsNone(d["rsi"])
        self.assertEqual((d["support"], d["swing"], d["trend"]["label"]), ([], None, "N/A"))
        self.assertIn("2026-12-22", d["notes"][0])

    def test_a_stale_quote_has_no_change_or_pressure(self):
        res = daily()
        res["meta"]["regularMarketTime"] = ts(datetime.date(2026, 12, 23), 15, 59)
        d = build.stock_detail("AAA", NOW, res, None)
        self.assertEqual((d["fresh"], d["chg"], d["pressure"], d["rv"]), (False, None, None, None))

    def test_toronto_keeps_its_currency(self):
        d = build.stock_detail("XYZ.TO", NOW, daily("XYZ.TO", cur="CAD"), None)
        self.assertEqual(d["cur"], "CAD")
        self.assertIsNone(d["intraday"])
        self.assertIn("Toronto", d["notes"][0])

    def test_splits_are_listed(self):
        ev = {"splits": {"1": {"splitRatio": "1:15"}}}
        self.assertEqual(build.stock_detail("AAA", NOW, daily(events=ev), None)["splits"][0]["ratio"], "1:15")

    def test_no_price_is_an_error_not_a_zero(self):
        with self.assertRaises(scan.ScanError):
            build.stock_detail("AAA", NOW, {"meta": {}, "indicators": {}}, None)


class SkillRuns(unittest.TestCase):
    def test_every_skill_is_logged_and_the_broker_never_runs(self):
        sk = build.Skills(tempfile.mkdtemp())
        self.assertEqual(len(sk.log), 11)
        self.assertEqual(sorted(sk.log), sorted(importlib_skills()))
        with self.assertRaises(AssertionError):
            sk.run("trader-broker", "ticket.py", ["show"])
        self.assertEqual(sk.log["trader-broker"]["status"], "skipped")
        with open(os.path.join(DASH, "build.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("ticket.py", src)
        self.assertNotRegex(src, r"place_\w*order")

    def test_a_refusal_is_recorded_in_the_skill_s_own_words(self):
        sk = build.Skills(tempfile.mkdtemp())
        self.assertIsNone(sk.run("trader-exit", "exit.py", ["plan", "--symbol", "AAA", "--entry", "10", "--stop",
                                                            "price:11", "--json"]))
        r = sk.log["trader-exit"]
        self.assertEqual((r["status"], r["runs"]), ("error", 1))
        self.assertIn("stop", r["errors"][0])

    def test_no_setup_chain_before_the_range_or_on_a_holiday(self):
        for t in ("2026-12-29 09:40", "2026-12-25 12:00"):
            sk = build.Skills(tempfile.mkdtemp())
            with mock.patch.object(sk, "run", side_effect=AssertionError("must not run")):
                self.assertEqual(build.setups(sk, scan.parse_now(t), ["AAA"], {})["plans"], [])
            self.assertEqual(sk.log["trader-timemachine"]["status"], "skipped")

    def test_only_verified_items_raise_a_risk_flag(self):
        got = build.risk_flags([{"fact": True, "tk": "SHOP", "tags": ["halt"]}, {"fact": False, "tk": "AAA", "tags": ["halt"]}])
        self.assertEqual(got, {"SHOP.TO": ["trading halt in the last 72 hours"]})


def importlib_skills():
    return [d for d in os.listdir(ROOT) if os.path.isfile(os.path.join(ROOT, d, "SKILL.md"))]


class Tickers(unittest.TestCase):
    def args(self, **kw):
        return argparse.Namespace(**dict({"holdings": None, "watch": None}, **kw))

    def tearDown(self):
        build.HOLDINGS[:], build.WATCH[:] = [], []

    def test_lists_come_from_the_page_or_the_command_line(self):
        live = {"holdings": {"data": {"order": ["AAPL", "RY.TO"]}}, "watchlist": {"data": {"order": ["KO", "AAPL"]}}}
        build.set_tickers(self.args(), live)
        self.assertEqual((build.HOLDINGS, build.WATCH), (["AAPL", "RY.TO"], ["KO"]))
        build.set_tickers(self.args(holdings="brk.b, ko"), live)
        self.assertEqual(build.HOLDINGS, ["BRK.B", "KO"])
        with self.assertRaises(scan.ScanError):
            build.set_tickers(self.args(), {})

    def test_a_ticker_cannot_smuggle_an_argument(self):
        for bad in ("--json", "A;B", "../X", "AAPL&x=1"):
            with self.assertRaises(scan.ScanError):
                build.parse_tickers(bad)

    def test_no_list_ships_in_the_code(self):
        with open(os.path.join(DASH, "build.py"), encoding="utf-8") as fh:
            self.assertIn("HOLDINGS, WATCH = [], []", fh.read())


class Publishing(unittest.TestCase):
    def live(self, **kw):
        return {k: {"version": 7, "data": v} for k, v in kw.items()}

    def test_older_data_never_replaces_newer(self):
        new, old = doc("tape", "2026-12-29T17:00:00Z"), doc("tape", "2026-12-29T18:00:00Z", generated_at="2026-12-29T18:05:00Z")
        w, held, _ = publish.decide({"tape": new}, self.live(tape=old))
        self.assertEqual(w, {})
        self.assertIn("newer data", held["tape"])
        w, held, _ = publish.decide({"tape": old}, self.live(tape=new))
        self.assertIn("tape", w)

    def test_sections_are_independent(self):
        w, held, _ = publish.decide({"tape": doc("tape", "2026-12-28T17:00:00Z"), "research": doc("research")},
                                    self.live(tape=doc("tape"), research=doc("research", "2026-12-28T17:00:00Z")))
        self.assertEqual((sorted(w), sorted(held)), (["research"], ["tape"]))

    def test_market_and_search_go_together(self):
        w, held, _ = publish.decide({"market": doc(), "screener": doc("screener", "2026-12-28T17:00:00Z")},
                                    self.live(screener=doc("screener")))
        self.assertEqual(w, {})
        self.assertIn("market", held)

    def test_a_stock_that_failed_keeps_its_stored_numbers(self):
        old = doc("holdings", "2026-12-28T21:00:00Z", order=["A", "B", "GONE"], stocks={
            "A": {"t": "2026-12-28T21:00:00Z", "p": 1}, "B": {"t": "2026-12-28T21:00:00Z", "p": 2},
            "GONE": {"t": "2026-12-28T21:00:00Z", "p": 3}})
        new = doc("holdings", order=["A", "B"], stocks={"A": {"t": "2026-12-29T17:00:00Z", "p": 9}})
        w, _, notes = publish.decide({"holdings": new}, self.live(holdings=old))
        self.assertEqual({s: d["p"] for s, d in w["holdings"]["stocks"].items()}, {"A": 9, "B": 2})
        self.assertEqual(w["holdings"]["kept"], ["B"])
        self.assertIn("B", notes[0])

    def test_refusals(self):
        self.assertIn("--limit", publish.problem("market", doc(coverage={"limit": 100})))
        self.assertIn("private", publish.problem("skills", doc("skills", x={"avg_cost": 5})))
        self.assertIn("broker", publish.problem("skills", doc("skills", x="place_stock_order")))
        self.assertIn("valid", publish.problem("tape", doc("tape", "yesterday")))
        self.assertIn("after it was built", publish.problem("tape", doc("tape", "2026-12-30T17:00:00Z")))
        self.assertIsNone(publish.problem("market", doc()))
        with mock.patch.object(publish, "MAX_BYTES", 10):
            self.assertIn("size limit", publish.decide({"tape": doc("tape")}, {})[1]["tape"])

    def test_a_portfolio_refresh_keeps_setups_and_the_last_skill_results(self):
        self.assertNotIn("setups", build.PROFILES["portfolio"])
        ran = {"name": "trader-exit", "status": "ran", "runs": 3, "summary": "3 plans", "reason": ""}
        skip = {"name": "trader-exit", "status": "skipped", "runs": 0, "summary": "", "reason": "not today"}
        old = doc("skills", "2026-12-28T17:00:00Z", skills=[ran])
        w, _, _ = publish.decide({"skills": doc("skills", skills=[skip])}, self.live(skills=old, setups=doc("setups")))
        self.assertEqual(sorted(w), ["skills"])
        r = w["skills"]["skills"][0]
        self.assertEqual((r["summary"], r["earlier"]), ("3 plans", True))
        w, _, _ = publish.decide({"skills": doc("skills", skills=[ran])}, self.live(skills=old))
        self.assertNotIn("earlier", w["skills"]["skills"][0])

    def test_a_failed_sec_read_keeps_the_stored_filings_and_results(self):
        t = lambda s: "2026-12-%sT12:00:00+00:00" % s
        old = doc("research", "2026-12-28T17:00:00Z", facts={"AAA": {"rows": [1]}, "BBB": {"rows": [2]}},
                  news=[{"tk": "AAA", "title": "8-K", "t": t(28), "fact": True},
                        {"tk": "AAA", "title": "old 8-K", "t": t(20), "fact": True},
                        {"tk": "AAA", "title": "old headline", "t": t(28), "fact": False}])
        new = doc("research", facts={}, sec_read=False, news=[{"tk": "AAA", "title": "new", "t": t(29), "fact": False}])
        w, held, notes = publish.decide({"research": new}, self.live(research=old))
        self.assertEqual(held, {})
        self.assertEqual([x["title"] for x in w["research"]["news"]], ["new", "8-K"])
        self.assertEqual(sorted(w["research"]["facts"]), ["AAA", "BBB"])
        self.assertIn("filed results of AAA, BBB", notes[0])
        fresh = doc("research", facts={"AAA": {"rows": [3]}}, sec_read=True, news=[])
        w, _, _ = publish.decide({"research": fresh}, self.live(research=old))
        self.assertEqual((w["research"]["facts"]["AAA"], w["research"]["news"]), ({"rows": [3]}, []))

    def test_news_source_problems_reach_the_page(self):
        class Fake(object):
            def __init__(self): self.notes = {}
            def path(self, n): return n
            def done(self, skill, summary, seconds=None, error=None): self.notes[skill] = error
            def run(self, skill, script, args, timeout=240):
                return {"items": [], "notes": ["SEC filings skipped: set it", "AAA: 4 more 4 filings not listed"]} \
                    if skill == "trader-news" else None
        sk = Fake()
        r = build.research(sk, ["AAA"])
        self.assertEqual((r["errors"], r["sec_read"]), (["SEC filings skipped: set it"], False))
        self.assertEqual(sk.notes["trader-news"], "SEC filings skipped: set it")

    def test_report_views_are_strict_and_never_go_back(self):
        live = self.live(holdings=dict(doc("holdings"), order=["AAA"]))
        now = "2026-12-29T19:00:00Z"
        ok = {"date": "2026-12-29", "rows": {"AAA": {"view": "HOLD / MONITOR", "why": "steady"}}}
        self.assertEqual(publish.report_doc(ok, live, now)["rows"], ok["rows"])
        def row(**k):
            return {"date": "2026-12-29", "rows": {"AAA": dict({"view": "HOLD / MONITOR", "why": "x"}, **k)}}
        for bad in (row(view="BUY NOW"), row(quantity="5"), row(why=5), row(why="x" * 201), dict(ok, rows={}),
                    dict(ok, date="2026-12-30"), dict(ok, rows={"ZZZ": ok["rows"]["AAA"]}), dict(ok, cost=1)):
            with self.assertRaises(publish.PlanError):
                publish.report_doc(bad, live, now)
        live["report"] = {"version": 1, "data": {"date": "2026-12-30"}}
        with self.assertRaises(publish.PlanError):
            publish.report_doc(ok, live, now)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_position_size_never_risks_more_than_the_limit(self):
        with open(os.path.join(ROOT, "dashboard", "page", "index.html"), encoding="utf-8") as fh:
            js = fh.read().split("// SIZING-START")[1].split("// SIZING-END")[0]
        calls = "sizing(50,10,8,14),sizing(5,1.1,1,null),sizing(50,10,8.5),sizing(1,10,8),sizing(50,8,10),sizing(50,10,8,9),sizing(NaN,10,8)"
        p = subprocess.run(["node", "-e", js + "console.log(JSON.stringify([%s]))" % calls],
                           stdout=subprocess.PIPE, check=True)
        a, b, c, tiny, upside, low, blank = json.loads(p.stdout.decode())
        self.assertEqual((a["n"], a["most"], a["rr"]), (25, 50, 2))
        self.assertEqual(b["n"], 50)                      # 0.1 is not exact in floating point
        self.assertEqual((c["n"], "rr" in c), (33, False))
        self.assertEqual(tiny["n"], 0)
        self.assertTrue(all("why" in x and "n" not in x for x in (upside, low, blank)))

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_buy_and_sell_signals_use_only_earlier_days(self):
        with open(os.path.join(ROOT, "dashboard", "page", "index.html"), encoding="utf-8") as fh:
            js = fh.read().split("// SIGNALS-START")[1].split("// SIGNALS-END")[0]
        c = [10] * 20 + [11, 12, 13, 12, 9, 8, 20]
        d = {"c": c, "o": [x + .5 for x in c], "t": [str(i) for i in range(len(c))], "live": True}
        def run(d):
            p = subprocess.run(["node", "-e", js + "console.log(JSON.stringify(signals(%s)))" % json.dumps(d)],
                               stdout=subprocess.PIPE, check=True)
            return json.loads(p.stdout.decode())
        r = run(d)
        self.assertEqual([(m["i"], m["k"]) for m in r["marks"]], [(20, "B"), (24, "S")])   # the live 20 is no signal
        self.assertEqual(r["trades"], [{"a": 12.5, "b": 8.5}])                             # next day's open, both ways
        self.assertEqual((r["on"], r["nextBuy"], r["nextSell"]), (False, 13, 8))
        d["live"] = False
        self.assertEqual(run(d)["marks"][:2], r["marks"])                                  # later bars change nothing
        self.assertIsNone(run({"c": [1] * 5, "o": [1] * 5, "t": [""] * 5, "live": False}))

    def test_sector_names_accumulate(self):
        w, _, _ = publish.decide({"sectors": doc("sectors", map={"B": "Energy"})},
                                 self.live(sectors=doc("sectors", "2026-12-28T17:00:00Z", map={"A": "Utilities"})))
        self.assertEqual(w["sectors"]["map"], {"A": "Utilities", "B": "Energy"})

    def test_live_files_are_read_in_any_wrapping(self):
        d = tempfile.mkdtemp()
        row = {"id": "tape", "version": 4, "updatedAt": "x", "data": doc("tape")}
        for text in (json.dumps({"docs": [row]}), json.dumps([row]),
                     json.dumps({"count": 1}) + "\n<untrusted-1>\n" + json.dumps(row) + "\n</untrusted-1>\nreminder"):
            p = os.path.join(d, "live.json")
            with open(p, "w") as fh:
                fh.write(text)
            self.assertEqual(publish.read_live(p)["tape"]["version"], 4)

    def test_the_command_line_end_to_end(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "out"))
        with open(os.path.join(d, "out", "_summary.json"), "w") as fh:
            json.dump({"profile": "close", "seconds": 9, "problems": {}}, fh)
        with open(os.path.join(d, "out", "tape.json"), "w") as fh:
            json.dump(doc("tape"), fh)
        with open(os.path.join(d, "live.json"), "w") as fh:
            json.dump([{"id": "tape", "version": 3, "data": doc("tape", "2026-12-28T17:00:00Z")},
                       {"id": "runs", "version": 5, "data": {"runs": [{"at": "2026-12-28T00:00:00Z", "status": "ok"}]}}], fh)

        def run(*args):
            return subprocess.run([sys.executable, os.path.join(DASH, "publish.py")] + list(args) + [
                "--built", os.path.join(d, "out"), "--out", os.path.join(d, "pub")],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        p = run("plan", "--live", os.path.join(d, "live.json"))
        self.assertEqual(p.returncode, 0, p.stderr)
        text = p.stdout.decode()
        files = json.loads(text[text.index("["):])
        self.assertEqual([(f["path"], f["ifVersion"]) for f in files], [("sections/runs", 5), ("sections/tape", 3)])
        with open(files[0]["file_path"]) as fh:
            runs = json.load(fh)["runs"]
        self.assertEqual([r["status"] for r in runs], ["ok", "ok"])
        p = run("note", "--live", os.path.join(d, "live.json"), "--error", "Yahoo did not answer")
        text = p.stdout.decode()
        files = json.loads(text[text.index("["):])
        self.assertEqual([f["path"] for f in files], ["sections/runs"])       # a failure touches no data
        with open(files[0]["file_path"]) as fh:
            self.assertEqual(json.load(fh)["runs"][0]["status"], "failed")
        self.assertEqual(run("plan").returncode, 1)                           # never "first" by accident


class Page(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(DASH, "page", "index.html"), encoding="utf-8") as fh:
            self.html = fh.read()

    def test_the_page_ships_empty(self):
        self.assertNotRegex(self.html, r'"data_as_of"\s*:')
        self.assertLess(len(self.html), 120000)

    def test_what_the_page_must_say(self):
        for must in ("not order flow", "Not financial advice", "Last successful", "No probability is given", "N/A"):
            self.assertIn(must, self.html)

    def test_the_page_calls_no_outside_host(self):
        # A link the reader may click loads nothing by itself, but it must open without access to this page.
        link = r'<a href="https://([a-z0-9.\-]+)[^"]*" target="_blank" rel="noopener">'
        self.assertLessEqual(set(re.findall(link, self.html)), {"www.investor.gov", "www.fidelity.com"})
        hosts = set(re.findall(r'https://([a-z0-9.\-]+)', re.sub(link, "", self.html)))
        self.assertLessEqual(hosts, {"fonts.googleapis.com", "fonts.gstatic.com"})
        self.assertNotRegex(self.html, r"\bfetch\(|XMLHttpRequest|WebSocket")

    def test_built_data_is_ignored_by_git(self):
        p = subprocess.run(["git", "check-ignore", "trader/dashboard/out/market.json", "trader/dashboard/publish/runs.json",
                            "trader/dashboard/live.json"], cwd=ROOT, stdout=subprocess.PIPE)
        self.assertEqual(len(p.stdout.split()), 3)


if __name__ == "__main__":
    unittest.main()
