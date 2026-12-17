"""Probe what the EODHD subscription actually returns. Writes API_ENTITLEMENT.md and
results/entitlement.json. Never writes the key. Also probes free fallbacks (SEC EDGAR)."""
import json, os, sys, urllib.request
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eodhd

HERE = os.path.dirname(os.path.abspath(__file__))


def shape(d):
    if isinstance(d, list):
        return f"list[{len(d)}]" + (f" first={json.dumps(d[0])[:160]}" if d else "")
    if isinstance(d, dict):
        return "dict keys=" + ",".join(list(d.keys())[:15])
    return "text: " + str(d)[:200]


PROBES = [
    ("user / plan", "user", {}),
    ("EOD prices TSX (RY.TO)", "eod/RY.TO", {"from": "1995-01-01"}),
    ("EOD prices US (AAPL.US)", "eod/AAPL.US", {"from": "1985-01-01"}),
    ("EOD prices NSE (RELIANCE.NSE)", "eod/RELIANCE.NSE", {"from": "1995-01-01"}),
    ("EOD delisted US (LEHMQ.US)", "eod/LEHMQ.US", {}),
    ("EOD delisted TSX (NT.TO Nortel)", "eod/NT.TO", {}),
    ("Fundamentals TSX (RY.TO)", "fundamentals/RY.TO", {}),
    ("Fundamentals US (AAPL.US)", "fundamentals/AAPL.US", {}),
    ("Fundamentals NSE (RELIANCE.NSE)", "fundamentals/RELIANCE.NSE", {}),
    ("Dividends (RY.TO)", "div/RY.TO", {"from": "1990-01-01"}),
    ("Splits (SHOP.TO)", "splits/SHOP.TO", {}),
    ("Earnings calendar", "calendar/earnings", {"symbols": "RY.TO,AAPL.US", "from": "2015-01-01", "to": "2016-01-01"}),
    ("Symbol list TO incl delisted", "exchange-symbol-list/TO", {"delisted": "1"}),
    ("Symbol list US incl delisted", "exchange-symbol-list/US", {"delisted": "1"}),
    ("Symbol list NSE", "exchange-symbol-list/NSE", {}),
    ("Exchanges list", "exchanges-list", {}),
    ("Bulk EOD TO one day", "eod-bulk-last-day/TO", {"date": "2010-06-01"}),
    ("Bulk fundamentals TO", "bulk-fundamentals/TO", {"limit": "5"}),
    ("Historical market cap (AAPL.US)", "historical-market-cap/AAPL.US", {"from": "2010-01-01"}),
    ("Bond/rates: Canada 10y (CA10Y.GBOND)", "eod/CA10Y.GBOND", {}),
    ("Bond ETF XBB.TO", "eod/XBB.TO", {}),
]


def main():
    rows, out = [], {}
    for name, path, p in PROBES:
        st, d = eodhd.get(path, p, cache=False)
        extra = ""
        if path.startswith("fundamentals") and isinstance(d, dict):
            fin = d.get("Financials", {})
            bs = fin.get("Balance_Sheet", {}).get("quarterly", {})
            ya = fin.get("Balance_Sheet", {}).get("yearly", {})
            ks = sorted(ya.keys())
            extra = f" | yearly BS {len(ya)} ({ks[0] if ks else '-'}..{ks[-1] if ks else '-'}), quarterly BS {len(bs)}"
            if ya:
                y0 = ya[ks[-1]]
                extra += f" | has filing_date={'filing_date' in y0}, fields: " + ",".join(list(y0.keys())[:12])
        if path == "user" and isinstance(d, dict):
            d = {k: d.get(k) for k in ("subscriptionType", "paymentMethod", "apiRequests", "dailyRateLimit", "apiRequestsDate", "extraLimit")}
            extra = " | " + json.dumps(d)
        ok = st == 200 and not (isinstance(d, (str,)) and ("error" in d.lower() or "forbidden" in d.lower()))
        if isinstance(d, dict) and set(d.keys()) & {"error", "message"} and len(d) <= 3:
            ok = False
        rows.append((name, st, ok, eodhd.scrub(shape(d) + extra)[:400]))
        out[name] = {"status": st, "ok": ok, "summary": rows[-1][3]}
        print(rows[-1][:3], flush=True)
    # SEC EDGAR (free, point-in-time 'filed' dates)
    try:
        r = urllib.request.urlopen(urllib.request.Request(
            "https://data.sec.gov/api/xbrl/companyfacts/CIK0000320193.json",
            headers={"User-Agent": "tsx-trader research contact@bikron.ca"}), timeout=60).read()
        j = json.loads(r); n = len(j.get("facts", {}).get("us-gaap", {}))
        rows.append(("SEC EDGAR companyfacts (AAPL)", 200, True, f"us-gaap concepts={n}, entries carry 'filed' date"))
    except Exception as e:
        rows.append(("SEC EDGAR companyfacts (AAPL)", -1, False, str(e)[:200]))
    out["SEC EDGAR"] = {"status": rows[-1][1], "ok": rows[-1][2], "summary": rows[-1][3]}
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    json.dump(out, open(os.path.join(HERE, "results", "entitlement.json"), "w"), indent=1)
    md = ["# EODHD API entitlement (measured, not assumed)", "",
          f"Probed by `research/graham/entitlement.py` in GitHub Actions. API calls made: {eodhd.CALLS['n']}. Key never logged.", "",
          "| Probe | HTTP | Usable | What came back |", "|---|---|---|---|"]
    for n, st, ok, s in rows:
        md.append(f"| {n} | {st} | {'yes' if ok else 'NO'} | {s.replace('|','/')} |")
    open(os.path.join(HERE, "API_ENTITLEMENT.md"), "w").write("\n".join(md) + "\n")


if __name__ == "__main__":
    main()
