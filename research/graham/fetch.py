"""Download prices + point-in-time-tagged fundamentals from EODHD into data_cache/panel_*.parquet.
Universe includes DELISTED common stocks (EODHD exchange-symbol-list?delisted=1) to cut survivorship bias.
US is a fixed-seed random sample (API budget); Canada is the full TSX + TSXV common-stock list.
India: not in this EODHD plan (NSE 404) -> documented, skipped."""
import json, os, random, sys, time
from concurrent.futures import ThreadPoolExecutor
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eodhd

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data_cache")
US_SAMPLE = int(os.environ.get("US_SAMPLE", "3000"))
SEED = 20261216

BS = ["totalCurrentAssets", "totalCurrentLiabilities", "totalLiab", "totalAssets", "longTermDebt",
      "totalStockholderEquity", "intangibleAssets", "goodWill", "preferredStockTotalEquity", "cash",
      "inventory", "netReceivables", "commonStockSharesOutstanding", "shortLongTermDebtTotal"]
IS = ["totalRevenue", "netIncome", "netIncomeApplicableToCommonShares", "ebit", "incomeBeforeTax",
      "interestExpense", "discontinuedOperations", "extraordinaryItems", "nonRecurring"]
CF = ["totalCashFromOperatingActivities", "capitalExpenditures", "dividendsPaid", "salePurchaseOfStock",
      "issuanceOfCapitalStock"]


def universe(ex):
    rows = []
    for dl in ("0", "1"):
        st, d = eodhd.get(f"exchange-symbol-list/{ex}", {"delisted": dl})
        if st == 200 and isinstance(d, list):
            for r in d:
                if (r.get("Type") or "").lower() == "common stock":
                    rows.append({"code": r["Code"], "name": r.get("Name"), "exch": r.get("Exchange"),
                                 "cur": r.get("Currency"), "delisted": dl == "1"})
    u = pd.DataFrame(rows).drop_duplicates("code")
    return u


def num(x):
    try:
        v = float(x); return v if np.isfinite(v) else np.nan
    except Exception:
        return np.nan


def one(sym):
    st, p = eodhd.get(f"eod/{sym}", {"from": "1990-01-01"}, cache=False)
    px = None
    if st == 200 and isinstance(p, list) and len(p) > 60:
        px = pd.DataFrame(p)[["date", "open", "close", "adjusted_close", "volume"]]
        px["sym"] = sym
    fr = []
    st, f = eodhd.get(f"fundamentals/{sym}", {}, cache=False)
    meta = {}
    if st == 200 and isinstance(f, dict):
        fin = f.get("Financials") or {}
        for freq in ("yearly", "quarterly"):
            b = (fin.get("Balance_Sheet") or {}).get(freq) or {}
            i = (fin.get("Income_Statement") or {}).get(freq) or {}
            c = (fin.get("Cash_Flow") or {}).get(freq) or {}
            for per in set(b) | set(i):
                rb, ri, rc = b.get(per, {}), i.get(per, {}), c.get(per, {})
                row = {"sym": sym, "freq": freq[0], "period": per,
                       "filing_date": rb.get("filing_date") or ri.get("filing_date"),
                       "cur": rb.get("currency_symbol") or ri.get("currency_symbol")}
                for k in BS: row[k] = num(rb.get(k))
                for k in IS: row[k] = num(ri.get(k))
                for k in CF: row[k] = num(rc.get(k))
                fr.append(row)
        meta = {"sym": sym, "sector": (f.get("General") or {}).get("Sector"),
                "industry": (f.get("General") or {}).get("Industry")}
    st, dv = eodhd.get(f"div/{sym}", {"from": "1990-01-01"}, cache=False)
    divs = [{"sym": sym, "date": r["date"], "value": num(r.get("unadjustedValue", r.get("value")))}
            for r in dv] if st == 200 and isinstance(dv, list) else []
    return px, fr, meta, divs


def build(mkt, ex_list, suffix_of, sample=None):
    if os.path.exists(f"{OUT}/fund_{mkt}.parquet") and len(pd.read_parquet(f"{OUT}/fund_{mkt}.parquet")) > 5000 and os.environ.get("REFETCH") != "1":
        print(f"{mkt}: cached panel present, skipping download", flush=True); return {"cached": True}
    u = pd.concat([universe(e) for e in ex_list])
    if mkt == "US":
        u = u[u.exch.isin(["NYSE", "NASDAQ", "NYSE MKT", "NYSE ARCA", "AMEX", "BATS"])]
    u = u.drop_duplicates("code").sort_values("code")
    if sample and len(u) > sample:
        u = u.sample(sample, random_state=SEED).sort_values("code")
    syms = [suffix_of(r) for r in u.itertuples()]
    print(f"{mkt}: universe {len(u)} (delisted {int(u.delisted.sum())})", flush=True)
    P, F, M, D = [], [], [], []
    t0 = time.time()
    with ThreadPoolExecutor(8) as ex:
        for n, (px, fr, meta, dv) in enumerate(ex.map(one, syms)):
            if px is not None: P.append(px)
            F += fr; D += dv
            if meta: M.append(meta)
            if n % 250 == 0: print(f"  {n}/{len(syms)} {time.time()-t0:.0f}s calls={eodhd.CALLS['n']}", flush=True)
    os.makedirs(OUT, exist_ok=True)
    pd.concat(P).to_parquet(f"{OUT}/prices_{mkt}.parquet")
    pd.DataFrame(F).to_parquet(f"{OUT}/fund_{mkt}.parquet")
    pd.DataFrame(M).to_parquet(f"{OUT}/meta_{mkt}.parquet")
    pd.DataFrame(D).to_parquet(f"{OUT}/divs_{mkt}.parquet")
    u.to_parquet(f"{OUT}/universe_{mkt}.parquet")
    return {"universe": len(u), "delisted_in_universe": int(u.delisted.sum()), "with_prices": len(P),
            "fund_rows": len(F), "with_fund": len({r['sym'] for r in F})}


def main():
    info = {}
    info["CA"] = build("CA", ["TO", "V"], lambda r: f"{r.code}.{'V' if r.exch in ('V','TSXV') else 'TO'}")
    info["US"] = build("US", ["US"], lambda r: f"{r.code}.US", sample=US_SAMPLE)
    for b in ["XIU.TO", "XBB.TO", "XSB.TO", "SPY.US", "AGG.US", "IEF.US", "VEQT.TO", "XIC.TO"]:
        st, p = eodhd.get(f"eod/{b}", {"from": "1990-01-01"})
        if st == 200 and isinstance(p, list):
            df = pd.DataFrame(p); df["sym"] = b; df.to_parquet(f"{OUT}/bench_{b.replace('.','_')}.parquet")
    info["api_calls_this_run"] = eodhd.CALLS["n"]
    os.makedirs(f"{HERE}/results", exist_ok=True)
    json.dump(info, open(f"{HERE}/results/data_fetch_summary.json", "w"), indent=1)
    print(info)


if __name__ == "__main__":
    main()
