#!/usr/bin/env python3
"""Watch SEC EDGAR for new filings by the Research Deck stocks.

    SEC_CONTACT="you@example.com" python scripts/sec_watch.py [--days 60] [--only NVDA,QMCO]

The SEC asks automated tools to identify themselves with a contact email in the
User-Agent header. Set it in the SEC_CONTACT environment variable (a GitHub Actions
secret), never in the code: this repository is public. Without it the script exits.

Writes data/research/filings.json with each stock's filings from the last --days days:
8-K (with plain-English item labels), 10-Q, 10-K, foreign 6-K / 20-F / 40-F, late-filing
notices (NT 10-Q / NT 10-K), share registrations and prospectuses (S-1, S-3, 424B),
and 13D activist stakes. 'new' lists filings first seen in this run.
Form 4 insider filings from the last --insider-days days are read once each (cached in
the file) and summarised per stock: open-market buys (code P) and sales (code S), with
whether sales were pre-planned under a 10b5-1 plan. 'new_buys' lists new open-market buys.
'earnings_dates' lists every results release (8-K item 2.02) with its acceptance time, used by
earnings_reactions.py.
Uses data.sec.gov's public JSON (at most about 8 requests a second). Standard library only.
"""
import argparse
import datetime
import gzip
import json
import os
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

from common import DATA, log, parse_now, read_json, to_eastern, write_json

OUT = os.path.join(DATA, "research", "filings.json")
SRC = os.environ.get("RESEARCH_DECK_RAW", "https://raw.githubusercontent.com/ZycaZel/Research-Deck/main")
ITEMS = {
    "1.01": "Material agreement", "1.02": "Material agreement ended", "1.03": "Bankruptcy",
    "1.05": "Cybersecurity incident", "2.01": "Acquisition or sale completed", "2.02": "Results of operations",
    "2.03": "New debt or obligation", "2.04": "Debt acceleration", "2.05": "Restructuring or exit costs",
    "2.06": "Impairment", "3.01": "Delisting notice or listing transfer", "3.02": "Unregistered share sale",
    "3.03": "Change to shareholder rights", "4.01": "Auditor change", "4.02": "Prior financials no longer reliable",
    "5.01": "Change of control", "5.02": "Director or officer change", "5.03": "Charter or bylaw change",
    "5.07": "Shareholder vote results", "7.01": "Regulation FD disclosure", "8.01": "Other events",
    "9.01": "Financial statements and exhibits",
}
HIGH_ITEMS = {"1.03", "1.05", "2.04", "2.06", "3.01", "4.01", "4.02", "5.01", "5.02"}
FORMS = {"8-K", "8-K/A", "10-Q", "10-Q/A", "10-K", "10-K/A", "6-K", "20-F", "40-F", "NT 10-Q", "NT 10-K",
         "S-1", "S-3", "S-3ASR", "SC 13D", "SC 13D/A"}
HIGH_FORMS = {"NT 10-Q", "NT 10-K", "10-K/A", "10-Q/A", "8-K/A"}
DILUTION_FORMS = {"S-1", "S-3", "S-3ASR"}


def ua():
    contact = os.environ.get("SEC_CONTACT", "").strip()
    return ("ResearchDeck personal research tool %s" % contact) if contact else ""


