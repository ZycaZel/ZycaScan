#!/usr/bin/env python3
"""Nightly refresh of the numbers behind Research Deck, and flags for research that is out of date.

    python scripts/research_refresh.py [--only VRT,NVDA] [--now "2027-02-20 18:00"]

For every stock in Research Deck's data/scores.json it fetches the latest quarterly
fundamentals from Yahoo Finance (free, unofficial) and writes data/research/live.json:

  - latest reported quarter, revenue over four quarters, growth (latest quarter
    versus the same quarter a year earlier), operating margin, free cash flow,
    cash, debt and share-count change;
  - the number-based beginner checklist answers recalculated with today's numbers
    and price (financially strong, growing, reasonably valued), using the same rules
    as the Research Deck beginner guide;
  - freshness: "new results" when a newer quarter has been reported than the one our
    research used, "results announced" when an earnings date in the catalyst calendar
    has passed but the new quarter is not in the data yet, otherwise "current".

A ticker that fails keeps its previous row. Standard library only.
"""
import argparse
import datetime
import json
import os
import time
import urllib.parse
import urllib.request

from common import DATA, UA, log, parse_now, read_json, to_eastern, to_yahoo, write_json, yahoo_get

SRC = os.environ.get("RESEARCH_DECK_RAW", "https://raw.githubusercontent.com/ZycaZel/Research-Deck/main")
OUT = os.path.join(DATA, "research", "live.json")
KEYS = ["TotalRevenue", "OperatingRevenue", "GrossProfit", "OperatingIncome", "NetIncome", "FreeCashFlow",
        "CashCashEquivalentsAndShortTermInvestments", "CashAndCashEquivalents", "TotalDebt", "OrdinarySharesNumber"]
TYPES = ["quarterly" + k for k in KEYS] + ["annualTotalRevenue", "annualOperatingRevenue"]


