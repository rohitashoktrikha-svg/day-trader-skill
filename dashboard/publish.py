#!/usr/bin/env python3
"""Decide which freshly built sections may replace what the private dashboard page holds.
Standard library only. It never talks to claude.ai: Claude does the one read and the one write.

    python3 dashboard/publish.py plan --live FILE    # FILE = the page's "sections" collection, saved by db_list
    python3 dashboard/publish.py plan --first        # nothing stored yet
    python3 dashboard/publish.py note --live FILE --error "why the refresh failed"
    python3 dashboard/publish.py report --live FILE --views VIEWS.json    # the portfolio report's conclusions

VIEWS.json is {"date": "2026-01-05", "rows": {"AAPL": {"view": "HOLD / MONITOR", "why": "...", "add": "..."}}}.
It may hold no other field, so quantities, prices paid and gains cannot travel with it.

plan checks every section in trader/dashboard/out/ and writes the ones that may be
published to trader/dashboard/publish/, then prints the exact `files` list for the
database write, each with the version it replaces. The rules:

  older data never wins    a section is held back when its data_as_of is older than the stored one
  each section on its own  a section that was not built, or was refused, keeps its stored data and time
  each stock on its own    a holding that failed today keeps its stored numbers, with their own time
  no partial markets       a build made with --limit is refused
  no order tools           a section that names a broker order is refused
  no holdings              quantities and purchase prices never pass through here: the page keeps them

The stored version goes along with every write (ifVersion), so two tasks that
finish together cannot overwrite each other: the second is refused and plans again.
"runs" logs every refresh, so the page can tell the last attempt from the last success.
Exit code 0 when there is something to write.
"""

import argparse
import datetime
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BASE = os.path.join(ROOT, "trader", "dashboard")
SECTIONS = ("market", "screener", "sectors", "tape", "holdings", "watchlist", "indexes", "research", "setups", "skills")
BY_STOCK = ("holdings", "watchlist", "indexes")
MAX_BYTES = 250 * 1024       # the database takes 256 KiB a document
KEEP_RUNS = 24
STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
PRIVATE = re.compile(r'"(quantity|avg_cost|average_cost|purchase_price|shares_held|api_?key|authorization)"\s*:', re.I)


class PlanError(Exception):
    pass


def _docs(value):
    """Every {id, version, data} found in a parsed answer, whatever it is wrapped in."""
    if isinstance(value, dict):
        if "version" in value and ("id" in value or "path" in value) and isinstance(value.get("data"), dict):
            yield value
            return
        for v in value.values():
            for d in _docs(v):
                yield d
    elif isinstance(value, list):
        for v in value:
            for d in _docs(v):
                yield d


