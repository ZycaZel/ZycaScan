#!/usr/bin/env python3
"""Daily Research Deck digest to Discord: tomorrow's big events and fair-value crossings.

    python scripts/research_alerts.py [--dry-run] [--force] [--now "2026-12-16 18:00"]

Reads three public files from the Research Deck repo:
  data/catalysts.json      catalyst calendar (earnings, launches, rulings ...)
  data/scores.json         DCF bear / base / bull value per share
  data/latest-prices.json  last close and previous close per ticker (updated each weekday ~22:20 UTC)

Also reads data/research/live.json and data/research/filings.json (written by
research_refresh.py and sec_watch.py earlier in the same workflow), the library
(your buy, stop and target levels) and theses.json.

Posts one message when there is something to say:
  - events dated after today up to the next trading day (Friday covers the weekend and Monday):
    every earnings report plus any other high-impact event;
  - stocks whose last close crossed our DCF bear, base or bull value since the previous close;
  - your own buy, stop or target levels crossed; new SEC filings (important ones marked);
  - research that went out of date (a new quarter or results since our research) and
    beginner-checklist answers that changed with the new numbers;
  - thesis checkpoints due within 7 days (each reminded once);
  - data-health warnings when a job looks stale.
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


def num(x):
    try:
        v = float(str(x or "").replace("$", "").replace(",", "").strip())
        return v if v > 0 else None
    except ValueError:
        return None


def level_hits(lib, prices):
    """Your own buy zone, stop loss and target from Research Deck ticker profiles."""
    out = []
    for t in lib.get("tickers", []):
        sym = str(t.get("sym", "")).upper().replace(".", "-")
        p = prices.get(sym)
        if not p or len(p) < 3 or p[2] is None:
            continue
        last, prev = p[1], p[2]
        for key, name, direction in (("buy", "buy level", "down"), ("stop", "stop loss", "down"), ("target", "target", "up")):
            lvl = num(t.get(key))
            if not lvl:
                continue
            if direction == "down" and prev > lvl >= last:
                out.append("**%s** fell to your %s (%s); close %s" % (sym, name, money(lvl), money(last)))
            elif direction == "up" and prev < lvl <= last:
                out.append("**%s** reached your %s (%s); close %s" % (sym, name, money(lvl), money(last)))
    return out


def period_start(w):
    try:
        if len(w) == 10:
            return datetime.date.fromisoformat(w)
        if len(w) == 7 and w[5] == "Q":
            return datetime.date(int(w[:4]), (int(w[6]) - 1) * 3 + 1, 1)
        if len(w) == 7 and w[5] == "H":
            return datetime.date(int(w[:4]), 1 if w[6] == "1" else 7, 1)
        if len(w) == 7:
            return datetime.date(int(w[:4]), int(w[5:7]), 1)
    except ValueError:
        pass
    return None  # a bare year is too vague to remind about


def thesis_due(theses, today, reminded):
    out, keys = [], []
    for sym, th in (theses.get("theses") or {}).items():
        for c in th.get("checks", []):
            if c.get("status") not in ("open", "on track"):
                continue
            d = period_start(c.get("when", ""))
            key = "%s|%s|%s" % (sym, c["what"], c.get("when", ""))
            if not d or key in reminded:
                continue
            if d <= today + datetime.timedelta(days=7):
                out.append("**%s** %s (%s)" % (sym, c["what"], "due " + nice(d) if d > today else "due now"))
                keys.append(key)
    return out, keys


def health(prices_date, today):
    """Warnings when a data job looks stale."""
    from common import last_complete_session
    want = last_complete_session().isoformat()
    warn = []
    if prices_date and prices_date < want:
        warn.append("Research Deck prices stop at %s (expected %s): check its Actions tab." % (prices_date, want))
    latest = read_json(os.path.join(os.path.dirname(ALERTS), "latest.json")) or {}
    if latest.get("as_of", "") < want:
        warn.append("ZycaScan's last scan is %s (expected %s)." % (latest.get("as_of") or "missing", want))
    live = read_json(os.path.join(os.path.dirname(ALERTS), "research", "live.json")) or {}
    if live.get("asof") != today.isoformat():
        warn.append("The numbers refresh did not run today (last %s)." % (live.get("asof") or "never"))
    elif live.get("failed"):
        warn.append("Numbers refresh failed for %d stocks: %s." % (len(live["failed"]), ", ".join(live["failed"][:12])))
    fil = read_json(os.path.join(os.path.dirname(ALERTS), "research", "filings.json"))
    if os.environ.get("SEC_CONTACT") and (not fil or fil.get("asof") != today.isoformat()):
        warn.append("The SEC filing watch did not run today.")
    return warn


def chunk(name, lines, limit=1000):
    """Discord field values are limited to 1024 characters."""
    lines = list(lines)
    while lines and len("\n".join(lines)) > limit:
        lines = lines[:-2] + ["... and more on the site"]
    return {"name": name, "value": "\n".join(lines)} if lines else None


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

    lib, theses = get("library.json"), get("theses.json")
    live = read_json(os.path.join(os.path.dirname(ALERTS), "research", "live.json")) or {}
    fil = read_json(os.path.join(os.path.dirname(ALERTS), "research", "filings.json")) or {}

    # (1) research that went out of date since the last digest
    was = state.get("fresh", {})
    now_fresh = {s: r.get("fresh") for s, r in (live.get("rows") or {}).items() if r.get("fresh")}
    stale = [s for s, f in sorted(now_fresh.items()) if f != "current" and was.get(s) != f]
    stale_lines = ["**%s** %s" % (s, "reported a new quarter (%s) after our research (%s)" % (live["rows"][s].get("q"), live["rows"][s].get("research_q"))
                                   if now_fresh[s] == "new results" else "announced results; our research predates them") for s in stale]
    changed = [s for s, r in sorted((live.get("rows") or {}).items()) if r.get("changed") and r.get("checked") == today.isoformat()
               and r.get("changed") != (state.get("changed", {}) or {}).get(s)]
    chk_lines = ["**%s** beginner checklist now %d/5 (was %s): %s changed" % (s, live["rows"][s]["yes"], live["rows"][s].get("yes_research"),
                 ", ".join({"fina": "financially strong", "grow": "growing", "reas": "reasonably valued"}[k] for k in live["rows"][s]["changed"])) for s in changed]
    # (3) new SEC filings
    fl = [f for f in fil.get("new", []) if f.get("flag") in ("high", "watch") or f.get("form") in ("8-K", "10-Q", "10-K", "20-F", "6-K")]
    fl.sort(key=lambda f: ({"high": 0, "watch": 1}.get(f["flag"], 2), f["sym"]))
    fil_lines = ["%s**%s** %s %s: %s" % ("⚠️ " if f["flag"] == "high" else "", f["sym"], f["form"], f["date"],
                 "; ".join(f.get("labels") or []) or "filing") for f in fl]
    # notable insider buying: open-market purchases of $100k+ not made under a pre-set plan
    nb = [x for x in fil.get("new_buys", []) if x.get("value", 0) >= 100000 and not x.get("planned")]
    nb.sort(key=lambda x: -x["value"])
    ins_lines = ["**%s** %s (%s) bought %s on %s" % (x["sym"], x["owner"], x["role"], money(x["value"]), x["date"]) for x in nb]
    # earnings reactions measured since the last digest
    er = read_json(os.path.join(os.path.dirname(ALERTS), "research", "earnings.json")) or {}
    er_lines = []
    for x in sorted(er.get("new", []), key=lambda x: -abs(x["move"])):
        big = abs(x["move"]) >= 1.5 * x["avg_abs"] if x.get("avg_abs") else False
        er_lines.append("%s**%s** reported %s (%s): %+.1f%% on %s vs a typical ±%.1f%%%s" % (
            "⚡ " if big else "", x["sym"], x["date"], x["timing"], x["move"] * 100, x["session"], x["avg_abs"] * 100,
            "" if x.get("spx") is None else " (S&P 500 %+.1f%%)" % (x["spx"] * 100)))
    # (6) your own price levels, (7) thesis checkpoints coming due
    lvl_lines = level_hits(lib, prices) if price_date > state.get("price_date", "") else []
    due_lines, due_keys = thesis_due(theses, today, set(state.get("reminded", [])))
    # (4) health
    warn_lines = health(price_date, today)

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

    for f in (chunk("Your price levels", lvl_lines), chunk("New SEC filings", fil_lines), chunk("Insider buying ($100k+, open market)", ins_lines), chunk("Earnings reactions", er_lines),
              chunk("Research out of date (needs a refresh)", stale_lines), chunk("Checklist changes with new numbers", chk_lines),
              chunk("Thesis checkpoints coming due", due_lines), chunk("⚠️ Data health", warn_lines)):
        if f:
            fields.append(f)

    if fields:
        payload = {"username": "Research Deck", "embeds": [{
            "title": "Research Deck: daily digest",
            "url": SITE + "/reports/catalyst-calendar.html",
            "color": 0x2433C8,
            "fields": fields,
            "footer": {"text": "From Research Deck (catalysts, DCF, theses), Yahoo Finance and SEC EDGAR. Not investment advice."}}]}
        sent = discord_post(payload, dry_run=a.dry_run)
        log("Digest: %d events, %d crossings, %d filings, %d stale, %d levels, %d due, %d warnings, posted=%s" % (
            len(ev), len(cr), len(fil_lines), len(stale_lines), len(lvl_lines), len(due_lines), len(warn_lines), sent))
    else:
        log("Nothing to report for %s." % today)
    if not a.dry_run:
        write_json(STATE, {"date": today.isoformat(), "price_date": price_date or state.get("price_date", ""),
                           "fresh": now_fresh or was, "reminded": sorted(set(state.get("reminded", [])) | set(due_keys)),
                           "changed": {s: r.get("changed") for s, r in (live.get("rows") or {}).items() if r.get("changed")}})


if __name__ == "__main__":
    main()