def get_rd(name):
    req = urllib.request.Request(SRC + "/data/" + name, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def days(a, b):
    return (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days


FX = {}


def fx_usd(cur):
    if not cur or cur == "USD":
        return 1.0
    if cur not in FX:
        try:
            doc = yahoo_get("/v8/finance/chart/%s=X?range=5d&interval=1d" % urllib.parse.quote(cur + "USD"))
            FX[cur] = doc["chart"]["result"][0]["meta"]["regularMarketPrice"]
        except Exception as e:  # noqa: BLE001
            log("FX %s failed: %s" % (cur, e))
            FX[cur] = None
    return FX[cur]


def fundamentals(sym):
    path = ("/ws/fundamentals-timeseries/v1/finance/timeseries/%s?" % urllib.parse.quote(to_yahoo(sym))) + urllib.parse.urlencode(
        {"merge": "false", "padTimeSeries": "true", "period1": 1704067200, "period2": int(time.time()) + 86400 * 30,
         "type": ",".join(TYPES)})
    doc = yahoo_get(path, timeout=30)
    fd, cur = {}, None
    for r in ((doc or {}).get("timeseries") or {}).get("result") or []:
        t = r["meta"]["type"][0]
        v = [x for x in (r.get(t) or []) if x and x.get("reportedValue")]
        if v:
            fd[t] = [(x["asOfDate"], x["reportedValue"]["raw"]) for x in v]
            cur = cur or v[-1].get("currencyCode")
    return fd, cur


def series(fd, per, *keys):
    merged = {}
    for k in reversed(keys):  # earlier keys win
        for d, v in fd.get(per + k, []):
            merged[d] = v
    return sorted(merged.items())


def summarize(fd, cur):
    rate = fx_usd(cur)
    if rate is None:
        return None
    rev = series(fd, "quarterly", "TotalRevenue", "OperatingRevenue")
    ann = series(fd, "annual", "TotalRevenue", "OperatingRevenue")
    last = lambda k: (fd.get("quarterly" + k) or [(None, None)])[-1]
    q = rev[-1][0] if rev else None
    ttm, basis = None, None
    if len(rev) >= 4 and days(rev[-4][0], rev[-1][0]) <= 300:
        ttm, basis = sum(v for _, v in rev[-4:]), "TTM"
    elif ann:
        ttm, basis = ann[-1][1], "FY"
    g = None
    if rev:
        ya = [v for d, v in rev[:-1] if 330 <= days(d, rev[-1][0]) <= 400]
        if ya and ya[-1] > 0:
            g = rev[-1][1] / ya[-1] - 1
    if g is None and len(ann) >= 2 and ann[-2][1] > 0:
        g = ann[-1][1] / ann[-2][1] - 1

    def ttm_of(k):
        v = fd.get("quarterly" + k) or []
        return sum(x for _, x in v[-4:]) if len(v) >= 4 and days(v[-4][0], v[-1][0]) <= 300 else None
    op, fcf = ttm_of("OperatingIncome"), ttm_of("FreeCashFlow")
    cash = last("CashCashEquivalentsAndShortTermInvestments")[1] or last("CashAndCashEquivalents")[1]
    debt = last("TotalDebt")[1]
    sh = fd.get("quarterlyOrdinarySharesNumber") or []
    sh_yoy = None
    if len(sh) >= 2:
        ya = [v for d, v in sh[:-1] if 330 <= days(d, sh[-1][0]) <= 400]
        if ya and ya[-1]:
            sh_yoy = sh[-1][1] / ya[-1] - 1
    cv = lambda x: None if x is None else x * rate
    return {"q": q, "cur": cur or "USD", "rev": cv(ttm), "basis": basis, "g": g,
            "om": (op / ttm) if (op is not None and ttm) else None, "fcf": cv(fcf), "cash": cv(cash), "debt": cv(debt),
            "sh_yoy": sh_yoy}


def checks(f, row, price):
    """Same rules as the Research Deck beginner guide (teach/build.py)."""
    out = {}
    fcf, cash, debt, rev, g = f.get("fcf"), f.get("cash") or 0, f.get("debt") or 0, f.get("rev") or 0, f.get("g")
    if fcf is not None and fcf > 0 and (cash >= debt or debt <= 3 * fcf):
        out["fina"] = "Yes"
    elif fcf is not None and fcf < 0:
        run = cash / -fcf if fcf else 9
        out["fina"] = "No" if (debt > cash or run < 2) else "Partly"
    else:
        out["fina"] = "Partly"
    if g is None or rev < 1e6 or rev < 50e6:
        out["grow"] = "Early"
    else:
        out["grow"] = "Yes" if g >= 0.15 else "Partly" if g >= 0.05 else "No"
    d = row.get("dcf")
    if not d or not price:
        out["reas"] = "Hard to tell"
    else:
        r = d["base"] / price
        cheap = row.get("val") == "Cheap"
        if d["base"] <= 0.005:
            out["reas"] = "No"
        elif r >= 0.85 or (cheap and r >= 0.6):
            out["reas"] = "Yes"
        elif r < 0.5 and not cheap:
            out["reas"] = "No"
        else:
            out["reas"] = "Partly"
    return out


def main():
    ap = argparse.ArgumentParser(description="refresh Research Deck numbers")
    ap.add_argument("--only", help="comma-separated tickers")
    ap.add_argument("--now")
    a = ap.parse_args()
    today = to_eastern(parse_now(a.now)).date().isoformat()

    scores, cat, prices = get_rd("scores.json"), get_rd("catalysts.json"), get_rd("latest-prices.json")
    research_date = scores.get("asof", "2026-12-16")
    old = (read_json(OUT) or {}).get("rows", {})
    syms = a.only.upper().split(",") if a.only else sorted(scores["rows"])
    rows, failed = dict(old), []
    for sym in syms:
        row = scores["rows"].get(sym)
        if not row:
            continue
        if "ETF" in (row.get("name") or "") and not row.get("dcf"):
            rows[sym] = {"etf": True}
            continue
        try:
            fd, cur = fundamentals(sym)
            f = summarize(fd, cur)
            if f is None:
                raise RuntimeError("no FX rate for %s" % cur)
        except Exception as e:  # noqa: BLE001
            log("%s: kept previous row (%s)" % (sym, e))
            failed.append(sym)
            time.sleep(0.5)
            continue
        p = prices.get(sym)
        price = p[1] if p else row.get("price")
        c = checks(f, row, price)
        static = row.get("check") or {}
        merged = {"easy": static.get("easy"), "fina": c["fina"], "grow": c["grow"], "reas": c["reas"], "risk": static.get("risk")}
        passed = [e for e in (cat.get("stocks", {}).get(sym, {}).get("events") or [])
                  if e.get("type") == "Earnings" and len(e.get("when", "")) == 10 and research_date < e["when"] <= today]
        rq = row.get("rq")
        if f["q"] and rq and f["q"] > rq:
            fresh = "new results"
        elif passed:
            fresh = "results announced"
        else:
            fresh = "current"
        changed = [k for k in ("fina", "grow", "reas") if static.get(k) and merged[k] != static.get(k)]
        rows[sym] = dict(f, research_q=rq, fresh=fresh, passed=[e["when"] for e in passed], checks=merged,
                         yes=sum(1 for v in merged.values() if v == "Yes"), yes_research=row.get("yes"), changed=changed,
                         price=price, checked=today)
        time.sleep(0.4)
    doc = {"asof": today, "generated_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None).isoformat() + "Z",
           "research_date": research_date, "failed": failed,
           "note": "Numbers from Yahoo Finance (free, unofficial). Checklist answers use the beginner-guide rules. Not investment advice.",
           "rows": rows}
    write_json(OUT, doc, compact=True)
    n = sum(1 for r in rows.values() if r.get("fresh") in ("new results", "results announced"))
    log("live.json: %d stocks, %d failed, %d flagged out of date" % (len(rows), len(failed), n))


if __name__ == "__main__":
    main()
