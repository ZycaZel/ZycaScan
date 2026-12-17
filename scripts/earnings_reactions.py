#!/usr/bin/env python3
"""How each Research Deck stock's price reacted to its earnings releases.

    python scripts/earnings_reactions.py [--only VRT,QMCO] [--all]

Reads the results-release dates that sec_watch.py found (8-K item 2.02, with the exact time the
SEC accepted the filing) from data/research/filings.json, and daily prices from Yahoo Finance.
For each release it measures the first trading day that could react:
  - released before 9:30 am New York time -> that day's close vs the previous close;
  - released after the 4:00 pm close      -> the next day's close vs that day's close;
  - released during the session           -> that day's close vs the previous close.
It also records the 5-day move and the S&P 500's move on the same day (the "excess" move).
Per stock: the typical (average absolute) move, how often the stock rose, and how the latest
reaction compares with its typical move. Writes data/research/earnings.json; 'new' lists reactions
first measured in this run (for the digest). Only stocks with a new release are recalculated,
unless --all. Standard library only.
"""
import argparse
import datetime
import os
import time

from common import DATA, log, read_json, to_eastern, write_json, yahoo_bars

SRC = os.path.join(DATA, "research", "filings.json")
OUT = os.path.join(DATA, "research", "earnings.json")
KEEP = 12  # about three years of quarterly releases


def sessions(bars):
    """[(date, close)] in New York dates."""
    out = {}
    for b in bars:
        d = to_eastern(datetime.datetime.utcfromtimestamp(b["t"])).date()
        out[d] = b["c"]
    return sorted(out.items())


def reaction(ss, rel_date, rel_time):
    """(timing, session date, 1-day move, 5-day move, base index) or None."""
    days = [d for d, _ in ss]
    if rel_time and rel_time >= datetime.time(16, 0):
        timing = "after close"
        # first session strictly after the release date; base = close on the release date (or last before it)
        j = next((k for k, d in enumerate(days) if d > rel_date), None)
        base = j - 1 if j else None
    else:
        timing = "before open" if (rel_time and rel_time < datetime.time(9, 30)) else ("during session" if rel_time else "unknown time")
        j = next((k for k, d in enumerate(days) if d >= rel_date), None)
        base = j - 1 if j else None
    if j is None or base is None or base < 0:
        return None
    c0 = ss[base][1]
    m1 = ss[j][1] / c0 - 1
    m5 = ss[min(j + 4, len(ss) - 1)][1] / c0 - 1 if j + 4 < len(ss) else None
    return timing, days[j], m1, m5, base


def main():
    ap = argparse.ArgumentParser(description="earnings reactions")
    ap.add_argument("--only")
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args()
    fil = read_json(SRC)
    if not fil or "earnings_dates" not in fil:
        log("No earnings dates yet (the SEC filing watch needs the SEC_CONTACT secret); skipping.")
        return
    old = read_json(OUT) or {}
    rows = dict(old.get("rows") or {})
    dates = fil["earnings_dates"]
    syms = a.only.upper().split(",") if a.only else sorted(dates)
    spx = None
    new = []
    for sym in syms:
        ev = sorted(dates.get(sym) or [], key=lambda x: x["date"], reverse=True)[:KEEP]
        if not ev:
            continue
        known = {e.get("acc") for e in (rows.get(sym) or {}).get("events", [])}
        if not a.all and ev[0]["acc"] in known and all(e["acc"] in known for e in ev[:2]):
            continue
        try:
            ss = sessions(yahoo_bars(sym, "5y", "1d"))
            if spx is None:
                spx = dict(sessions(yahoo_bars("^GSPC", "5y", "1d")))
        except Exception as e:  # noqa: BLE001
            log("%s: no prices (%s)" % (sym, e))
            continue
        spd = sorted(spx.items())
        out = []
        for e in ev:
            d = datetime.date.fromisoformat(e["date"])
            t = None
            if e.get("accepted"):
                # EDGAR's acceptanceDateTime is UTC (NVDA's 4:20 pm releases show 20:21 in summer and 21:20 in
                # winter), so convert it to New York time; the New York date also beats filingDate, which
                # moves to the next business day for filings accepted late in the evening
                try:
                    et = to_eastern(datetime.datetime.fromisoformat(e["accepted"].replace("Z", "")))
                    d, t = et.date(), et.time()
                except ValueError:
                    t = None
            r = reaction(ss, d, t)
            if not r:
                continue
            timing, sess, m1, m5, base = r
            sb = [c for dd, c in spd if dd <= ss[base][0]]
            sx = spx.get(sess)
            sm = (sx / sb[-1] - 1) if (sx and sb) else None
            out.append({"date": d.isoformat(), "acc": e["acc"], "timing": timing, "session": sess.isoformat(), "move": round(m1, 4),
                        "move5": None if m5 is None else round(m5, 4), "spx": None if sm is None else round(sm, 4),
                        "excess": None if sm is None else round(m1 - sm, 4)})
        if not out:
            continue
        absm = [abs(x["move"]) for x in out]
        avg = sum(absm) / len(absm)
        last = out[0]
        rows[sym] = {"events": out, "n": len(out), "avg_abs": round(avg, 4), "up_rate": round(sum(1 for x in out if x["move"] > 0) / len(out), 3),
                     "last": last, "last_vs_typical": round(abs(last["move"]) / avg, 2) if avg else None}
        if last["acc"] not in known and old:
            new.append(dict(last, sym=sym, avg_abs=round(avg, 4)))
        time.sleep(0.3)
    write_json(OUT, {"asof": fil.get("asof"), "rows": rows, "new": new,
                     "note": "Price reaction to each results release (SEC 8-K item 2.02). Prices from Yahoo Finance. Not investment advice."}, compact=True)
    log("earnings.json: %d stocks, %d new reactions" % (len(rows), len(new)))


if __name__ == "__main__":
    main()
