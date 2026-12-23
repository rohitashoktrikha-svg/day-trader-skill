#!/usr/bin/env python3
"""News monitor for trader-news. Standard library only.

Watches headlines and SEC filings for the stocks you watch or hold and
prints only what is new since the last check, newest first, with how far each
stock has moved today and a flag on anything that touches your tickers.

    python3 news.py                                  # watchlist + plan + portfolio tickers
    python3 news.py --tickers TSLA NVDA AMD
    python3 news.py --tickers TSLA --all --hours 72  # everything in the last 3 days, seen or not
    python3 news.py --no-sec                         # headlines only
    python3 news.py --no-moves                       # skip the price line per ticker

Your tickers, when --tickers is not given: every hit in trader/watchlist.json
(trader-scanner), the symbol in trader/plan.json (trader-exit) and the
positions in trader/portfolio.json.

A watchlist or plan from another day is not used: the tool says so. Scan again,
or name the tickers.

Sources, one request each per ticker unless said:
  - Yahoo Finance headline RSS:
    https://feeds.finance.yahoo.com/rss/2.0/headline?s=<TICKER>&region=US&lang=en-US
  - Yahoo Finance's news search, which names each story's publisher:
    https://query2.finance.yahoo.com/v1/finance/search?q=<TICKER>&newsCount=20
  - Nasdaq Trader's trade-halt feed, every US exchange, one request in all:
    https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts
  - SEC EDGAR's full filing list for the company, every form:
    https://data.sec.gov/submissions/CIK<CIK>.json
    By default the forms that can move a stock: 8-K, 6-K, 10-Q, 10-K, offering
    prospectuses (424B), registrations (S-1, S-3, F-1, F-3), late-filing notices
    (NT), delisting (25, 15), 13D stakes, tender offers and mergers. If that list
    fails, the 8-K Atom feed is used and the tool says so.
  - The text of up to --max-docs new 8-Ks and 6-Ks (the filing and its EX-99
    press release), searched for dilution, financing, debt default, going
    concern, delisting, regulatory and earnings events. The matching sentence is quoted.
    SEC needs a User-Agent with your name and email (sec_user_agent in
    trader/config.json or SEC_USER_AGENT). Without one the SEC part is skipped
    and the tool says so; headlines still run.

  - The move: Yahoo Finance's chart endpoint (unofficial, can lag), the last
    price against yesterday's close:
    https://query2.finance.yahoo.com/v8/finance/chart/<TICKER>?range=1d&interval=5m

Times print in New York time (ET). State: trader/state/news.json remembers
what you have seen (30 days), so an item shows once. Offline: --offline DIR
reads yahoo-<TICKER>.xml, search-<TICKER>.json, halts.xml, chart-<TICKER>.json,
submissions-<CIK>.json, sec-<FORM>-<CIK>.xml, doc-<ACCESSION>.txt and
company_tickers.json from DIR. The tests use it.

What is a fact here: that a filing was made, its form and items, a quoted
sentence, a halt. A headline is only what its publisher reported. Every tag and
"!" is a keyword or form rule's reading, not a fact. The output labels each.
Nothing here is advice.
"""

import argparse
import datetime as _dt
import email.utils
import gzip
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

YAHOO = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=US&lang=en-US"
CHART = "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=5m"
SEARCH = "https://%s.finance.yahoo.com/v1/finance/search?q=%s&quotesCount=0&newsCount=20"
HALTS = "https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts"
SUBMISSIONS = "https://data.sec.gov/submissions/CIK%s.json"
FULL_TEXT = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s.txt"
SEC_FEED = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK=%s&type=%s"
            "&dateb=&owner=include&count=%d&output=atom")
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
PLACEHOLDER = "you@example.com"
BROWSER_UA = "Mozilla/5.0 (compatible; day-trader-skill/2.0; +https://github.com/Jakeschincariol/day-trader-skill)"
KEEP_DAYS = 30
MOVE_PCT = 3.0  # a stock this far from yesterday's close is flagged as moving

