import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

news = load("trader-news", "news")
DIR = os.path.join(FIX, "trader-news")
NOW = "2026-10-14T00:00:00+00:00"


def raw(name):
    with open(os.path.join(DIR, name), "rb") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = news.main(args)
    return code, out.getvalue(), err.getvalue()


class Feeds(unittest.TestCase):
    def test_yahoo_rss(self):
        items = news.parse_rss(raw("yahoo-AAPL.xml"), "AAPL")
        self.assertEqual(len(items), 6)
        first = items[0]
        self.assertEqual(first["title"], "Apple may have a way to dominate the smart home space")
        self.assertEqual(first["time"], datetime.datetime(2026, 10, 13, 19, 46, 52,
                                                          tzinfo=datetime.timezone.utc))
        self.assertTrue(first["link"].startswith("https://finance.yahoo.com/"))
        self.assertTrue(first["id"].startswith("rss:"))

    def test_sec_atom_8k(self):
        items = news.parse_sec_atom(raw("sec-8-K-0000320193.xml"), "AAPL")
        self.assertEqual([i["form"] for i in items], ["8-K/A", "8-K", "8-K"])
        earn = items[1]
        self.assertEqual(earn["items"], ["2.02", "9.01"])
        self.assertTrue(earn["important"])
        self.assertEqual(earn["title"], "Apple Inc. filed a 8-K: earnings results")
        self.assertEqual(earn["id"], "sec:0000320193-26-000018")
        self.assertIn("000032019326000018", earn["link"])
        # 16:30:28 New York time is 20:30:28 UTC
        self.assertEqual(earn["time"].isoformat(), "2026-07-30T20:30:28+00:00")
        self.assertEqual(items[0]["title"], "Apple Inc. filed a 8-K/A: director or officer change")

    def test_times(self):
        self.assertEqual(news.parse_time("Tue, 13 Oct 2026 20:02:03 +0000").hour, 20)
        self.assertEqual(news.parse_time("2026-09-01T16:30:35-04:00").hour, 20)
        self.assertIsNone(news.parse_time("soon"))

    def test_yahoo_symbols(self):
        self.assertEqual(news.yahoo_symbol("BRK.B"), "BRK-B")


class Tagging(unittest.TestCase):
    def test_touches_and_tags(self):
        items = news.parse_rss(raw("yahoo-KO.xml"), "KO")
        watch = {"KO": "Coca-Cola", "CVX": "Chevron", "AAPL": "Apple"}
        news.tag(items, watch)
        by = {i["title"][:20]: i for i in items}
        chevron = by["Coca-Cola or Chevron"]
        self.assertEqual(chevron["touches"], ["CVX", "KO"])
        self.assertIn("capital", chevron["tags"])  # dividend
        self.assertEqual(by["Is Coca-Cola (KO) St"]["touches"], ["KO"])

    def test_earnings_filings_are_tagged(self):
        items = news.tag(news.parse_sec_atom(raw("sec-8-K-0000021344.xml"), "KO"), {"KO": None})
        self.assertEqual(items[0]["tags"][0], "earnings")
        self.assertFalse(items[1]["important"])  # 8.01 other events

    def test_dedupe_merges_the_same_story(self):
        a = news.parse_rss(raw("yahoo-AAPL.xml"), "AAPL")
        b = news.parse_rss(raw("yahoo-AAPL.xml"), "GOOGL")
        items = news.dedupe(news.tag(a + b, {"AAPL": None, "GOOGL": None}))
        self.assertEqual(len(items), 6)
        self.assertEqual(items[0]["touches"], ["AAPL", "GOOGL"])


AMC, AMC_CIK, AMC_8K = "AMC", "0001411579", "0001104659-26-077513"


