#!/usr/bin/env python3
"""Weekly Research Deck recap to Discord (Sunday).

    python scripts/weekly_recap.py [--dry-run] [--force] [--now "2026-12-20 08:00"]

One message with:
  - the week's biggest moves among the Research Deck stocks (last 5 sessions);
  - how your bullish-stance stocks did;
  - stocks that moved across our DCF bear, base or bull value during the week;
  - next week's earnings and high-impact events;
  - thesis checkpoints due in the next 14 days;
  - open-market insider buying in the week, research that needs a refresh, and job health.
Runs once per week (state in data/alerts/weekly_last.json); --force ignores that.
"""
import argparse
import datetime
import json
import os
import time
import urllib.request

from common import (ALERTS, DATA, UA, discord_post, last_complete_session, log, next_session, parse_now, read_json,
                    to_eastern, write_json, yahoo_bars)
from research_alerts import SITE, events_between, money, nice, period_start

SRC = os.environ.get("RESEARCH_DECK_RAW", "https://raw.githubusercontent.com/ZycaZel/Research-Deck/main")
STATE = os.path.join(ALERTS, "weekly_last.json")


def get(name):
    req = urllib.request.Request(SRC + "/data/" + name, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def week_move(sym):
    bars = yahoo_bars(sym, "1mo", "1d")
    if len(bars) < 6:
        return None
    return bars[-6]["c"], bars[-1]["c"]


def chunk(name, lines, limit=1000):
    lines = list(lines)
    while lines and len("\n".join(lines)) > limit:
        lines = lines[:-2] + ["... and more on the site"]
    return {"name": name, "value": "\n".join(lines)} if lines else None


def pct(x):
    return "%+.0f%%" % (x * 100)


def main():
    ap = argparse.ArgumentParser(description="weekly recap")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--now")
    a = ap.parse_args()
    now = parse_now(a.now)
    today = to_eastern(now).date()
    week = today.isocalendar()[:2]
    state = read_json(STATE) or {}
    if state.get("week") == list(week) and not a.force:
        log("Already sent the recap for week %s." % (week,))
        return

    scores, cat, theses, lib = get("scores.json"), get("catalysts.json"), get("theses.json"), get("library.json")
    stance = {str(t.get("sym", "")).upper().replace(".", "-"): t.get("stance") for t in lib.get("tickers", [])}
    moves, failed = {}, []
    for sym in sorted(scores["rows"]):
        try:
            m = week_move(sym)
            if m:
                moves[sym] = m
        except Exception:  # noqa: BLE001
            failed.append(sym)
        time.sleep(0.25)

    ch = sorted(((s, b / a - 1) for s, (a, b) in moves.items() if a), key=lambda x: x[1])
    up = ["**%s** %s" % (s, pct(c)) for s, c in reversed(ch[-5:]) if c > 0]
    down = ["**%s** %s" % (s, pct(c)) for s, c in ch[:5] if c < 0]
    bull = ["**%s** %s" % (s, pct(c)) for s, c in sorted(ch, key=lambda x: -x[1]) if stance.get(s) == "bull"]

    cross = []
    for s, (a0, b0) in moves.items():
        d = (scores["rows"].get(s) or {}).get("dcf")
        if not d:
            continue
        for k in ("bear", "base", "bull"):
            lvl = d[k]
            if lvl > 0 and a0 < lvl <= b0:
                cross.append("**%s** rose above our %s value (%s); now %s" % (s, k, money(lvl), money(b0)))
            elif lvl > 0 and a0 >= lvl > b0:
                cross.append("**%s** fell below our %s value (%s); now %s" % (s, k, money(lvl), money(b0)))

    mon = today + datetime.timedelta(days=(7 - today.weekday()) % 7 or 7)
    fri = mon + datetime.timedelta(days=4)
    ev = ["**%s** %s: %s%s" % (s, nice(d), e["title"], " (date estimated)" if "estimated" in e.get("confidence", "").lower() else "")
          for d, s, e in events_between(cat, mon, fri)]

    due = []
    for sym, th in (theses.get("theses") or {}).items():
        for c in th.get("checks", []):
            d = period_start(c.get("when", ""))
            if c.get("status") in ("open", "on track") and d and d <= today + datetime.timedelta(days=14):
                due.append("**%s** %s (%s)" % (sym, c["what"], "due " + nice(d) if d > today else "due now"))

    fil = read_json(os.path.join(DATA, "research", "filings.json")) or {}
    wk_ago = (today - datetime.timedelta(days=7)).isoformat()
    buys = []
    for s, i in (fil.get("insiders") or {}).items():
        for x in i.get("recent", []):
            if x["code"] == "P" and x["date"] >= wk_ago and not x.get("planned"):
                buys.append((x["value"], "**%s** %s (%s) bought %s on %s" % (s, x["owner"], x["role"], money(x["value"]), x["date"])))
    buys = [b for _, b in sorted(buys, reverse=True)]

    er = read_json(os.path.join(DATA, "research", "earnings.json")) or {}
    reacts = []
    for s, r in (er.get("rows") or {}).items():
        x = r.get("last") or {}
        if x.get("session", "") >= wk_ago:
            reacts.append((abs(x["move"]), "**%s** %+.0f%% after results (typical ±%.0f%%)" % (s, x["move"] * 100, r["avg_abs"] * 100)))
    reacts = [l for _, l in sorted(reacts, reverse=True)]
    live = read_json(os.path.join(DATA, "research", "live.json")) or {}
    stale = sorted(s for s, r in (live.get("rows") or {}).items() if r.get("fresh") in ("new results", "results announced"))
    want = last_complete_session(now).isoformat()
    latest = read_json(os.path.join(DATA, "latest.json")) or {}
    health = []
    if latest.get("as_of", "") < want:
        health.append("ZycaScan's last scan is %s (expected %s)." % (latest.get("as_of") or "missing", want))
    if live.get("asof", "") < want:
        health.append("Numbers refresh last ran %s." % (live.get("asof") or "never"))
    if failed:
        health.append("No weekly prices for: %s." % ", ".join(failed[:15]))

    fields = [f for f in (
        chunk("Biggest gains this week", up), chunk("Biggest drops this week", down),
        chunk("Your bullish stocks this week", bull), chunk("Fair-value crossings this week", cross),
        chunk("Next week (%s to %s)" % (nice(mon), nice(fri)), ev), chunk("Thesis checkpoints due in the next 2 weeks", due),
        chunk("Earnings reactions this week", reacts),
        chunk("Insider buying this week (open market, not pre-planned)", buys),
        chunk("Research to refresh (%d)" % len(stale), [", ".join(stale)] if stale else []),
        chunk("⚠️ Data health", health)) if f]
    payload = {"username": "Research Deck", "embeds": [{
        "title": "Research Deck: weekly recap (week ending %s)" % nice(last_complete_session(now)),
        "url": SITE + "/reports/scorecard.html", "color": 0x2433C8, "fields": fields or [{"name": "Quiet week", "value": "Nothing to report."}],
        "footer": {"text": "Prices from Yahoo Finance; research from Research Deck. Not investment advice."}}]}
    sent = discord_post(payload, dry_run=a.dry_run)
    log("Weekly recap: %d moves, %d crossings, %d events, %d due, posted=%s" % (len(ch), len(cross), len(ev), len(due), sent))
    if not a.dry_run:
        write_json(STATE, {"week": list(week), "sent": today.isoformat()})


if __name__ == "__main__":
    main()