ITEMS_8K = {
    "1.01": "material agreement", "1.02": "agreement ended", "1.03": "bankruptcy",
    "1.05": "cybersecurity incident", "2.01": "acquisition or sale of assets",
    "2.02": "earnings results", "2.03": "new debt", "2.04": "debt acceleration or default trigger",
    "2.05": "restructuring costs", "2.06": "impairment", "3.01": "delisting notice",
    "3.02": "unregistered share sale", "3.03": "shareholder rights change",
    "4.01": "auditor change", "4.02": "past financials no longer reliable",
    "5.01": "change in control", "5.02": "director or officer change",
    "5.03": "bylaws or fiscal year change", "5.07": "shareholder vote results",
    "7.01": "Regulation FD disclosure", "8.01": "other events", "9.01": "exhibits",
}
IMPORTANT_ITEMS = {"1.03", "1.05", "2.02", "2.03", "2.04", "2.06", "3.01", "3.02", "4.02", "5.01", "5.02"}
ITEM_TAGS = {
    "1.03": ["default", "risk"], "1.05": ["risk"], "2.01": ["deal"], "2.02": ["earnings"], "2.03": ["financing"],
    "2.04": ["default"], "2.05": ["risk"], "2.06": ["risk"], "3.01": ["delisting", "regulatory"],
    "3.02": ["dilution", "financing"], "4.01": ["accounting"], "4.02": ["accounting", "risk"], "5.01": ["deal"],
    "5.02": ["people"],
}
# (form pattern, what the form is, tags, important). First match wins. "What it is" is EDGAR's
# definition of the form; the tags are this tool's reading of why it can matter.
FORMS = [
    (r"8-K", "", [], False),
    (r"6-K", "foreign issuer report", [], False),
    (r"10-Q|10-QT", "quarterly report", ["earnings"], True),
    (r"10-K|10-KT|20-F|40-F", "annual report", ["earnings"], True),
    (r"NT .*", "notice of a late report", ["regulatory", "accounting"], True),
    (r"424B[145]", "prospectus for a securities sale", ["dilution", "financing"], True),
    (r"424B7", "prospectus for a sale by existing holders", ["dilution"], False),
    (r"424B.*", "prospectus", ["financing"], False),
    (r"(S|F)-1(MEF)?|(S|F)-3(ASR|MEF|D|DPOS)?|S-11", "registration to sell securities", ["dilution", "financing"], True),
    (r"EFFECT", "registration declared effective", ["dilution", "regulatory"], False),
    (r"25|25-NSE", "removal from an exchange listing", ["delisting", "regulatory"], True),
    (r"15-.*", "end of SEC reporting", ["delisting", "regulatory"], True),
    (r"SC 13D|SCHEDULE 13D", "stake above 5% by an active holder", ["deal"], True),
    (r"SC TO-.*|SC 14D9|SC 13E3", "tender offer", ["deal"], True),
    (r"(S|F)-4|DEFM14A|PREM14A", "merger document", ["deal"], True),
]
SCAN_FORMS = ("8-K", "6-K")   # the forms whose text is read
MAX_DOCS = 12                 # filing texts read per run, newest first
DOC_BYTES = 900000            # the main document and the press release come first in the file
PER_FORM = 3                  # filings of one non-key form shown per ticker (banks file dozens of 424B2s)
TAG_ORDER = ("default", "dilution", "financing", "delisting", "regulatory", "accounting", "earnings")
HALT_CODES = {
    "T1": "news pending", "T2": "news released", "T5": "single-stock trading pause", "T6": "extraordinary market activity",
    "T3": "news released, resumption times set", "T8": "ETF halt", "M1": "corporate action", "T12": "exchange asked for more information", "H4": "listing non-compliance",
    "H9": "filings not current", "H10": "SEC trading suspension", "H11": "regulatory concern",
    "LUDP": "volatility pause", "LUDS": "volatility pause, straddle", "M": "volatility pause",
    "MWC1": "market-wide halt, level 1", "MWC2": "market-wide halt, level 2", "MWC3": "market-wide halt, level 3",
    "IPO1": "IPO not yet trading", "D": "deleted from the exchange",
}
WIRES = r"globe ?newswire|business ?wire|pr ?newswire|access ?(news)?wire|newsfile"
KEYWORDS = [
    ("earnings", r"\bearnings\b|\bresults\b|\bEPS\b|\bguidance\b|\bforecast\b"),
    ("analyst", r"\bupgrade[sd]?\b|\bdowngrade[sd]?\b|price target|\boutperform\b|\bunderperform\b"),
    ("legal", r"\blawsuit\b|\bsued\b|\bprobe\b|\binvestigation\b|\bSEC charges\b|\bantitrust\b|\bjudge\b|\bcourt\b"),
    ("deal", r"\bacqui(?:re|res|red|sition)\b|\bmerger\b|\bbuyout\b|\btakeover\b|\bdeal\b"),
    ("capital", r"\bdividend\b|\bbuyback\b|\brepurchase\b|\bstock split\b|\boffering\b"),
    ("people", r"\bCEO\b|\bCFO\b|\bresign|\bsteps down\b|\bappoint"),
    ("risk", r"\brecall\b|\bbankrupt|\bdefault\b|\bdelist|\bhack|\bbreach\b|\boutage\b"),
    ("dilution", r"\b(?:public|secondary|stock|share|equity|registered|direct|follow-on|upsized|proposed|at-the-market"
                 r"|priced|convertible)\b[^.]{0,30}\bofferings?\b|\bpric(?:es|ing)\b[^.]{0,40}\boffering\b"
                 r"|\bat-the-market\b|\bATM (?:program|offering)\b|\bdilut(?:e|es|ed|ion|ive)\b"
                 r"|\b(?:sells?|selling|issues?|issuing) (?:new )?(?:shares|stock)\b|\breverse (?:stock )?split\b"),
    ("financing", r"\bconvertible (?:senior )?notes?\b|\bnotes offering\b|\bcredit (?:facility|agreement)\b|\bterm loan\b"
                  r"|\bprivate placement\b|\brefinanc|\bdebt (?:financing|offering|sale)\b"
                  r"|\brais(?:es|ed|ing) (?:up to )?\$[\d.,]+ ?(?:million|billion|[MB]\b)"),
    ("default", r"\bdefault(?:s|ed)? on\b|\bin default\b|\bnotice of default\b|\bevent of default\b|\bdebt default\b"
                r"|\bmiss(?:es|ed) (?:an? |its )?(?:interest|debt|bond) payment\b|\bforbearance\b|\bcovenant (?:breach|violation|waiver)\b"
                r"|\bchapter (?:7|11)\b|\bbankruptcy\b|\bgoing concern\b"),
    ("delisting", r"\bdelist|\bnon-?compliance (?:notice|with)\b|\bminimum bid\b"),
    ("halt", r"\bhalt(?:s|ed)?\b|\btrading (?:pause|suspen)"),
    ("regulatory", r"\bFDA\b|\bapproval\b|\bapproves\b|\bclinical\b|\bFTC\b|\bDOJ\b|\bNHTSA\b|\bWells notice\b"
                   r"|\bsubpoena|\bSEC (?:charges|probe|investigation|suspends)\b|\bcomplete response letter\b"),
    ("macro", r"\bFed\b|\bFOMC\b|\bCPI\b|\binflation\b|\bjobs report\b|\bpayrolls\b|\btariffs?\b|\bfutures\b"),
]


