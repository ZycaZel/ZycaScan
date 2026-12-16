"""How did ZycaScan's nightly setups do afterwards? Scored once a scan is 20 trading days old.

For every hit in data/runs/<date>.json: buy at the next session's open, measure the close 10 and
20 sessions later, and compare with SPY over the same days. Results are added to running totals in
data/research/signal_stats.json (read by Research Deck's Strategy lab page), so each scan is
scored once and the file stays small however long the history gets.

Usage: python scripts/signal_stats.py [--max-runs 12]
"""
import argparse
import datetime
import glob
import json
import os
from concurrent.futures import ThreadPoolExecutor

import common

OUT = os.path.join(common.DATA, "research", "signal_stats.json")
HORIZONS = (10, 20)


def day(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).date().isoformat()


def closes(sym):
    try:
        bars = common.yahoo_bars(sym, "1y", "1d")
    except Exception:
        return sym, None
    return sym, {day(b["t"]): (b["o"], b["c"]) for b in bars if b.get("o") and b.get("c")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-runs", type=int, default=12, help="scans to score per night (the first run catches up over a few nights)")
    a = ap.parse_args()
    if os.environ.get("YAHOO_QUERY1_ONLY"):
        common.YAHOO_HOSTS = ("https://query1.finance.yahoo.com",)

    st = common.read_json(OUT, None) or {"version": 1, "scored": [], "acc": {}, "monthly": {}}
    runs = sorted(glob.glob(os.path.join(common.DATA, "runs", "2*.json")))
    _, spy = closes("SPY")
    if not spy:
        common.log("signal_stats: no SPY prices; nothing scored")
        return
    cal = sorted(spy)
    todo = []
    for f in runs:
        r = common.read_json(f, {}) or {}
        d = r.get("as_of")
        if not d or d in st["scored"] or d not in cal:
            continue
        i = cal.index(d)
        if i + max(HORIZONS) >= len(cal):
            continue  # not 20 sessions old yet
        todo.append((d, i, r.get("hits") or []))
    todo = todo[: a.max_runs]
    if not todo:
        common.log("signal_stats: nothing new to score (%d scans scored)" % len(st["scored"]))
    syms = sorted({h["s"] for _, _, hits in todo for h in hits if h.get("s")})
    common.log("signal_stats: scoring %d scans, %d tickers" % (len(todo), len(syms)))
    with ThreadPoolExecutor(6) as ex:
        px = dict(ex.map(closes, syms))

    acc, mon = st["acc"], st["monthly"]
    for d, i, hits in todo:
        entry_day = cal[i + 1]
        for h in hits:
            p = px.get(h.get("s"))
            if not p or entry_day not in p:
                continue
            tags = list(h.get("set") or []) + (["confluence"] if len(h.get("set") or []) > 1 else []) + ["all"]
            for H in HORIZONS:
                exit_day = cal[i + H]
                if exit_day not in p:
                    continue
                r = p[exit_day][1] / p[entry_day][0] - 1
                b = spy[exit_day][1] / spy[entry_day][0] - 1
                for t in tags:
                    x = acc.setdefault(t, {}).setdefault(str(H), {"n": 0, "r": 0.0, "ex": 0.0, "spy": 0.0, "win": 0, "beat": 0})
                    x["n"] += 1; x["r"] += r; x["ex"] += r - b; x["spy"] += b; x["win"] += r > 0; x["beat"] += r > b
                    if H == 20:
                        m = mon.setdefault(d[:7], {}).setdefault(t, {"n": 0, "ex": 0.0, "beat": 0})
                        m["n"] += 1; m["ex"] += r - b; m["beat"] += r > b
        st["scored"].append(d)
    st["scored"].sort()

    setups = {}
    for t, hs in acc.items():
        setups[t] = {}
        for H, x in hs.items():
            n = x["n"] or 1
            setups[t][H] = {"n": x["n"], "avg": round(x["r"] / n, 5), "ex": round(x["ex"] / n, 5), "spy": round(x["spy"] / n, 5),
                            "win": round(x["win"] / n, 4), "beat": round(x["beat"] / n, 4)}
    st.update({
        "updated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "first": st["scored"][0] if st["scored"] else None,
        "last": st["scored"][-1] if st["scored"] else None,
        "scans": len(st["scored"]),
        "pending": sum(1 for f in runs if os.path.basename(f)[:10] not in st["scored"]),
        "method": "Buy at the next session's open after the scan; close 10 and 20 sessions later; compared with SPY over the same days. Before costs.",
        "setups": setups,
    })
    common.write_json(OUT, st)
    common.log("signal_stats: %d scans scored, %d signals in total" % (st["scans"], (acc.get("all", {}).get("20") or {}).get("n", 0)))


if __name__ == "__main__":
    main()