def get(url, agent):
    req = urllib.request.Request(url, headers={"User-Agent": agent, "Accept-Encoding": "gzip", "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (429, 503):
                time.sleep(2 + attempt * 3)
                continue
            raise
    raise RuntimeError("SEC kept refusing %s" % url)


def label(form, items):
    labels = [ITEMS.get(i, "Item " + i) for i in items if i != "9.01"]
    if form in ("10-Q", "10-K", "20-F", "40-F"):
        labels.insert(0, "Quarterly report" if form == "10-Q" else "Annual report")
    elif form.startswith("NT "):
        labels.insert(0, "Late filing notice")
    elif form in DILUTION_FORMS:
        labels.insert(0, "Share registration (possible new shares)")
    elif form.startswith("424B"):
        labels.insert(0, "Prospectus (share or debt sale)")
    elif form.startswith("SC 13D"):
        labels.insert(0, "Activist or large stake (13D)")
    elif form == "6-K":
        labels.insert(0, "Foreign issuer report")
    return labels


def flag(form, items):
    if form in HIGH_FORMS or any(i in HIGH_ITEMS for i in items):
        return "high"
    if form in DILUTION_FORMS or form.startswith("424B") or form.startswith("SC 13D") or "3.02" in items:
        return "watch"
    return "normal"


def get_text(url, agent):
    req = urllib.request.Request(url, headers={"User-Agent": agent, "Accept-Encoding": "gzip"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (429, 503):
                time.sleep(2 + attempt * 3)
                continue
            raise
    raise RuntimeError("SEC kept refusing %s" % url)


def norm(s):
    return "".join(ch for ch in s.lower() if ch.isalnum())


def parse_form4(xml):
    """Open-market purchases (code P) and sales (code S) from a Form 4 XML document."""
    root = ET.fromstring(xml)
    v = lambda el, path: (el.findtext(path) or "").strip()
    owner = v(root, "reportingOwner/reportingOwnerId/rptOwnerName")
    try:
        issuer = int(v(root, "issuer/issuerCik") or 0) or None   # the company whose shares were traded
    except ValueError:
        issuer = None
    rel = root.find("reportingOwner/reportingOwnerRelationship")
    role = []
    if rel is not None:
        if v(rel, "isDirector") in ("1", "true"):
            role.append("Director")
        if v(rel, "isOfficer") in ("1", "true"):
            role.append(v(rel, "officerTitle") or "Officer")
        if v(rel, "isTenPercentOwner") in ("1", "true"):
            role.append("10% owner")
    planned = v(root, "aff10b5One") in ("1", "true") or "10b5-1" in " ".join(
        (f.text or "") for f in root.findall("footnotes/footnote"))
    out = []
    for tx in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = v(tx, "transactionCoding/transactionCode")
        if code not in ("P", "S"):
            continue
        try:
            sh = float(v(tx, "transactionAmounts/transactionShares/value") or 0)
            px = float(v(tx, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        out.append({"date": v(tx, "transactionDate/value")[:10], "code": code, "shares": sh, "price": px,
                    "value": round(sh * px), "owner": owner.title(), "role": ", ".join(role) or "Insider", "planned": planned, "issuer": issuer})
    return out


def insider_summary(trades, since):
    tr = [x for x in trades if x["date"] >= since]
    buys = [x for x in tr if x["code"] == "P"]
    sells = [x for x in tr if x["code"] == "S"]
    sv = sum(x["value"] for x in sells)
    return {"since": since, "buy_value": sum(x["value"] for x in buys), "buy_n": len(buys), "sell_value": sv, "sell_n": len(sells),
            "planned_sell_share": (sum(x["value"] for x in sells if x["planned"]) / sv) if sv else None,
            "recent": sorted(tr, key=lambda x: x["date"], reverse=True)[:8]}


def main():
    ap = argparse.ArgumentParser(description="SEC filing watch")
    ap.add_argument("--days", type=int, default=60)
    ap.add_argument("--only")
    ap.add_argument("--insider-days", type=int, default=90)
    ap.add_argument("--max-form4", type=int, default=40, help="Form 4 documents read per stock and run")
    a = ap.parse_args()
    agent = ua()
    if not agent:
        log("SEC_CONTACT is not set; skipping the SEC filing watch.")
        return
    today = to_eastern(parse_now(None)).date()
    since = (today - datetime.timedelta(days=a.days)).isoformat()
    req = urllib.request.Request(SRC + "/data/scores.json", headers={"User-Agent": "research-deck"})
    with urllib.request.urlopen(req, timeout=60) as r:
        scores = json.load(r)
    syms = a.only.upper().split(",") if a.only else sorted(scores["rows"])
    tickers = get("https://www.sec.gov/files/company_tickers.json", agent)
    cik = {}
    for v in tickers.values():
        cik.setdefault(str(v["ticker"]).upper().replace(".", "-"), int(v["cik_str"]))
    old = read_json(OUT) or {}
    seen = set(old.get("seen", []))
    rows, new, missing, failed = {}, [], [], []
    ins_since = (today - datetime.timedelta(days=a.insider_days)).isoformat()
    cache = old.get("form4") or {}   # accession -> parsed trades (so each Form 4 is read once)
    insiders, new_buys, cur4, earn = {}, [], set(), {}
    for sym in syms:
        c = cik.get(sym) or cik.get(sym.replace("-", ""))
        if not c:
            missing.append(sym)
            continue
        try:
            doc = get("https://data.sec.gov/submissions/CIK%010d.json" % c, agent)
        except Exception as e:  # noqa: BLE001
            log("%s: %s" % (sym, e))
            failed.append(sym)
            rows[sym] = (old.get("rows") or {}).get(sym, [])
            continue
        rec = (doc.get("filings") or {}).get("recent") or {}
        out = []
        trades, read = [], 0
        # every results release (8-K item 2.02) in the filing history, with the exact time it was accepted
        earn[sym] = [{"date": rec["filingDate"][i], "accepted": (rec.get("acceptanceDateTime") or [""] * (i + 1))[i], "acc": rec["accessionNumber"][i]}
                     for i, f in enumerate(rec.get("form", [])) if f in ("8-K", "8-K/A") and "2.02" in (rec.get("items", [""] * (i + 1))[i] or "")]
        for i, form in enumerate(rec.get("form", [])):
            d = rec["filingDate"][i]
            if form == "4" and d >= ins_since:
                acc = rec["accessionNumber"][i]
                cur4.add(acc)
                if acc not in cache and read < a.max_form4:
                    doc_path = rec["primaryDocument"][i].split("/")[-1]  # drop the xsl rendering folder
                    try:
                        cache[acc] = parse_form4(get_text("https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (c, acc.replace("-", ""), doc_path), agent))
                        if old:
                            new_buys.extend(dict(x, sym=sym) for x in cache[acc] if x["code"] == "P" and x.get("issuer") in (None, c))
                    except Exception as e:  # noqa: BLE001
                        log("%s Form 4 %s: %s" % (sym, acc, e))
                        cache[acc] = []
                    read += 1
                    time.sleep(0.13)
                # a company's filing list also holds Form 4s it files as an owner of OTHER companies
                # (Berkshire buying another stock): keep only trades in this company's own shares
                own = norm(doc.get("name") or "")[:12]
                trades.extend(x for x in cache.get(acc, []) if (x.get("issuer") == c) or (x.get("issuer") is None and not (own and norm(x.get("owner", "")).startswith(own))))
                continue
            if d < since:
                if d < ins_since:
                    break
                continue
            if form not in FORMS and not form.startswith("424B"):
                continue
            items = [x.strip() for x in (rec.get("items", [""] * (i + 1))[i] or "").split(",") if x.strip()]
            acc = rec["accessionNumber"][i]
            url = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (c, acc.replace("-", ""), rec["primaryDocument"][i])
            f = {"date": d, "form": form, "items": items, "labels": label(form, items), "flag": flag(form, items), "url": url, "acc": acc}
            out.append(f)
            if acc not in seen and old:
                new.append(dict(f, sym=sym))
            seen.add(acc)
        rows[sym] = out
        insiders[sym] = insider_summary(trades, ins_since)
        time.sleep(0.13)
    keep = {k: cache[k] for k in cur4 if k in cache}  # Form 4s still in the window, so they are not fetched again
    write_json(OUT, {"asof": today.isoformat(), "since": since, "rows": rows, "new": new, "missing": missing,
                     "insiders": insiders, "new_buys": new_buys, "form4": keep, "earnings_dates": earn,
                     "failed": failed, "seen": sorted(seen)[-5000:],
                     "note": "Filings from SEC EDGAR. Labels are the 8-K item titles in plain English."}, compact=True)
    log("filings.json: %d stocks, %d new filings, %d not on EDGAR (%s), %d failed" % (
        len(rows), len(new), len(missing), ", ".join(missing), len(failed)))


if __name__ == "__main__":
    main()