class Filings(unittest.TestCase):
    """Real EDGAR data for AMC, June and July 2026."""

    def items(self, wanted=None):
        return news.tag(news.parse_submissions(raw("submissions-%s.json" % AMC_CIK), AMC, wanted), {AMC: None})

    def test_every_material_form_not_only_8k(self):
        items = self.items()
        self.assertEqual([i["form"] for i in items], ["10-Q", "8-K", "8-K", "424B5", "8-K", "8-K"])  # no 4, 13G, PRE 14A
        by = {i["form"]: i for i in items}
        self.assertEqual(by["424B5"]["tags"][:2], ["dilution", "financing"])
        self.assertTrue(by["424B5"]["important"])
        self.assertIn("earnings", by["10-Q"]["tags"])
        self.assertEqual([i["form"] for i in self.items(["424B"])], ["424B5"])
        self.assertEqual([i["form"] for i in self.items(["4"])], ["4"])   # not 424B5

    def test_debt_default_item(self):
        it = next(i for i in self.items() if i.get("accession") == AMC_8K)
        self.assertEqual(it["items"], ["2.04", "7.01", "8.01", "9.01"])
        self.assertIn("default", it["tags"])
        self.assertTrue(it["important"])
        self.assertEqual(it["time"].tzinfo, datetime.timezone.utc)
        self.assertTrue(it["link"].endswith("/1411579/000110465926077513/%s-index.htm" % AMC_8K))

    def test_form_rules(self):
        for form, tag_, important in (("S-3", "dilution", True), ("S-3ASR", "dilution", True), ("F-1/A", "dilution", True),
                                      ("424B5", "dilution", True), ("424B2", "financing", False), ("NT 10-Q", "regulatory", True),
                                      ("25-NSE", "delisting", True), ("15-12B", "delisting", True), ("10-K", "earnings", True),
                                      ("SCHEDULE 13D/A", "deal", True), ("SC TO-T", "deal", True)):
            what, tags, imp = news.form_rule(form)
            self.assertIn(tag_, tags, form)
            self.assertEqual(imp, important, form)
        for form in ("4", "144", "SCHEDULE 13G", "S-8", "DEF 14A", "424H"):
            self.assertIsNone(news.form_rule(form), form)

    def test_the_text_is_read_and_quoted(self):
        text = news.filing_text(raw("doc-%s.txt" % AMC_8K))
        self.assertIn("registered direct offering", text)
        self.assertNotIn("<", text[:2000])
        events = news.find_events(text)
        self.assertIn("dilution", [e["tag"] for e in events])
        flat = " ".join(text.split())
        for e in events:
            self.assertIn(e["quote"].strip(".")[:80].strip(), flat)       # word for word from the filing

    def test_events_in_plain_sentences(self):
        for tag_, text in (
                ("default", "On May 1, the Company received a notice of default from the lender."),
                ("default", "The Company failed to make the interest payment due June 1 on its notes."),
                ("default", "The Company is not in compliance with the minimum liquidity covenant."),
                ("default", "On May 1, the Company filed voluntary petitions under chapter 11."),
                ("default", "These conditions raise substantial doubt about the Company's ability to continue as a going concern."),
                ("dilution", "The Company entered into an at-the-market offering agreement with the agent."),
                ("dilution", "The Company announced an underwritten public offering of 5,000,000 shares of its common stock."),
                ("financing", "The Company entered into a senior secured term loan with the lenders."),
                ("delisting", "The Company received a letter from Nasdaq stating it is not in compliance with the bid price rule."),
                ("regulatory", "The Company received a complete response letter for its application."),
                ("regulatory", "The FDA has approved the drug for adults."),
                ("accounting", "The financial statements should no longer be relied upon."),
                ("earnings", "The Company announced its financial results for the third quarter.")):
            self.assertIn(tag_, [e["tag"] for e in news.find_events(text)], text)

    def test_conditional_and_boilerplate_words_are_not_events(self):
        for text in (
                "If an event of default has occurred, the lenders may accelerate the notes.",
                "No event of default has occurred under the credit agreement.",
                "Events of default include: (1) failure to pay outstanding principal when due.",
                "Risks include whether the FDA has approved a competing drug.",
                "Proceeds from issuance of common stock under at-the-market offering 145,020 109,160 12,004 8,115 77 14",
                "MARA entered into an Equity Purchase Agreement to acquire 100% of the target.",
                "This is the five-year anniversary of our initial public offering of Class A Common Stock."):
            self.assertEqual(news.find_events(text), [], text)

    def test_bank_prospectuses_do_not_bury_the_rest(self):
        items = [{"id": str(i), "kind": "filing", "form": "424B2", "ticker": "BAC", "important": False,
                  "time": news.parse_time("2026-10-%02dT10:00:00Z" % (i + 1))} for i in range(9)]
        notes = []
        self.assertEqual(len(news.trim_forms(items, notes)), 3)
        self.assertEqual(notes, ["BAC: 6 more 424B2 filings not listed"])


