#!/usr/bin/env python3
"""The dashboard's arithmetic. Pure functions, standard library only, no network.

Everything here works on price bars. A price bar does not say who started a
trade, so nothing here is order flow: the pressure score is a proxy and every
place that shows it says so. A number that cannot be computed is None (shown as
N/A), never a guess.
"""

import math

UNUSUAL_RVOL = 3.0      # this many times the average volume, or
UNUSUAL_Z = 3.0         # a move this many times the stock's own normal day
UNUSUAL_DOLLARS = 5e6   # and at least this much traded
PRESSURE_WEIGHTS = {"change": 0.45, "close_location": 0.35, "vwap": 0.20}


def clip(x, lo=-1.0, hi=1.0):
    return max(lo, min(hi, x))


def mean(a):
    return sum(a) / len(a) if a else None


def rnd(x, n=2):
    return None if x is None or not math.isfinite(x) else round(x, n)


def pct(now, before):
    return (now / before - 1) * 100 if now is not None and before else None


# ---------------------------------------------------------------- indicators

def ema(values, n):
    """Exponential average seeded with the first n-value simple average. None before that."""
    out = [None] * len(values)
    if len(values) < n:
        return out
    e = sum(values[:n]) / n
    out[n - 1] = e
    k = 2.0 / (n + 1)
    for i in range(n, len(values)):
        e = values[i] * k + e * (1 - k)
        out[i] = e
    return out


def rsi_series(c, n=14):
    """Wilder's RSI for every bar: the same math as scan.rsi, which gives only the last value."""
    out = [None] * len(c)
    if len(c) < n + 1:
        return out
    g = [max(0.0, c[i] - c[i - 1]) for i in range(1, len(c))]
    lo = [max(0.0, c[i - 1] - c[i]) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    out[n] = 100 - 100 / (1 + ag / al) if al else 100.0
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + lo[i]) / n
        out[i + 1] = 100 - 100 / (1 + ag / al) if al else 100.0
    return out


def macd(c, fast=12, slow=26, sig=9):
    """(macd line, signal line), None until there are enough bars."""
    f, s = ema(c, fast), ema(c, slow)
    line = [a - b if a is not None and b is not None else None for a, b in zip(f, s)]
    start = next((i for i, x in enumerate(line) if x is not None), len(line))
    return line, [None] * start + ema(line[start:], sig)


def atr(h, l, c, n=14):
    """Wilder's average true range, the last value."""
    if len(c) < n + 1:
        return None
    tr = [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    a = sum(tr[:n]) / n
    for x in tr[n:]:
        a = (a * (n - 1) + x) / n
    return a


def vwap_series(h, l, c, v):
    """Running session VWAP from bars (typical price x volume). An approximation of the tape's VWAP."""
    out, pv, vol = [], 0.0, 0.0
    for a, b, x, q in zip(h, l, c, v):
        pv += (a + b + x) / 3.0 * (q or 0)
        vol += q or 0
        out.append(pv / vol if vol else None)
    return out


def day_sigma(closes, n=20):
    """The stock's normal day: standard deviation of its last n daily moves, in percent."""
    r = [pct(b, a) for a, b in zip(closes[-n - 1:], closes[-n:])] if len(closes) > n else []
    if len(r) < n or any(x is None for x in r):
        return None
    m = mean(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))


# ---------------------------------------------------------------- pressure

def close_location(price, high, low):
    """-1 at the day's low, +1 at its high (the money-flow multiplier). None when there is no range."""
    if None in (price, high, low) or high <= low:
        return None
    return clip((2 * price - high - low) / (high - low))


def pressure(change, sigma, price, high, low, vwap=None, rvol=None):
    """Estimated buying/selling pressure, -100 to +100, from price bars only.

      change          today's % move / (2 x the stock's normal day), capped at 1 either way
      close_location  where the price sits in the day's range, -1 low to +1 high
      vwap            distance from VWAP / half a normal day, capped at 1 (when VWAP exists)
      base    = weighted average of the parts that exist (45 / 35 / 20)
      volume  = square root of relative volume, held between 0.6 and 1.4 (1 when unknown)
      score   = 100 x base x volume, capped at 100
    Needs at least two parts, else None."""
    parts = {}
    if change is not None and sigma:
        parts["change"] = clip(change / (2 * sigma))
    loc = close_location(price, high, low)
    if loc is not None:
        parts["close_location"] = loc
    if vwap and price and sigma:
        parts["vwap"] = clip(pct(price, vwap) / (0.5 * sigma))
    if len(parts) < 2:
        return None
    base = sum(PRESSURE_WEIGHTS[k] * x for k, x in parts.items()) / sum(PRESSURE_WEIGHTS[k] for k in parts)
    mult = clip(math.sqrt(rvol), 0.6, 1.4) if rvol is not None and rvol >= 0 else 1.0
    return {"score": int(round(clip(100 * base * mult, -100, 100))),
            "parts": {k: round(x, 2) for k, x in parts.items()}, "volume_factor": round(mult, 2),
            "rvol_known": rvol is not None}