# Events in a filing's own words: (tag, what the rule looks for, pattern). A match counts only when the
# words before it do not make it conditional, negative or a risk warning (see GUARD).
_USD = r"\$ ?[\d.,]+(?: ?(?:million|billion))?"
EVENTS = [
    ("default", "a default or missed payment",
     r"notices? of (?:an? )?(?:event of )?default|events? of default (?:has |have )?(?:occurred|exists?)"
     r"|constitut(?:es?|ed) an event of default|(?:is|was|are|were) in default\b"
     r"|failed to (?:make|pay) [^.]{0,60}(?:payment|interest|principal)"
     r"|not in compliance with [^.]{0,60}covenants?|forbearance agreement|notice of acceleration"),
    ("default", "bankruptcy",
     r"(?:filed|commenced|commencing|filing)[^.]{0,80}(?:voluntary petitions?|chapter (?:7|11))"),
    ("default", "going-concern doubt", r"substantial doubt (?:about|as to|regarding) [^.]{0,60}going concern"),
    ("dilution", "a sale of shares or convertibles",
     r"at[- ]the[- ]market (?:offering|equity|sales|program|issuance)|equity distribution agreement|registered direct offering"
     r"|(?:standby equity|common stock|securities) purchase agreement|pre-funded warrants"
     r"|(?:underwritten|(?<!initial )public|follow-on) offering of [^.]{0,80}(?:shares|common stock|units|warrants)"
     r"|(?:issu|s[eo]l)[a-z]* [^.]{0,60}shares of (?:the company.s )?[^.]{0,30}common stock[^.]{0,60}(?:purchase price|price per share|gross proceeds|private placement)"
     r"|reverse stock split"),
    ("financing", "new borrowing or a refinancing",
     r"(?:offering|issuance|sale|issued|sold|priced) (?:of )?[^.]{0,60}(?:convertible|senior|secured|subordinated)[^.]{0,30}notes"
     r"|(?:entered into|closed|amended)[^.]{0,100}(?:credit agreement|credit facility|term loan|loan agreement|note purchase agreement|indenture)"
     r"|gross proceeds (?:of|to)[^.]{0,60}" + _USD),
    ("delisting", "a listing problem",
     r"(?:received|notified)[^.]{0,140}(?:nasdaq|nyse|new york stock exchange)[^.]{0,200}(?:not in compliance|no longer|minimum bid|delist|deficien|non-?compliance)"),
    ("regulatory", "an agency action",
     r"complete response letter|clinical hold|(?:fda|food and drug administration)[^.]{0,40} (?:has |have )?(?:approved|granted|accepted|cleared|rejected|issued)"
     r"|(?:received|granted)[^.]{0,60}(?:fda|food and drug administration|european commission|ema) (?:approval|clearance)"
     r"|wells notice|(?:received|served with)[^.]{0,60}(?:subpoena|civil investigative demand)|consent (?:decree|order)"
     r"|(?:sec|securities and exchange commission|department of justice|federal trade commission)[^.]{0,60}(?:investigation|charged|enforcement action|formal order)"),
    ("accounting", "a restatement or control problem",
     r"should no longer be relied upon|restate(?:ment of|d?) (?:its |the |our )?(?:previously|consolidated|financial)|material weakness"),
    ("earnings", "results or guidance",
     r"(?:announc|report|releas|issu)[a-z]* [^.]{0,60}(?:financial results|results of operations|earnings) for"
     r"|(?:preliminary|unaudited)[^.]{0,60}(?:results|revenue)|(?:raise|lower|reaffirm|updat|withdr|reduc)[a-z]* [^.]{0,40}(?:guidance|outlook)"),
]
GUARD = re.compile(r"\b(?:if|no|not|nor|without|unless|upon|whether|until|may(?! \d)|might|could|would|can|any|cannot|risks?|uncertaint(?:y|ies)"
                   r"|potential|possible|ability|failure to obtain|customary|absence|in the event|adjusted|retroactively)\b|\bproceeds from [^.]{0,80}$", re.I)


class NewsError(Exception):
    pass


# ---------------------------------------------------------------- time

def _nth_sunday(year, month, n):
    d = _dt.date(year, month, 1)
    d += _dt.timedelta(days=(6 - d.weekday()) % 7)
    return d + _dt.timedelta(weeks=n - 1)


def eastern_offset(utc):
    """Hours from UTC for New York: -4 in daylight time, -5 otherwise (US rule since 2007)."""
    y = utc.year
    start = _dt.datetime.combine(_nth_sunday(y, 3, 2), _dt.time(7, 0))   # 2:00 EST
    end = _dt.datetime.combine(_nth_sunday(y, 11, 1), _dt.time(6, 0))    # 2:00 EDT
    naive = utc.replace(tzinfo=None)
    return -4 if start <= naive < end else -5


def to_eastern(utc):
    """Aware or naive UTC -> naive New York wall-clock time."""
    if utc.tzinfo is not None:
        utc = utc.astimezone(_dt.timezone.utc)
    return utc.replace(tzinfo=None) + _dt.timedelta(hours=eastern_offset(utc))


def eastern_to_utc(local):
    """Naive New York time -> aware UTC."""
    for off in (-4, -5):
        utc = local - _dt.timedelta(hours=off)
        if eastern_offset(utc) == off:
            return utc.replace(tzinfo=_dt.timezone.utc)
    return (local + _dt.timedelta(hours=5)).replace(tzinfo=_dt.timezone.utc)


# ---------------------------------------------------------------- inputs

def watchlist_problem(doc, today):
    """Why a watchlist is not current on `today` (a New York date), or None when it is.
    The same rule in trader-scanner, trader-news and trader-entry. A hand-made list of tickers
    (no created_by, no dates) is not a scan result and always passes."""
    if not isinstance(doc, dict):
        return None
    if doc.get("created_by") != "trader-scanner" and not doc.get("valid_for"):
        return None
    made = None
    try:
        made = to_eastern(_dt.datetime.strptime(str(doc.get("created_at")), "%Y-%m-%dT%H:%M:%SZ")).date()
    except ValueError:
        pass
    valid = doc.get("valid_for")
    if not valid:  # a file from before valid_for existed
        valid = str(doc.get("as_of") or "")[:10] if doc.get("mode") == "orb" else (made.isoformat() if made else "")
    try:
        valid = _dt.date(*[int(x) for x in str(valid).split("-")])
    except (TypeError, ValueError):
        return "it does not say which day it is for"
    if today > valid:
        return "it was made for %s, and today is %s" % (valid.isoformat(), today.isoformat())
    if made and made > today:
        return "it was made on %s, after %s" % (made.isoformat(), today.isoformat())
    return None


