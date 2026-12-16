#!/usr/bin/env python3
"""Daily Research Deck digest to Discord: tomorrow's big events and fair-value crossings.

    python scripts/research_alerts.py [--dry-run] [--force] [--now "2026-12-16 18:00"]

Reads three public files from the Research Deck repo:
  data/catalysts.json      catalyst calendar (earnings, launches, rulings ...)
  data/scores.json         DCF bear / base / bull value per share
  data/latest-prices.json  last close and previous close per ticker (updated each weekday ~22:20 UTC)

Posts one message when there is something to say:
  - events dated after today up to the next trading day (Friday covers the weekend and Monday):
    every earnings report plus any other high-impact event;
  - stocks whose last close crossed our DCF bear, base or bull value since the previous close.
Runs once per New York day (state in data/alerts/research_last.json); --force ignores that.
"""
import argparse
import datetime
import json
import os
import urllib.request

from common import ALERTS, UA, discord_post, log, next_session, parse_now, read_json, to_eastern, write_json

SRC = os.environ.get("RESEARCH_DECK_RAW", "https://raw.githubusercontent.com/ZycaZel/Research-Deck/main")
SITE = os.environ.get("RESEARCH_DECK_URL", "https://research-deck.zycaresearch.workers.dev").rstrip("/")
STATE = os.path.join(ALERTS, "research_last.json")
MN = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def get(name):
    req = urllib.request.Request(SRC + "/data/" + name, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def nice(d):
    return "%s %s %d" % (d.strftime("%a"), MN[d.month - 1], d.day)


def money(x):
    return ("$%.0f" % x) if x >= 100 else ("$%.2f" % x)


def events_between(cat, start, end):
    out = []
    for sym, s in (cat.get("stocks") or {}).items():
        for e in s.get("events", []):
            w = e.get("when", "")
            if len(w) != 10:
                continue  # month, quarter or year only: no exact day to remind about
            try:
                d = datetime.date.fromisoformat(w)
            except ValueError:
                continue
            if start <= d <= end and (e.get("type") == "Earnings" or e.get("impact") == "High"):
                out.append((d, sym, e))
    return sorted(out, key=lambda x: (x[0], x[1]))


def crossings(scores, prices):
    out = []
    for sym, r in (scores.get("rows") or {}).items():
        d, p = r.get("dcf"), prices.get(sym)
        if not d or not p or len(p) < 3 or p[2] is None:
            continue
        last, prev = p[1], p[2]
        for k in ("bear", "base", "bull"):
            lvl = d[k]
            if lvl <= 0:
                continue
            if prev < lvl <= last:
                out.append((sym, "rose above", k, lvl, last))
            elif prev >= lvl > last:
                out.append((sym, "fell below", k, lvl, last))
    return out


def main():
    ap = argparse.ArgumentParser(description="Research Deck digest to Discord")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--now", help='pretend time, e.g. "2026-12-16 18:00" (New York)')
    a = ap.parse_args()

    today = to_eastern(parse_now(a.now)).date()
    state = read_json(STATE) or {}
    if state.get("date") == today.isoformat() and not a.force:
        log("Already sent the %s digest." % today)
        return

    cat, scores, prices = get("catalysts.json"), get("scores.json"), get("latest-prices.json")
    start, end = today + datetime.timedelta(days=1), next_session(today)
    ev = events_between(cat, start, end)

    price_date = max((p[0] for p in prices.values() if p), default="")
    cr = crossings(scores, prices) if price_date > state.get("price_date", "") else []

    fields = []
    if ev:
        lines = []
        for d, sym, e in ev:
            est = " (date estimated)" if "estimated" in e.get("confidence", "").lower() else ""
            lines.append("**%s** %s: %s%s" % (sym, nice(d), e["title"], est))
        while len("\n".join(lines)) > 1000:
            lines = lines[:-2] + ["... and more in the catalyst calendar"]
        span = nice(end) if start == end else "%s to %s" % (nice(start), nice(end))
        fields.append({"name": "Coming up (%s)" % span, "value": "\n".join(lines)})
    if cr:
        lines = ["**%s** %s our %s value (%s); close %s" % (s, how, k, money(lvl), money(last)) for s, how, k, lvl, last in cr]
        fields.append({"name": "Fair-value crossings (close of %s)" % price_date, "value": "\n".join(lines)[:1000]})

    if fields:
        payload = {"username": "Research Deck", "embeds": [{
            "title": "Research Deck: daily digest",
            "url": SITE + "/reports/catalyst-calendar.html",
            "color": 0x2433C8,
            "fields": fields,
            "footer": {"text": "From the Research Deck catalyst calendar and DCF report. Not investment advice."}}]}
        sent = discord_post(payload, dry_run=a.dry_run)
        log("Digest: %d events, %d crossings, posted=%s" % (len(ev), len(cr), sent))
    else:
        log("Nothing to report for %s." % today)
    if not a.dry_run:
        write_json(STATE, {"date": today.isoformat(), "price_date": price_date or state.get("price_date", "")})


if __name__ == "__main__":
    main()