def relative_volume(volume, average, elapsed=1.0):
    """Volume against an average full day, scaled by the share of the session gone by.
    A straight line: real volume is heavier at the open and the close, so early readings run high."""
    if volume is None or not average or not elapsed or elapsed <= 0:
        return None
    return volume / (average * min(1.0, elapsed))


def unusual(change, sigma, rvol, dollars):
    """The reasons a stock's activity is unusual for it, or []."""
    if not dollars or dollars < UNUSUAL_DOLLARS:
        return []
    why = []
    if rvol is not None and rvol >= UNUSUAL_RVOL:
        why.append("%.1fx its average volume" % rvol)
    if change is not None and sigma and abs(change) / sigma >= UNUSUAL_Z:
        why.append("a move %.1f times its normal day" % (abs(change) / sigma))
    return why


# ---------------------------------------------------------------- levels, trend, scenarios

def levels(h, l, ref, atr_value, wing=3, keep=3):
    """Support and resistance: swing highs and lows (the extreme of 3 bars either side), merged when
    closer than half an ATR, split around `ref`. -> (supports, resistances), nearest first."""
    pts = []
    for i in range(wing, len(h) - wing):
        if h[i] == max(h[i - wing:i + wing + 1]):
            pts.append(h[i])
        if l[i] == min(l[i - wing:i + wing + 1]):
            pts.append(l[i])
    if not pts or not atr_value:
        return [], []
    groups = []
    for p in sorted(pts):
        if groups and p - groups[-1][-1] <= atr_value / 2 and p - groups[-1][0] <= atr_value:
            groups[-1].append(p)
        else:
            groups.append([p])
    z = [{"price": rnd(mean(g), 4 if ref < 1 else 2), "touches": len(g)} for g in groups]
    sup = sorted((x for x in z if x["price"] < ref), key=lambda x: -x["price"])[:keep]
    res = sorted((x for x in z if x["price"] > ref), key=lambda x: x["price"])[:keep]
    return sup, res


def trend(c, e20, e50, e200):
    """A plain reading of closes against their averages."""
    if not c or e20 is None or e50 is None:
        return {"label": "N/A", "tone": 0, "why": "not enough closes"}
    x = c[-1]
    if x > e20 > e50:
        t = {"label": "Uptrend", "tone": 1, "why": "close above EMA 20, EMA 20 above EMA 50"}
    elif x < e20 < e50:
        t = {"label": "Downtrend", "tone": -1, "why": "close below EMA 20, EMA 20 below EMA 50"}
    else:
        t = {"label": "Mixed", "tone": 0, "why": "price and averages disagree"}
    if e200 is not None:
        t["why"] += "; %s EMA 200" % ("above" if x > e200 else "below")
    return t


def swing_scenarios(ref, atr_value, sup, res):
    """Conditional 1 to 10 trading day scenarios from the daily chart's own levels. No probability is
    attached and none is borrowed from the intraday simulation. -> dict or None."""
    if not atr_value or not ref:
        return None
    nd = 4 if ref < 1 else 2
    up = res[0]["price"] if res else None
    dn = sup[0]["price"] if sup else None
    out = {"horizon": "1 to 10 trading days", "typical_10d_range": rnd(atr_value * math.sqrt(10), nd),
           "bull": None, "bear": None, "plan": None}
    if up:
        nxt = res[1]["price"] if len(res) > 1 else None
        out["bull"] = {"if": "a daily close above %s" % up, "level": up, "next": nxt}
    if dn:
        nxt = sup[1]["price"] if len(sup) > 1 else None
        out["bear"] = {"if": "a daily close below %s" % dn, "level": dn, "next": nxt}
    if up:
        stop = up - 1.5 * atr_value
        t1 = up + 1.5 * atr_value
        if stop > 0:
            out["plan"] = {"entry_condition": "daily close above %s" % up, "entry_ref": rnd(up, nd),
                           "stop_ref": rnd(stop, nd), "target1_ref": rnd(t1, nd),
                           "target2_ref": rnd(up + 3 * atr_value, nd),
                           "rule": "stop 1.5 ATR under the trigger, references at 1R and 2R; hypothetical",
                           "distance_pct": rnd(pct(up, ref), 1)}
    return out


