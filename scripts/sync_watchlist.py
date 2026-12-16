#!/usr/bin/env python3
"""Keep data/alerts/watchlist.txt in step with the stances in Research Deck.

    python scripts/sync_watchlist.py [--dry-run]

Lines you write above the marker are kept as they are. Below the marker the
script writes every ticker that has a 'bull' or 'watch' stance in Research
Deck's public library (https://github.com/ZycaZel/Research-Deck). Only public
stances are used, never portfolio positions.
"""
import argparse
import json
import os
import urllib.request

from common import ALERTS, UA, log

SRC = os.environ.get("RESEARCH_DECK_RAW", "https://raw.githubusercontent.com/ZycaZel/Research-Deck/main")
MARK = "# --- synced from Research Deck stances (bull, watch); edit above this line ---"
STANCES = {"bull", "watch"}


def main():
    ap = argparse.ArgumentParser(description="sync the alert list from Research Deck")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    req = urllib.request.Request(SRC + "/data/library.json", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        lib = json.load(r)
    synced = sorted({str(t.get("sym", "")).upper().replace(".", "-") for t in lib.get("tickers", [])
                     if t.get("stance") in STANCES and t.get("sym")})
    path = os.path.join(ALERTS, "watchlist.txt")
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except FileNotFoundError:
        text = ""
    head = text.split(MARK, 1)[0].rstrip("\n")
    manual = {ln.split("#", 1)[0].strip().upper() for ln in head.splitlines()}
    extra = [s for s in synced if s not in manual]
    out = head + "\n\n" + MARK + "\n" + "".join(s + "\n" for s in extra)
    if a.dry_run:
        print(out)
        return
    if out != text:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(out)
        log("Alert list: %d synced tickers (%s)." % (len(extra), ", ".join(extra)))
    else:
        log("Alert list unchanged.")


if __name__ == "__main__":
    main()