def read_live(path):
    """A saved db_list answer -> {section: {"version": n, "data": {...}}}. Takes one JSON document,
    JSON lines, or either with other text around it."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        raise PlanError("cannot read %s: %s" % (path, e))
    parsed = []
    try:
        parsed.append(json.loads(text))
    except ValueError:
        for ln in text.splitlines():
            ln = ln.strip()
            if ln.startswith(("{", "[")):
                try:
                    parsed.append(json.loads(ln))
                except ValueError:
                    continue
    out = {}
    for d in _docs(parsed):
        name = str(d.get("id") or d.get("path")).split("/")[-1]
        out[name] = {"version": d["version"], "data": d["data"]}
    return out


def problem(name, doc):
    """Why a built section may not be published, or None."""
    if not isinstance(doc, dict) or doc.get("section") != name:
        return "it is not a %s section" % name
    for k in ("data_as_of", "generated_at"):
        if not STAMP.match(str(doc.get(k))):
            return "it has no valid %s" % k
    if doc["data_as_of"] > doc["generated_at"] and doc["data_as_of"][:16] > doc["generated_at"][:16]:
        built = datetime.datetime.strptime(doc["generated_at"], "%Y-%m-%dT%H:%M:%SZ")
        data = datetime.datetime.strptime(doc["data_as_of"], "%Y-%m-%dT%H:%M:%SZ")
        if data - built > datetime.timedelta(minutes=30):   # a build takes minutes: quotes can be newer than its start
            return "its data is dated after it was built"
    if name == "market" and (doc.get("coverage") or {}).get("limit"):
        return "it was built with --limit: a part of the market is not the market"
    text = json.dumps(doc)
    if PRIVATE.search(text):
        return "it carries a private field"
    if "place_stock_order" in text or "place_option_order" in text:
        return "it carries a broker order"
    return None


def merge_stocks(new, old):
    """Keep the stored numbers of any stock that is missing or older in the new build."""
    kept = []
    stocks, before = dict(new.get("stocks") or {}), (old or {}).get("stocks") or {}
    for s, d in before.items():
        if s in (new.get("order") or []) and (s not in stocks or str(d.get("t")) > str(stocks[s].get("t"))):
            stocks[s] = d
            kept.append(s)
    out = dict(new, stocks=stocks)
    out["kept"] = sorted(kept)
    return out, kept


def merge_skills(new, old):
    """A skill this refresh did not run keeps its last real result, marked as earlier."""
    before = {r.get("name"): r for r in (old or {}).get("skills") or []}
    rows = []
    for r in new.get("skills") or []:
        b = before.get(r["name"])
        if r["status"] == "skipped" and b and b.get("runs"):
            r = dict(b, earlier=True, reason=r["reason"])
        rows.append(r)
    return dict(new, skills=rows)


def merge_research(new, old):
    """What SEC did not deliver this time stays as it was: results by company, and filings under three days old."""
    out, kept = dict(new), []
    before = (old or {}).get("facts") or {}
    lost = sorted(s for s in before if s not in (new.get("facts") or {}))
    if lost:
        out["facts"] = dict(before, **(new.get("facts") or {}))
        kept.append("filed results of " + ", ".join(lost))
    if not new.get("sec_read", True):
        have = {(x.get("tk"), x.get("title")) for x in new.get("news") or []}
        since = (datetime.datetime.strptime(new["data_as_of"], "%Y-%m-%dT%H:%M:%SZ")
                 - datetime.timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%S")
        more = [x for x in (old or {}).get("news") or [] if x.get("fact") and str(x.get("t")) >= since
                and (x.get("tk"), x.get("title")) not in have]
        if more:
            out["news"] = sorted((new.get("news") or []) + more, key=lambda x: str(x.get("t")), reverse=True)
            kept.append("%d filings" % len(more))
    out["kept"] = kept
    return out, kept


def decide(built, live):
    """-> (docs to write {name: doc}, held {name: why}, notes)."""
    write, held, notes = {}, {}, []
    for name in SECTIONS:
        doc = built.get(name)
        if doc is None:
            continue
        old = (live.get(name) or {}).get("data")
        why = problem(name, doc)
        if not why and old and str(old.get("data_as_of")) > doc["data_as_of"]:
            why = "the page already holds newer data (%s, this is %s)" % (old["data_as_of"], doc["data_as_of"])
        if not why and name in BY_STOCK:
            doc, kept = merge_stocks(doc, old)
            if kept:
                notes.append("%s: kept the stored numbers of %s" % (name, ", ".join(kept)))
        if not why and name == "research":
            doc, kept = merge_research(doc, old)
            if kept:
                notes.append("research: kept the stored " + " and ".join(kept))
        if not why and name == "skills":
            doc = merge_skills(doc, old)
        if not why and name == "setups" and old and not doc.get("daily_hits"):
            doc = dict(doc, daily_hits=old.get("daily_hits"))   # it carries its own date
        if not why and name == "sectors" and old:
            doc = dict(doc, map=dict(old.get("map") or {}, **(doc.get("map") or {})))
        if not why and len(json.dumps(doc, separators=(",", ":"), ensure_ascii=False).encode("utf-8")) > MAX_BYTES:
            why = "it is over the database's size limit"
        if why:
            held[name] = why
        else:
            write[name] = doc
    # screener rows and market totals describe the same moment: never publish one without the other
    for a, b in (("market", "screener"), ("screener", "market")):
        if a in write and b in held:
            held[a] = "%s was held back" % b
            del write[a]
    return write, held, notes


def run_entry(summary, write, held, now):
    data = sorted(n for n in write if n not in ("skills", "sectors"))
    problems = dict(summary.get("problems") or {})
    problems.update({k: v for k, v in held.items()})
    return {"at": now, "profile": summary.get("profile"), "seconds": summary.get("seconds"),
            "status": "failed" if not data else "partial" if problems else "ok",
            "updated": data, "problems": {k: str(v)[:300] for k, v in problems.items()}}


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def emit(write, live, out):
    """Write the documents and return the `files` list for the database write."""
    os.makedirs(out, exist_ok=True)
    for f in os.listdir(out):
        if f.endswith(".json"):
            os.remove(os.path.join(out, f))
    files = []
    for name in sorted(write):
        path = os.path.join(os.path.abspath(out), name + ".json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(write[name], fh, separators=(",", ":"), ensure_ascii=False)
        f = {"op": "set", "path": "sections/" + name, "file_path": path}
        if name in live:
            f["ifVersion"] = live[name]["version"]
        files.append(f)
    return files


VIEWS = ("CONSIDER ADDING", "HOLD / MONITOR", "WAIT FOR CONFIRMATION", "REVIEW PARTIAL REDUCTION",
         "EXIT RISK / REVIEW", "INSUFFICIENT DATA")


def report_doc(views, live, now):
    """The report's view of each holding -> the "report" section. Strict: known tickers, views and fields only."""
    order = ((live.get("holdings") or {}).get("data") or {}).get("order") or []
    if not isinstance(views, dict) or set(views) != {"date", "rows"} or not isinstance(views["rows"], dict):
        raise PlanError("the views file needs exactly: date, rows")
    if not re.match(r"^\d{4}-\d\d-\d\d$", str(views["date"])) or views["date"] > now[:10]:
        raise PlanError("the report date must be YYYY-MM-DD and not in the future")
    old = ((live.get("report") or {}).get("data") or {}).get("date")
    if old and old > views["date"]:
        raise PlanError("the page already holds a newer report (%s)" % old)
    if not views["rows"]:
        raise PlanError("the report has no rows")
    for s, r in views["rows"].items():
        if s not in order:
            raise PlanError("%s is not one of the page's holdings" % s)
        if not isinstance(r, dict) or not {"view", "why"} <= set(r) <= {"view", "why", "add"}:
            raise PlanError("%s may only have: view, why, add" % s)
        if r["view"] not in VIEWS:
            raise PlanError("%s has an unknown view: %s" % (s, r["view"]))
        if any(not isinstance(v, str) or len(v) > 200 for v in r.values()):
            raise PlanError("%s: every field is text of at most 200 characters" % s)
    return {"section": "report", "data_as_of": now, "generated_at": now, "date": views["date"],
            "source": "the portfolio report", "rows": views["rows"]}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Plan a safe update of the private dashboard.")
    ap.add_argument("cmd", choices=["plan", "note", "report"])
    ap.add_argument("--live", help="the stored sections, as saved by db_list with as_file")
    ap.add_argument("--first", action="store_true", help="the page has no sections yet")
    ap.add_argument("--built", default=os.path.join(BASE, "out"))
    ap.add_argument("--out", default=os.path.join(BASE, "publish"))
    ap.add_argument("--error", help="note: what went wrong")
    ap.add_argument("--views", help="report: the JSON file with the report's views")
    a = ap.parse_args(argv)
    try:
        if not a.live and not a.first:
            raise PlanError("give --live FILE (the stored sections), or --first when the page has none")
        live = read_live(a.live) if a.live else {}
        if a.live and not live:
            raise PlanError("no stored sections in %s: read the page's database again, and use --first only for a "
                            "page that has never been filled" % a.live)
        now, built, summary = utc_now(), {}, {}
        if a.cmd == "report":
            try:
                with open(a.views or "", encoding="utf-8") as fh:
                    views = json.load(fh)
            except (OSError, ValueError) as e:
                raise PlanError("cannot read the views file: %s" % e)
            files = emit({"report": report_doc(views, live, now)}, live, a.out)
            print("Write this document (set, with this version):")
            print(json.dumps(files, indent=1))
            return 0
        if a.cmd == "plan":
            path = os.path.join(a.built, "_summary.json")
            if not os.path.exists(path):
                raise PlanError("nothing built in %s: run dashboard/build.py first" % a.built)
            with open(path, encoding="utf-8") as fh:
                summary = json.load(fh)
            for name in SECTIONS:
                p = os.path.join(a.built, name + ".json")
                if os.path.exists(p):
                    with open(p, encoding="utf-8") as fh:
                        built[name] = json.load(fh)
        else:
            summary = {"profile": None, "problems": {"refresh": a.error or "the refresh failed"}}
        write, held, notes = decide(built, live)
        old = ((live.get("runs") or {}).get("data") or {}).get("runs") or []
        write["runs"] = {"section": "runs", "data_as_of": now, "generated_at": now,
                         "runs": ([run_entry(summary, write, held, now)] + old)[:KEEP_RUNS]}
        files = emit(write, live, a.out)
    except PlanError as e:
        print("publish: %s" % e, file=sys.stderr)
        return 1
    for k, v in sorted(held.items()):
        print("HELD BACK %s: %s." % (k, v))
    for n in notes:
        print(n + ".")
    print("Write these %d documents in ONE database call (set, with these versions):" % len(files))
    print(json.dumps(files, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