def load_json(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def watch_from_files(portfolio="trader/portfolio.json", watchlist="trader/watchlist.json",
                     plan="trader/plan.json", today=None, notes=None):
    """{ticker: name or None}: the scanner's hits, the planned trade and your holdings.
    With `today` (a New York date) a watchlist or plan from another day is left out, and
    `notes` says so."""
    out = {}
    notes = [] if notes is None else notes
    wl = load_json(watchlist) or {}
    why = watchlist_problem(wl, today) if today else None
    if why:
        notes.append("%s is OUTDATED and was not used: %s. Run /trader-scanner again." % (watchlist, why))
        wl = {}
    for h in wl.get("hits", []):
        sym = h.get("symbol") or h.get("ticker")
        if sym:
            out[sym.upper()] = h.get("name")
    pl = load_json(plan) or {}
    if today and pl.get("date") and str(pl["date"]) < today.isoformat():
        notes.append("%s is OUTDATED and was not used: it plans %s for %s." % (plan, pl.get("symbol"), pl["date"]))
        pl = {}
    if pl.get("symbol"):
        out.setdefault(pl["symbol"].upper(), pl.get("name"))
    pf = load_json(portfolio) or {}
    for p in pf.get("positions", []):
        sym = p.get("ticker") or p.get("symbol")
        if sym:
            out[sym.upper()] = p.get("name") or out.get(sym.upper())
    return out


def sec_user_agent(cli=None, config="trader/config.json"):
    ua = (cli or os.environ.get("SEC_USER_AGENT") or "").strip()
    if not ua:
        cfg = load_json(config) or {}
        ua = str(cfg.get("sec_user_agent") or "").strip()
    if not ua or "@" not in ua or PLACEHOLDER in ua:
        return None
    return ua


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    def __init__(self, sec_ua=None, offline=None, pause=0.15):
        self.sec_ua = sec_ua
        self.offline = offline
        self.pause = pause
        self._last = 0.0

    def get(self, url, name, sec=False, limit=None):
        if self.offline:
            path = os.path.join(self.offline, name)
            if not os.path.isfile(path):
                raise NewsError("offline: no file %s" % path)
            with open(path, "rb") as fh:
                return fh.read(limit) if limit else fh.read()
        if sec and not self.sec_ua:
            raise NewsError("no SEC User-Agent set")
        gap = time.time() - self._last
        if gap < self.pause:
            time.sleep(self.pause - gap)
        self._last = time.time()
        headers = {"User-Agent": self.sec_ua if sec else BROWSER_UA, "Accept-Encoding": "identity" if limit else "gzip"}
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read(limit) if limit else resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    data = gzip.decompress(data)
                return data
        except urllib.error.HTTPError as exc:
            raise NewsError("HTTP %s for %s" % (exc.code, url))
        except (urllib.error.URLError, OSError) as exc:
            raise NewsError("could not reach %s: %s" % (url, getattr(exc, "reason", exc)))


def yahoo_symbol(ticker):
    return ticker.upper().replace(".", "-")


def cik_map(fetcher, state, watch=(), today=None):
    """ticker -> 10-digit CIK, from SEC's company_tickers.json (cached in state). Read again, at
    most once a day, when a watched ticker is missing: a new listing or a changed symbol."""
    cached = state.setdefault("ciks", {})
    stamp = today.isoformat() if today else ""
    if cached and (all(t in cached for t in watch) or state.get("ciks_date") == stamp):
        return cached
    state["ciks_date"] = stamp
    data = json.loads(fetcher.get(TICKERS_URL, "company_tickers.json", sec=True).decode("utf-8"))
    for v in data.values():
        cached.setdefault(v["ticker"].upper().replace("-", "."), str(v["cik_str"]).zfill(10))
    return cached


# ---------------------------------------------------------------- parsing

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _text(el, name):
    for c in el.iter():
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def parse_time(value):
    """RFC 822 (RSS) or ISO 8601 (Atom) -> aware UTC datetime, or None."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.astimezone(_dt.timezone.utc)


def parse_rss(data, ticker):
    """Yahoo headline RSS -> items."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise NewsError("RSS for %s is not valid XML: %s" % (ticker, exc))
    out = []
    for it in root.iter("item"):
        title = _text(it, "title")
        link = _text(it, "link")
        guid = _text(it, "guid") or link
        out.append({"id": "rss:" + guid, "source": "Yahoo Finance", "kind": "headline",
                    "ticker": ticker, "title": title, "summary": _text(it, "description"),
                    "link": link, "time": parse_time(_text(it, "pubDate"))})
    return out


def parse_sec_atom(data, ticker):
    """EDGAR company filings Atom -> items."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise NewsError("SEC feed for %s is not valid XML: %s" % (ticker, exc))
    company = ""
    for el in root.iter():
        if _local(el.tag) == "conformed-name":
            company = (el.text or "").strip()
            break
    out = []
    for entry in root.iter():
        if _local(entry.tag) != "entry":
            continue
        form = _text(entry, "filing-type")
        acc = _text(entry, "accession-number")
        items = re.findall(r"\d+\.\d+", _text(entry, "items-desc"))
        labels = [ITEMS_8K.get(i, "item " + i) for i in items if i != "9.01"]
        link = ""
        for c in entry.iter():
            if _local(c.tag) == "link":
                link = c.get("href", "")
        title = "%s filed a %s" % (company or ticker, form)
        if labels:
            title += ": " + ", ".join(labels)
        out.append({"id": "sec:" + acc, "source": "SEC EDGAR", "kind": "filing", "form": form,
                    "ticker": ticker, "title": title, "summary": _text(entry, "form-name"),
                    "items": items, "important": bool(set(items) & IMPORTANT_ITEMS),
                    "link": link, "time": parse_time(_text(entry, "updated"))})
    return out


def form_rule(form):
    """(what the form is, tags, important) for an EDGAR form type, or None when it is not one we watch."""
    base = re.sub(r"/A$", "", form)
    for rx, what, tags, important in FORMS:
        if re.match(r"(?:%s)$" % rx, base):
            return what, tags, important
    return None


def form_wanted(form, wanted):
    """wanted = None: every form in FORMS. Else a list like ["8-K", "424B"]: the form, its /A and its family."""
    if not wanted:
        return form_rule(form) is not None
    base = re.sub(r"/A$", "", form)
    return any(base == w or base.startswith(w + "-") or (w[-1:].isalpha() and base.startswith(w)) for w in wanted)


def parse_submissions(data, ticker, wanted=None):
    """EDGAR's submissions JSON (every form, newest first) -> items."""
    try:
        doc = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        rec = doc["filings"]["recent"]
        cik, n = int(doc["cik"]), len(rec["accessionNumber"])
    except (ValueError, KeyError, TypeError):
        raise NewsError("SEC filing list for %s is not usable" % ticker)
    out = []
    for i in range(n):
        form = rec["form"][i]
        if not form_wanted(form, wanted):
            continue
        acc = rec["accessionNumber"][i]
        items = re.findall(r"\d+\.\d+", (rec.get("items") or [""] * n)[i] or "")
        what, tags, important = form_rule(form) or ("", [], False)
        labels = [ITEMS_8K.get(x, "item " + x) for x in items if x != "9.01"] or ([what] if what else [])
        title = "%s filed a %s" % (doc.get("name") or ticker, form)
        if labels:
            title += ": " + ", ".join(labels)
        folder = "https://www.sec.gov/Archives/edgar/data/%d/%s/" % (cik, acc.replace("-", ""))
        tags = list(tags)
        for x in items:
            tags += [t for t in ITEM_TAGS.get(x, []) if t not in tags]
        out.append({"id": "sec:" + acc, "source": "SEC EDGAR", "kind": "filing", "form": form, "ticker": ticker,
                    "title": title, "summary": "", "items": items, "accession": acc, "cik": cik,
                    "important": important or bool(set(items) & IMPORTANT_ITEMS), "form_tags": tags,
                    "link": folder + acc + "-index.htm", "time": parse_time(rec["acceptanceDateTime"][i])})
    return out


def trim_forms(items, errors, per_form=PER_FORM):
    """At most per_form filings of each non-key form per ticker, and a note on the rest."""
    kept, seen = [], {}
    for it in sorted(items, key=lambda x: str(x["time"] or ""), reverse=True):
        key = (it["ticker"], it.get("form"))
        if it["kind"] == "filing" and not it.get("important") and it.get("form") not in SCAN_FORMS:
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > per_form:
                continue
        kept.append(it)
    for (t, form), n in sorted(seen.items()):
        if n > per_form:
            errors.append("%s: %d more %s filings not listed" % (t, n - per_form, form))
    return kept


def filing_text(raw):
    """The full submission file -> plain text of the 8-K or 6-K itself and its EX-99 exhibits."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    out = []
    for m in re.finditer(r"<DOCUMENT>\s*<TYPE>([^\n<]+)(.*?)(?=<DOCUMENT>|\Z)", text, re.S):
        kind = m.group(1).strip().upper()
        if not re.match(r"(8-K|6-K|EX-99)", kind):
            continue
        body = re.sub(r"(?is)<(script|style|ix:header)\b.*?</\1>", " ", m.group(2))
        body = re.sub(r"(?i)</?(?:p|div|tr|br|li|h\d|table)\b[^>]*>", "\n", body)
        body = html.unescape(re.sub(r"<[^>]+>", "", body)).replace("\u2019", "'").replace("\xa0", " ")
        out.append(re.sub(r"\s*\n\s*", "\n", re.sub(r"[ \t]+", " ", body)))
    return "\n".join(out)


def find_events(text):
    """[{"tag", "looks_for", "quote"}]: the first unguarded match of each rule, in the filing's own words."""
    out = []
    flat = re.sub(r"\s+", " ", text)
    for tag_, looks_for, rx in EVENTS:
        for m in re.finditer(rx, flat, re.I):
            start = max([flat.rfind(s, 0, m.start()) + 2 for s in (". ", "; ", "? ") if s in flat[:m.start()]] + [0])
            if GUARD.search(flat[max(start, m.start() - 120):m.start()]):
                continue
            if len(re.findall(r"\d[\d,.]*", flat[max(0, m.start() - 80):m.end() + 80])) >= 6:
                continue  # a row of a financial table, not a sentence
            stop = re.search(r"\.(?= [A-Z]|$)", flat[m.end():])
            end = m.end() + (stop.end() if stop else 200)
            a, b = max(start, m.start() - 160), min(end, m.end() + 160)
            quote = ("..." if a > start else "") + flat[a:b].strip() + ("..." if b < end else "")
            out.append({"tag": tag_, "looks_for": looks_for, "quote": quote})
            break
    return out


def read_filings(fetcher, items, max_docs, errors):
    """Read the text of the newest 8-Ks and 6-Ks and attach the events found. Every filing says
    whether its text was read, so "nothing found" is never confused with "not looked at"."""
    todo = [i for i in items if i["kind"] == "filing" and i.get("accession")
            and re.sub(r"/A$", "", i["form"]) in SCAN_FORMS]
    for k, it in enumerate(todo):
        it["text_read"] = False
        if k >= max_docs:
            continue
        acc = it["accession"]
        try:
            raw = fetcher.get(FULL_TEXT % (it["cik"], acc.replace("-", ""), acc), "doc-%s.txt" % acc, sec=True,
                              limit=DOC_BYTES)
        except NewsError as exc:
            if not (fetcher.offline and "no file" in str(exc)):
                errors.append("text of %s: %s" % (acc, exc))
            continue
        text = filing_text(raw)
        if not text.strip():
            errors.append("text of %s: no 8-K, 6-K or EX-99 text in the file" % acc)
            continue
        it["text_read"] = True
        it["events"] = find_events(text)
        for e in it["events"]:
            if e["tag"] not in it["tags"]:
                it["tags"].append(e["tag"])
            if e["tag"] in TAG_ORDER:
                it["important"] = True
    if len(todo) > max_docs:
        errors.append("%d older filings were listed but their text was not read (--max-docs %d)"
                      % (len(todo) - max_docs, max_docs))


def parse_search(data, ticker):
    """Yahoo news search JSON -> items that Yahoo itself ties to the ticker, with the publisher."""
    try:
        rows = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)["news"]
    except (ValueError, KeyError, TypeError):
        raise NewsError("news search for %s is not usable" % ticker)
    out = []
    for n in rows:
        if yahoo_symbol(ticker) not in [str(x).upper() for x in n.get("relatedTickers") or []] or not n.get("title"):
            continue
        when = n.get("providerPublishTime")
        out.append({"id": "rss:" + str(n.get("uuid") or n.get("link")), "source": "Yahoo Finance", "kind": "headline",
                    "ticker": ticker, "title": n["title"], "summary": "", "publisher": n.get("publisher"),
                    "link": n.get("link") or "",
                    "time": _dt.datetime.fromtimestamp(when, _dt.timezone.utc) if when else None})
    return out