class OtherSources(unittest.TestCase):
    def test_publisher_and_related_tickers(self):
        items = news.parse_search(raw("search-PLUG.json"), "PLUG")
        self.assertEqual(len(items), 6)
        self.assertEqual(items[0]["publisher"], "Motley Fool")
        self.assertEqual(news.parse_search(raw("search-PLUG.json"), "KO"), [])
        wire = next(i for i in items if i["publisher"] == "GlobeNewswire")
        self.assertEqual(news.evidence(wire)[0], "press_release")
        self.assertEqual(news.evidence(items[0]), ("reported", "REPORTED by Motley Fool, not verified"))

    def test_halts(self):
        items = news.parse_halts(raw("halts.xml"), {"SVAQU": None, "FMND": None, "SVA": None})
        by = {i["ticker"]: i for i in items}
        self.assertIn("volatility pause", by["SVAQU"]["title"])
        self.assertIn("trading resumes 12/23/2026 13:22:16 ET", by["SVAQU"]["title"])
        self.assertEqual(by["SVAQU"]["time"].isoformat(), "2026-12-23T18:07:15+00:00")
        self.assertEqual(news.evidence(by["SVAQU"])[0], "verified")
        # halted since 2019 with no resumption: shown however old, and shown again
        now = news.parse_time("2026-12-23T19:05:00Z")
        state = {}
        self.assertIn("SVA", [i["ticker"] for i in news.select(items, state, now)])
        news.remember(items, state, now)
        self.assertEqual(sorted(i["ticker"] for i in news.select(items, state, now)), ["FMND", "SVA"])

    def test_headline_tags(self):
        def tags(title):
            it = {"id": "x", "source": "Y", "kind": "headline", "ticker": "X", "title": title, "summary": "", "link": "",
                  "time": None}
            return news.tag([it], {"X": None})[0]["tags"]
        self.assertIn("dilution", tags("X Announces Pricing of $50 Million Registered Direct Offering"))
        self.assertIn("financing", tags("X closes $200 million convertible notes placement"))
        self.assertIn("default", tags("X misses interest payment, enters forbearance"))
        self.assertIn("default", tags("X files for Chapter 11 bankruptcy"))
        self.assertIn("regulatory", tags("X receives subpoena"))
        self.assertIn("delisting", tags("X gets Nasdaq minimum bid notice"))
        self.assertNotIn("dilution", tags("X expands its product offerings"))
        self.assertNotIn("default", tags("X makes dark mode the default"))

    def test_new_tickers_refresh_the_cik_list(self):
        class F(object):
            offline, calls = None, 0

            def get(self, *a, **k):
                self.calls += 1
                return json.dumps({"0": {"ticker": "NEW", "cik_str": 7}}).encode()
        f, state = F(), {"ciks": {"OLD": "0000000001"}}
        day = datetime.date(2026, 12, 23)
        self.assertEqual(news.cik_map(f, state, ["OLD"], day)["OLD"], "0000000001")
        self.assertEqual(f.calls, 0)
        self.assertEqual(news.cik_map(f, state, ["NEW"], day)["NEW"], "0000000007")
        news.cik_map(f, state, ["ETF"], day)
        self.assertEqual(f.calls, 1)                       # at most once a day


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state", "news.json")
        self.base = ["--offline", DIR, "--state", self.state, "--now", NOW,
                     "--portfolio", os.path.join(self.tmp.name, "none.json"),
                     "--watchlist", os.path.join(self.tmp.name, "none.json"),
                     "--plan", os.path.join(self.tmp.name, "none.json")]

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_items_once_newest_first(self):
        code, out, err = run(["--tickers", "AAPL", "KO", "--hours", "24", "--json"] + self.base)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        times = [i["time"] for i in data["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertEqual(len(data["items"]), 10)  # 6 Apple + 4 Coca-Cola headlines, filings are older
        code, out, _ = run(["--tickers", "AAPL", "KO", "--hours", "24"] + self.base)
        self.assertEqual(code, 1)
        self.assertIn("Nothing new.", out)

    def test_filings_show_in_a_wider_window(self):
        code, out, err = run(["--tickers", "AAPL", "--hours", "2400"] + self.base)
        self.assertEqual(code, 0, err)
        self.assertIn("! 2026-07-30 16:30 ET  AAPL", out)  # 20:30 UTC, New York time
        self.assertIn("earnings results", out)
        self.assertIn("Not financial advice", out)
        self.assertNotIn(chr(0x2014), out)

    def test_tickers_from_watchlist_and_plan(self):
        wl = os.path.join(self.tmp.name, "watchlist.json")
        with open(wl, "w") as fh:
            json.dump({"created_by": "trader-scanner", "created_at": "2026-10-13T14:15:00Z", "mode": "orb",
                       "valid_for": "2026-10-13", "hits": [{"symbol": "KO", "setups": ["orb"]}]}, fh)
        plan = os.path.join(self.tmp.name, "plan.json")
        with open(plan, "w") as fh:
            json.dump({"created_by": "trader-exit", "symbol": "AAPL"}, fh)
        self.assertEqual(sorted(news.watch_from_files("/nonexistent.json", wl, plan)), ["AAPL", "KO"])
        args = list(self.base)
        args[args.index("--watchlist") + 1] = wl
        code, out, err = run(["--json", "--dry-run", "--hours", "24"] + args)
        self.assertEqual(code, 0, err)
        tickers = {t for i in json.loads(out)["items"] for t in i["touches"]}
        self.assertEqual(tickers, {"KO"})
        self.assertFalse(os.path.exists(self.state))

    def test_yesterdays_watchlist_and_plan_are_not_used(self):
        wl, plan = os.path.join(self.tmp.name, "watchlist.json"), os.path.join(self.tmp.name, "plan.json")
        with open(wl, "w") as fh:
            json.dump({"created_by": "trader-scanner", "created_at": "2026-10-12T14:15:00Z", "valid_for": "2026-10-12",
                       "hits": [{"symbol": "KO"}]}, fh)
        with open(plan, "w") as fh:
            json.dump({"symbol": "AAPL", "date": "2026-10-12"}, fh)
        args = list(self.base)
        args[args.index("--watchlist") + 1], args[args.index("--plan") + 1] = wl, plan
        code, out, err = run(args)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("watchlist.json is OUTDATED and was not used: it was made for 2026-10-12", err)
        self.assertIn("plan.json is OUTDATED and was not used: it plans AAPL for 2026-10-12", err)

    def test_an_old_price_is_not_todays_move(self):
        m = news.parse_chart(raw("chart-TSLA.json"), "TSLA")           # +3.31 % on Mon Oct 19 2026
        line = news.render_moves([m], now=news.parse_time("2026-10-20T12:00:00Z"))[0]
        self.assertIn("NOT a price from today", line)
        self.assertNotIn("MOVING", line)
        self.assertNotIn("yesterday's close", line)
        code, out, _ = run(["--tickers", "TSLA", "--no-sec", "--dry-run", "--json",
                            "--now", "2026-10-20T08:00:00-04:00"] + self.base[:4])
        mv = json.loads(out)["moves"][0]
        self.assertEqual((mv["current"], mv["moving"]), (False, False))

    def amc(self, *extra):
        folder = os.path.join(self.tmp.name, "feeds")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "company_tickers.json"), "w") as fh:
            json.dump({"0": {"cik_str": int(AMC_CIK), "ticker": AMC, "title": AMC}}, fh)
        for f in ("submissions-%s.json" % AMC_CIK, "doc-%s.txt" % AMC_8K):
            with open(os.path.join(folder, f), "wb") as fh:
                fh.write(raw(f))
        with open(os.path.join(folder, "yahoo-AMC.xml"), "w") as fh:
            fh.write("<rss><channel><item><title>AMC stock jumps on earnings</title><link>https://example.com/a</link>"
                     "<guid>a</guid><pubDate>Thu, 25 Jun 2026 13:00:00 +0000</pubDate></item></channel></rss>")
        return run(["--tickers", AMC, "--offline", folder, "--dry-run", "--no-moves", "--hours", "72",
                    "--now", "2026-06-25T21:00:00-04:00", "--state", self.state] + list(extra))

    def test_facts_and_interpretation_are_labeled(self):
        code, out, err = self.amc()
        self.assertEqual(code, 0, err)
        self.assertLess(out.index("VERIFIED: SEC filings"), out.index("REPORTED: headlines"))
        self.assertIn("FACT: filed with the SEC  INTERPRETATION: may concern default", out)
        self.assertIn("QUOTE, matched the dilution rule", out)
        self.assertIn("REPORTED by Yahoo Finance, not verified", out)
        self.assertIn("Text not read by this tool: open the filing.", out)      # the 8-K whose text is not on file
        self.assertIn("They can be wrong", out)
        code, out, _ = self.amc("--json")
        items = json.loads(out)["items"]
        by = {i.get("accession") or i["kind"]: i for i in items}
        self.assertEqual(by[AMC_8K]["evidence"]["status"], "verified")
        self.assertTrue(by[AMC_8K]["text_read"])
        self.assertEqual(by["headline"]["evidence"]["status"], "reported")
        for i in items:
            self.assertIn("not verified", i["interpretation"]["by"])

    def test_unread_filings_are_said(self):
        _, out, _ = self.amc("--max-docs", "1")
        self.assertIn("1 older filings were listed but their text was not read (--max-docs 1)", out)

    def test_a_source_that_fails_is_said(self):
        class Down(object):
            offline = None

            def get(self, url, name, sec=False, limit=None):
                raise news.NewsError("HTTP 503 for %s" % name)
        errors = []
        self.assertEqual(news.collect(Down(), {"KO": None}, {"ciks": {"KO": "0000021344"}}, errors=errors), [])
        text = " ".join(errors)
        for must in ("trading halts NOT checked", "headlines for KO", "news search for KO", "SEC filing list for KO failed"):
            self.assertIn(must, text)
        self.assertIn("Some sources have notes below", news.render([], errors, news.parse_time(NOW)))

    def test_no_tickers_is_an_error(self):
        code, _, err = run(self.base)
        self.assertEqual(code, 2)
        self.assertIn("no tickers", err)

    def test_sec_needs_a_user_agent(self):
        old = os.environ.pop("SEC_USER_AGENT", None)
        try:
            self.assertIsNone(news.sec_user_agent(None, "/nonexistent.json"))
            self.assertIsNone(news.sec_user_agent("Your Name you@example.com"))
            self.assertEqual(news.sec_user_agent("Ada ada@example.org"), "Ada ada@example.org")
            with self.assertRaises(news.NewsError):
                news.Fetcher(None).get("https://www.sec.gov/x", "x", sec=True)
        finally:
            if old is not None:
                os.environ["SEC_USER_AGENT"] = old

    def test_the_reel_tsla_morning(self):
        # The reel's real feed: Yahoo Finance headlines for TSLA, Monday Oct 19 2026, checked at 10:15 AM ET
        code, out, err = run(["--tickers", "TSLA", "--hours", "6", "--no-sec", "--no-moves",
                              "--now", "2026-10-19T10:15:00-04:00"] + self.base[:4])
        self.assertEqual(code, 0, err)
        self.assertIn("2026-10-19 08:04 ET  TSLA", out)
        self.assertNotIn("10:32 ET", out)  # published after the pinned 10:15 clock
        self.assertIn("Tesla-SpaceX Merger Mania Strikes Wall Street Ahead of Earnings", out)
        merger = [l for l in out.splitlines() if "Merger Mania" in l]
        tags = out.splitlines()[out.splitlines().index(merger[0]) + 1]
        self.assertIn("earnings", tags)
        self.assertIn("deal", tags)
        self.assertIn("Checked 2026-10-19 10:15 ET", out)
        self.assertEqual(len([l for l in out.splitlines() if l.startswith("  2026-10-19")]), 16)  # 18 in the feed, 2 after 10:15
        # the price line, from the chart fetched at 10:52
        code, out, err = run(["--tickers", "TSLA", "--hours", "6", "--no-sec", "--dry-run",
                              "--now", "2026-10-19T10:52:00-04:00"] + self.base[:4])
        self.assertRegex(out, r"TSLA\s+366\.4[78] \+3\.31% vs yesterday's close 354\.72 at 10:52 ET  MOVING")

    def test_moves(self):
        m = news.parse_chart(raw("chart-TSLA.json"), "TSLA")
        self.assertEqual(m["prev_close"], 354.72)
        self.assertEqual(m["pct"], 3.31)
        self.assertEqual(news.to_eastern(m["time"]).strftime("%H:%M"), "10:52")
        quiet = dict(m, pct=1.2)
        self.assertNotIn("MOVING", news.render_moves([quiet])[0])
        self.assertIn("MOVING", news.render_moves([quiet], move_pct=1.0)[0])
        with self.assertRaises(news.NewsError):
            news.parse_chart(b'{"chart": {"result": null}}', "ZZZZ")
        # no chart file offline: no move line, no error note
        code, out, _ = run(["--tickers", "KO", "--hours", "24", "--dry-run"] + self.base)
        self.assertNotIn("vs yesterday's close", out)
        self.assertNotIn("note:", out)

    def test_new_york_time_follows_daylight_saving(self):
        utc = datetime.datetime(2026, 1, 15, 15, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(news.to_eastern(utc).hour, 10)  # EST, UTC-5
        utc = datetime.datetime(2026, 10, 19, 14, 15, tzinfo=datetime.timezone.utc)
        self.assertEqual(news.to_eastern(utc).hour, 10)  # EDT, UTC-4
        utc = datetime.datetime(2026, 11, 1, 6, 30)       # 1:30 EST, just after the switch back
        self.assertEqual(news.to_eastern(utc).hour, 1)

    def test_day_trading_tags(self):
        items = [{"id": "x", "source": "Yahoo Finance", "kind": "headline", "ticker": "TSLA",
                  "title": "Trading halted in XYZ after FDA approval; futures rise before CPI",
                  "summary": "", "link": "", "time": None}]
        tags = news.tag(items, {"TSLA": None})[0]["tags"]
        for t in ("halt", "regulatory", "macro"):
            self.assertIn(t, tags)

    def test_state_forgets_after_30_days(self):
        state = {"seen": {"old": "2026-08-01T00:00:00+00:00"}}
        now = news.parse_time(NOW)
        news.remember([], state, now)
        self.assertNotIn("old", state["seen"])
        self.assertEqual(state["last_check"], now.isoformat())


if __name__ == "__main__":
    unittest.main()
