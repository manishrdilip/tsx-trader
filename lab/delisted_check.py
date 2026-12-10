"""Calm-momentum recheck on EODHD data INCLUDING delisted TSX stocks (no survivorship bias).
Needs repo secret EODHD_API_KEY. Writes results/delisted_check/REPORT.md.
Books (same rules as Stock doc vmm-slots-parking-ranking-test-2026-12-09):
  live10: month-end top-10% 12m momentum, XIU>200d, $1-100, 60d median $vol>=300k, close>200d; 10 slots;
          exit 28% trail or close<200d; 0.5%/side.
  calm10: + keep picks with 60d vol in calmer half AND residual momentum in top half.
  calm10_park: calm10 with idle cash riding XIU.
Pass rule (set before running on EODHD): calm10_park beats live10 by >=3 pts CAGR overall, wins >=2 of the 3 periods,
and its max drawdown is no worse than live10's.
"""
import os, json, time, requests, numpy as np, pandas as pd
from concurrent.futures import ThreadPoolExecutor
KEY = os.environ["EODHD_API_KEY"]; OUT = "results/delisted_check"; os.makedirs(OUT, exist_ok=True)
B = "https://eodhd.com/api"

def symbols():
    rows = []
    for dl in (0, 1):
        r = requests.get(f"{B}/exchange-symbol-list/TO", params={"api_token": KEY, "fmt": "json", "delisted": dl}, timeout=60)
        rows += r.json()
    df = pd.DataFrame(rows)
    df = df[df.Type.eq("Common Stock")]
    return sorted(set(df.Code))

def eod(code):
    for _ in range(3):
        try:
            r = requests.get(f"{B}/eod/{code}.TO", params={"api_token": KEY, "fmt": "json", "from": "2005-01-01"}, timeout=60)
            j = r.json()
            if not isinstance(j, list) and code in ("RY", "XIU", "TD"):
                print("EODHD reply for", code, str(j)[:300])
            if isinstance(j, list) and j:
                d = pd.DataFrame(j); d.index = pd.to_datetime(d.date)
                return code, d.adjusted_close.astype(float), d.volume.astype(float)
            return code, None, None
        except Exception as e:
            if code in ("RY", "XIU"): print("fetch error", code, e)
            time.sleep(2)
    return code, None, None

def load():
    codes = symbols() + ["XIU"]
    print("symbols", len(codes))
    C, V = {}, {}
    with ThreadPoolExecutor(8) as ex:
        for code, c, v in ex.map(eod, codes):
            if c is not None and len(c) > 300: C[code + ".TO"] = c; V[code + ".TO"] = v
    print("series loaded:", len(C), "| XIU loaded:", "XIU.TO" in C)
    if len(C) < 100 or "XIU.TO" not in C: raise SystemExit("Too little EODHD data loaded - check key/plan")
    C = pd.DataFrame(C).sort_index(); C = C[C["XIU.TO"].notna()]   # trading days only (some series carry odd dates)
    V = pd.DataFrame(V).reindex(C.index)
    return C["2005":], V["2005":]

def picks(C, V):
    xiu = C["XIU.TO"]; S = C.drop(columns="XIU.TO"); Vs = V[S.columns]
    R = S.pct_change(fill_method=None); xr = xiu.pct_change()
    s200 = S.rolling(200).mean(); x200 = xiu.rolling(200).mean(); r12 = S / S.shift(252) - 1
    dv = (S * Vs).rolling(60).median(); vol = R.rolling(60).std()
    cov = R.rolling(252).cov(xr); beta = cov.div(xr.rolling(252).var(), axis=0)
    res = R.sub(beta.mul(xr, axis=0)); rmom = res.rolling(231).sum().shift(21) / res.rolling(231).std().shift(21)
    me = S.index.to_series().groupby(S.index.to_period("M")).last().values
    print("dates", S.index.min(), S.index.max(), "rows", len(S), "| XIU non-null", int(xiu.notna().sum()),
          "| median history per stock", int(S.notna().sum().median()))
    print("sample month-ends XIU>200d:", int(sum(bool(xiu[pd.Timestamp(d)] > x200[pd.Timestamp(d)]) for d in me)))
    out = {}
    for d in me:
        d = pd.Timestamp(d)
        if d < pd.Timestamp("2007-01-01") or not xiu[d] > x200[d]: continue
        ok = S.loc[d].between(1, 100) & (dv.loc[d] >= 3e5) & (S.loc[d] > s200.loc[d]) & r12.loc[d].notna()
        r = r12.loc[d][ok]
        if len(r) < 10: continue
        p = r[r >= r.quantile(.9)].sort_values(ascending=False)
        calm = (vol.loc[d, p.index].rank(pct=True) <= .5) & (rmom.loc[d, p.index].rank(pct=True) > .5)
        out[d] = (list(p.index), list(p.index[calm.values]))
    return out, s200