def parse_halts(data, watch):
    """Nasdaq Trader's halt feed -> items for watched tickers."""
    try:
        root = ET.fromstring(data.decode("utf-8-sig").lstrip() if isinstance(data, bytes) else data)
    except (ET.ParseError, UnicodeDecodeError) as exc:
        raise NewsError("halt feed is not valid XML: %s" % exc)
    out = []
    for el in root.iter("item"):
        sym = _text(el, "IssueSymbol").upper()
        if sym not in watch:
            continue
        when = None
        try:
            stamp = "%s %s" % (_text(el, "HaltDate"), _text(el, "HaltTime").split(".")[0])
            when = eastern_to_utc(_dt.datetime.strptime(stamp, "%m/%d/%Y %H:%M:%S"))
        except ValueError:
            pass
        code = _text(el, "ReasonCode").strip()
        back = _text(el, "ResumptionTradeTime")
        title = "%s halted on %s, code %s (%s)" % (sym, _text(el, "Market") or "its exchange", code or "none",
                                                   HALT_CODES.get(code, "see nasdaqtrader.com"))
        title += ", trading resumes %s %s ET" % (_text(el, "ResumptionDate"), back) if back else ", no resumption time yet"
        out.append({"id": "halt:%s:%s:%s:%s" % (sym, _text(el, "HaltDate"), _text(el, "HaltTime"), back),
                    "source": "Nasdaq Trader", "kind": "halt", "ticker": sym, "title": title, "summary": "",
                    "ongoing": not back, "important": True, "link": "https://www.nasdaqtrader.com/trader.aspx?id=TradeHalts", "time": when})
    return out