def risk_view(price, atr_value, high52, dollars, flags):
    """A transparent point count, not a forecast. -> {"level", "points", "reasons"}."""
    pts, why = 0, []
    if price is None:
        return {"level": "N/A", "points": None, "reasons": ["no current price"]}
    if atr_value:
        a = atr_value / price * 100
        step = 3 if a >= 10 else 2 if a >= 6 else 1 if a >= 3 else 0
        pts += step
        why.append("average daily range %.1f%% of the price" % a)
    if price < 1:
        pts += 3
        why.append("trades under $1 (exchange listing risk)")
    elif price < 5:
        pts += 1
        why.append("trades under $5")
    if high52 and price < high52 * 0.5:
        pts += 1
        why.append("%.0f%% below its 52-week high" % (100 - price / high52 * 100))
    if dollars is not None and dollars < 5e6:
        pts += 1
        why.append("thin trading: under $5M so far in the session")
    for f in flags:
        pts += 2
        why.append(f)
    return {"level": "Extreme" if pts >= 6 else "High" if pts >= 4 else "Moderate" if pts >= 2 else "Lower",
            "points": pts, "reasons": why}


def first_touch(bars, entry_index, stop, target):
    """What happened after a triggered entry: 'stop', 'target' or 'open'. Stop first when one bar has both."""
    for b in bars[entry_index + 1:]:
        if b["l"] is not None and b["l"] <= stop:
            return "stop", b["start"]
        if b["h"] is not None and b["h"] >= target:
            return "target", b["start"]
    return "open", None


# ---------------------------------------------------------------- the whole market

def breadth(rows):
    """Counts and dollars from rows that have a verified change."""
    ok = [r for r in rows if r.get("chg") is not None]
    up = [r for r in ok if r["chg"] > 0]
    dn = [r for r in ok if r["chg"] < 0]
    buy = sell = 0.0
    for r in ok:
        if r.get("clv") is not None and r.get("dv"):
            share = (r["clv"] + 1) / 2
            buy += r["dv"] * share
            sell += r["dv"] * (1 - share)
    return {"advancing": len(up), "declining": len(dn), "unchanged": len(ok) - len(up) - len(dn),
            "counted": len(ok), "advancing_pct": rnd(100.0 * len(up) / len(ok), 1) if ok else None,
            "up_dollars": round(sum(r["dv"] or 0 for r in up)), "down_dollars": round(sum(r["dv"] or 0 for r in dn)),
            "est_buy_dollars": round(buy), "est_sell_dollars": round(sell),
            "est_buy_pct": rnd(100 * buy / (buy + sell), 1) if buy + sell else None}


def leaders(rows, n=20, min_price=1.0, min_dollars=1e6):
    """The ranked lists. Movers need a price and dollar floor, so a 3-cent stock is not the top gainer."""
    ok = [r for r in rows if r.get("chg") is not None]
    liquid = [r for r in ok if r["p"] >= min_price and (r["dv"] or 0) >= min_dollars]

    def top(rs, key, rev=True):
        return [r["s"] for r in sorted(rs, key=lambda r: (-key(r) if rev else key(r), r["s"]))[:n]]
    odd = [r for r in liquid if r.get("why")]
    return {"gainers": top([r for r in liquid if r["chg"] > 0], lambda r: r["chg"]),
            "losers": top([r for r in liquid if r["chg"] < 0], lambda r: r["chg"], False),
            "volume": top([r for r in rows if r["v"]], lambda r: r["v"]),
            "dollar": top([r for r in rows if r["dv"]], lambda r: r["dv"]),
            "rvol": top([r for r in liquid if r.get("rv") is not None], lambda r: r["rv"]),
            "unusual": top(odd, lambda r: max((r["rv"] or 0) / UNUSUAL_RVOL, r.get("z") or 0)),
            "unusual_total": len(odd),
            "floors": {"min_price": min_price, "min_dollars": min_dollars}}