def sim(C, s200, sig, which, park=False, slots=10, cost=.005):
    idx = C.index; col = {c: i for i, c in enumerate(C.columns)}; Cv = C.values; Sv = s200.reindex(columns=C.columns).values
    xv = C["XIU.TO"].values; cash = 1.0; pos = {}; eq = []; start = idx.get_loc(min(sig))
    for i in range(start, len(idx)):
        if park and not np.isnan(xv[i]) and not np.isnan(xv[i-1]): cash *= xv[i] / xv[i-1]
        for t in list(pos):
            p = Cv[i, col[t]]; sh, pk = pos[t]
            if np.isnan(p): continue
            pk = max(pk, p); pos[t] = (sh, pk)
            if p <= pk * .72 or p < Sv[i, col[t]]:
                cash += sh * p * (1 - cost) - (sh * p * cost if park else 0); del pos[t]
        # delisted names: last price stays frozen; if no trade for 20 days, sell at last price
        for t in list(pos):
            if np.isnan(Cv[max(i-19, 0):i+1, col[t]]).all():
                sh, pk = pos[t]; lp = pd.Series(Cv[:i+1, col[t]]).dropna().iloc[-1]
                cash += sh * lp * (1 - cost); del pos[t]
        def lastp(t):
            s = Cv[max(i-30, 0):i+1, col[t]]; s = s[~np.isnan(s)]; return s[-1] if len(s) else pos[t][1]
        val = cash + sum(sh * lastp(t) for t, (sh, pk) in pos.items())
        prev = idx[i-1]
        if prev in sig:
            for t in sig[prev][which]:
                if len(pos) >= slots: break
                p = Cv[i, col[t]]
                if t in pos or np.isnan(p): continue
                amt = min(val / slots, cash)
                if amt < val / slots * .5: break
                pos[t] = (amt * (1 - cost - (cost if park else 0)) / p, p); cash -= amt
        eq.append(cash + sum(sh * lastp(t) for t, (sh, pk) in pos.items()))
    return pd.Series(eq, index=idx[start:])

def cagr(s):
    return ((s.iloc[-1] / s.iloc[0]) ** (365.25 / (s.index[-1] - s.index[0]).days) - 1) * 100

def main():
    C, V = load(); sig, s200 = picks(C, V)
    books = {"live10": sim(C, s200, sig, 0), "calm10": sim(C, s200, sig, 1), "calm10_park": sim(C, s200, sig, 1, park=True)}
    rows = {}
    for k, s in books.items():
        rows[k] = {"$350->": round(350 * s.iloc[-1]), "CAGR": round(cagr(s), 1), "maxDD": round((s / s.cummax() - 1).min() * 100, 1)}
        for a, b in [("2007", "2013"), ("2014", "2019"), ("2020", "2026")]: rows[k][f"{a}-{b[2:]}"] = round(cagr(s[a:b]), 1)
    T = pd.DataFrame(rows).T
    c, l = T.loc["calm10_park"], T.loc["live10"]
    ok = (c.CAGR - l.CAGR >= 3) and sum(c[p] > l[p] for p in ["2007-13", "2014-19", "2020-26"]) >= 2 and c.maxDD >= l.maxDD
    txt = (f"# Delisted-included recheck ({pd.Timestamp.now():%Y-%m-%d})\nUniverse: {C.shape[1]-1} TSX common stocks incl. delisted (EODHD).\n\n"
           + T.to_markdown() + f"\n\nPASS RULE (calm10_park: +3 pts CAGR, wins 2 of 3 periods, drawdown no worse): **{'PASS' if ok else 'FAIL'}**\n")
    open(f"{OUT}/REPORT.md", "w").write(txt); print(txt)

if __name__ == "__main__": main()