def evidence(it):
    """(status, plain words) on how far to trust an item. Set by its source, never by its content."""
    if it["kind"] == "filing":
        return "verified", "FACT: filed with the SEC"
    if it["kind"] == "halt":
        return "verified", "FACT: posted by Nasdaq Trader"
    who = it.get("publisher") or it["source"]
    if it.get("publisher") and re.search(WIRES, it["publisher"], re.I):
        return "press_release", "PRESS RELEASE via %s, the sender's own words, not verified" % who
    return "reported", "REPORTED by %s, not verified" % who


def parse_chart(data, ticker):
    """Yahoo chart JSON -> {"ticker", "price", "prev_close", "pct", "time"} or raise."""
    try:
        doc = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        meta = doc["chart"]["result"][0]["meta"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise NewsError("chart for %s is not usable" % ticker)
    price = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    if not price or not prev:
        raise NewsError("chart for %s has no price" % ticker)
    when = meta.get("regularMarketTime")
    return {"ticker": ticker, "price": round(float(price), 2), "prev_close": round(float(prev), 2),
            "pct": round((float(price) / float(prev) - 1) * 100, 2),
            "time": _dt.datetime.fromtimestamp(when, _dt.timezone.utc) if when else None}


def collect_moves(fetcher, watch, errors=None):
    errors = [] if errors is None else errors
    out = []
    for t in sorted(watch):
        name = "chart-%s.json" % t
        try:
            try:
                data = fetcher.get(CHART % ("query2", yahoo_symbol(t)), name)
            except NewsError as exc:
                if fetcher.offline or not re.search(r"HTTP (429|5\d\d)", str(exc)):
                    raise
                data = fetcher.get(CHART % ("query1", yahoo_symbol(t)), name)
            out.append(parse_chart(data, t))
        except NewsError as exc:
            if not (fetcher.offline and "no file" in str(exc)):
                errors.append("price for %s: %s" % (t, exc))
    return out


def mention_patterns(watch):
    pats = {}
    for t, name in watch.items():
        alts = [r"\(%s\)" % re.escape(t), r"\$%s\b" % re.escape(t),
                r"\b(?:NYSE|NASDAQ|Nasdaq)\s*:\s*%s\b" % re.escape(t)]
        if name and len(name) >= 4:
            alts.append(r"\b%s\b" % re.escape(name).replace(r"\ ", r"[\s-]"))
        pats[t] = re.compile("|".join(alts))
    return pats


def tag(items, watch):
    """Which of your tickers each item touches, and why it matters."""
    pats = mention_patterns(watch)
    for it in items:
        hay = "%s %s" % (it["title"], it.get("summary") or "")
        touches = {it["ticker"]} if it["ticker"] in watch else set()
        for t, rx in pats.items():
            if rx.search(hay):
                touches.add(t)
        it["touches"] = sorted(touches)
        it["tags"] = list(it.get("form_tags") or [])
        it["tags"] += [label for label, rx in KEYWORDS if label not in it["tags"] and re.search(rx, hay, re.I)]
        if it["kind"] == "filing" and "2.02" in it.get("items", []) and "earnings" not in it["tags"]:
            it["tags"].insert(0, "earnings")
    return items


def dedupe(items):
    """One item per story: same id, or same link, or same title the same day."""
    seen, out = {}, []
    for it in items:
        keys = [it["id"], it["link"],
                "%s|%s" % (re.sub(r"\W+", " ", it["title"].lower()).strip(),
                           it["time"].date() if it["time"] else "")]
        hit = next((seen[k] for k in keys if k and k in seen), None)
        if hit is not None:
            if it.get("publisher") and not hit.get("publisher"):
                hit["publisher"] = it["publisher"]
            for t in it.get("touches", []):
                if t not in hit["touches"]:
                    hit["touches"].append(t)
            hit["touches"].sort()
            continue
        for k in keys:
            if k:
                seen[k] = it
        out.append(it)
    return out


def fingerprint(it):
    return hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- the check

def collect(fetcher, watch, state, sec=True, forms=None, count=10, errors=None, today=None):
    """Every item from every source. forms = None for the material forms, or a list of form types."""
    errors = [] if errors is None else errors
    items = []

    def missing(exc):  # an offline folder does not have to hold every source
        return fetcher.offline and "no file" in str(exc)
    try:
        items += parse_halts(fetcher.get(HALTS, "halts.xml"), watch)
    except NewsError as exc:
        if not missing(exc):
            errors.append("trading halts NOT checked: %s" % exc)
    for t in sorted(watch):
        try:
            items += parse_rss(fetcher.get(YAHOO % yahoo_symbol(t), "yahoo-%s.xml" % t), t)
        except NewsError as exc:
            errors.append("headlines for %s: %s" % (t, exc))
        try:
            items += parse_search(fetcher.get(SEARCH % ("query2", yahoo_symbol(t)), "search-%s.json" % t), t)
        except NewsError as exc:
            if not missing(exc):
                errors.append("news search for %s: %s" % (t, exc))
    if sec:
        try:
            ciks = cik_map(fetcher, state, watch, today)
        except NewsError as exc:
            errors.append("SEC ticker list: %s" % exc)
            ciks = {}
        for t in sorted(watch):
            cik = ciks.get(t)
            if not cik:
                if ciks:
                    errors.append("no SEC CIK for %s" % t)
                continue
            try:
                items += parse_submissions(fetcher.get(SUBMISSIONS % cik, "submissions-%s.json" % cik, sec=True), t, forms)
                continue
            except NewsError as exc:
                if not missing(exc):
                    errors.append("SEC filing list for %s failed, only the %s feed was read: %s"
                                  % (t, ", ".join(forms or ("8-K",)), exc))
            for form in forms or ("8-K",):
                try:
                    data = fetcher.get(SEC_FEED % (cik, form, count),
                                       "sec-%s-%s.xml" % (form, cik), sec=True)
                    items += parse_sec_atom(data, t)
                except NewsError as exc:
                    errors.append("SEC %s for %s: %s" % (form, t, exc))
    return items


def select(items, state, now, hours=48, show_all=False):
    """Items within the window; only unseen ones unless show_all. A halt with no resumption
    time is always shown: the stock may still be halted, however old the notice."""
    seen = state.setdefault("seen", {})
    cutoff = now - _dt.timedelta(hours=hours)
    ahead = now + _dt.timedelta(minutes=10)  # a pinned --now: nothing from after it
    out = []
    for it in items:
        if it["time"] is not None and ((it["time"] < cutoff and not it.get("ongoing")) or it["time"] > ahead):
            continue
        fp = fingerprint(it)
        it["new"] = fp not in seen
        if it["new"] or show_all or it.get("ongoing"):
            out.append(it)
    out.sort(key=lambda i: (i["time"] or now), reverse=True)
    return out


def remember(items, state, now):
    seen = state.setdefault("seen", {})
    stamp = now.isoformat()
    for it in items:
        seen.setdefault(fingerprint(it), stamp)
    cutoff = (now - _dt.timedelta(days=KEEP_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = stamp


def is_current(m, now):
    """The price is from today's New York date. A pre-market or weekend answer is the last session's."""
    return now is None or not m.get("time") or to_eastern(m["time"]).date() == to_eastern(now).date()


def render_moves(moves, move_pct=MOVE_PCT, now=None):
    out = []
    for m in moves:
        if not is_current(m, now):
            out.append("%-6s %s was the last price at %s ET (%+.2f%% that session): NOT a price from today" % (
                m["ticker"], "{:,.2f}".format(m["price"]), to_eastern(m["time"]).strftime("%a %Y-%m-%d %H:%M"),
                m["pct"]))
            continue
        flag = "MOVING" if abs(m["pct"]) >= move_pct else ""
        when = (" at %s ET" % to_eastern(m["time"]).strftime("%H:%M")) if m.get("time") else ""
        out.append("%-6s %s %+.2f%% vs yesterday's close %s%s  %s" % (
            m["ticker"], "{:,.2f}".format(m["price"]), m["pct"], "{:,.2f}".format(m["prev_close"]),
            when, flag))
    return out


def render(items, errors, now, moves=None, move_pct=MOVE_PCT):
    out = render_moves(moves or [], move_pct, now)
    if out:
        out.append("")
    if not items:
        out.append("Nothing new." if not errors else "Nothing new. Some sources have notes below: read them first.")
    facts = [i for i in items if evidence(i)[0] == "verified"]
    rest = [i for i in items if evidence(i)[0] != "verified"]
    for heading, group in (("VERIFIED: SEC filings and exchange halts", facts),
                           ("REPORTED: headlines and press releases, not verified", rest)):
        if group:
            if out and out[-1]:
                out.append("")
            out.append(heading)
        render_items(group, out)
    if items:
        out.append("")
    for e in errors:
        out.append("note: %s" % e)
    if items:
        out.append("INTERPRETATION lines and the ! mark come from keyword and form rules. They can be wrong: "
                   "read the filing or story.")
    out.append("Checked %s. Headlines are leads, not facts; open the story before acting. "
               "Not financial advice." % to_eastern(now).strftime("%Y-%m-%d %H:%M ET"))
    return "\n".join(out) + "\n"


def render_items(items, out):
    for it in items:
        when = to_eastern(it["time"]).strftime("%Y-%m-%d %H:%M ET") if it["time"] else "time unknown"
        mark = "!" if it.get("important") else " "
        who = ",".join(it["touches"]) or it["ticker"]
        out.append("%s %s  %-11s %-13s %s" % (mark, when, who, it["source"], it["title"]))
        reading = ("  INTERPRETATION: may concern %s" % ", ".join(it["tags"])) if it["tags"] else ""
        out.append("      %s%s  %s" % (evidence(it)[1], reading, it["link"]))
        for e in it.get("events") or []:
            out.append("      QUOTE, matched the %s rule (%s): \"%s\"" % (e["tag"], e["looks_for"], e["quote"]))
        if it.get("text_read") is False:
            out.append("      Text not read by this tool: open the filing.")


def _json_ready(items):
    out = []
    for it in items:
        d = dict(it)
        d["time"] = it["time"].isoformat() if it["time"] else None
        d.pop("form_tags", None)
        status, words = evidence(it)
        d["evidence"] = {"status": status, "source": it.get("publisher") or it["source"], "note": words}
        d["interpretation"] = {"tags": it["tags"], "important": bool(it.get("important")),
                               "by": "keyword and form rules, not verified"}
        out.append(d)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tickers", nargs="*", help="default: watchlist + plan + portfolio")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--watchlist", default="trader/watchlist.json")
    ap.add_argument("--plan", default="trader/plan.json")
    ap.add_argument("--state", default="trader/state/news.json")
    ap.add_argument("--hours", type=float, default=48, help="ignore items older than this")
    ap.add_argument("--all", action="store_true", help="show seen items too")
    ap.add_argument("--forms", default="", help="SEC forms to watch, comma separated (default: every form that "
                    "can move a stock)")
    ap.add_argument("--max-docs", type=int, default=MAX_DOCS, help="8-K and 6-K texts to read per run (%d; 0 = none)"
                    % MAX_DOCS)
    ap.add_argument("--no-sec", action="store_true", help="headlines only")
    ap.add_argument("--no-moves", action="store_true", help="skip the price line per ticker")
    ap.add_argument("--move-pct", type=float, default=MOVE_PCT, help="flag a move this big (percent)")
    ap.add_argument("--user-agent", help="SEC User-Agent: \"Your Name you@example.com\"")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--offline", metavar="DIR")
    ap.add_argument("--now", help="ISO time, for reproducible runs")
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    now = parse_time(args.now) if args.now else _dt.datetime.now(_dt.timezone.utc)
    today = to_eastern(now).date()
    errors = []
    if args.tickers:
        watch = {t.upper(): None for t in args.tickers}
        known = watch_from_files(args.portfolio, args.watchlist, args.plan)
        watch.update({t: known[t] for t in watch if known.get(t)})
    else:
        watch = watch_from_files(args.portfolio, args.watchlist, args.plan, today, errors)
    if not watch:
        for e in errors:
            print("news: " + e, file=sys.stderr)
        print("news: no tickers. Pass --tickers, or run /trader-scanner first (it writes "
              "trader/watchlist.json).", file=sys.stderr)
        return 2
    state = load_json(args.state) or {}
    ua = sec_user_agent(args.user_agent, args.config)
    sec = not args.no_sec
    if sec and not ua and not args.offline:
        errors.append("SEC filings skipped: set sec_user_agent in trader/config.json or "
                      "SEC_USER_AGENT (\"Your Name you@example.com\") to include them")
        sec = False
    fetcher = Fetcher(ua, offline=args.offline)
    forms = [f.strip().upper() for f in args.forms.split(",") if f.strip()]
    items = collect(fetcher, watch, state, sec=sec, forms=forms, errors=errors, today=today)
    items = dedupe(tag(items, watch))
    shown = trim_forms(select(items, state, now, hours=args.hours, show_all=args.all), errors)
    shown.sort(key=lambda i: (i["time"] or now), reverse=True)
    if sec:
        read_filings(fetcher, shown, args.max_docs, errors)
    moves = [] if args.no_moves else collect_moves(fetcher, watch, errors)
    if args.json:
        mv = [dict(m, time=m["time"].isoformat() if m.get("time") else None,
                   current=is_current(m, now), moving=is_current(m, now) and abs(m["pct"]) >= args.move_pct)
              for m in moves]
        print(json.dumps({"checked": now.isoformat(), "moves": mv, "items": _json_ready(shown),
                          "notes": errors}, indent=2))
    else:
        sys.stdout.write(render(shown, errors, now, moves, args.move_pct))
    if not args.dry_run:
        remember(items, state, now)
        folder = os.path.dirname(args.state)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
            fh.write("\n")
    return 0 if any(i["new"] for i in shown) else 1


if __name__ == "__main__":
    sys.exit(main())
