"""Shadow (paper-only) portfolios: live-style VMM vs 'calm + residual momentum' VMM.
No broker, no orders. Runs after the close; state in results/vmm_shadow/.
Backtest basis: Stock project doc claude/vmm-calm-portfolio-backtest-2026-12-09.md
Rules (both books): month-end signal, XIU > 200d, TSX $1-100, 60d median $vol >= $300k, close > 200d,
top 10% 12m return. 10 equal slots, ranked by 12m return, buy at next run's close.
Exit daily: 28% below peak close or close < 200d. Cost 0.5% per side.
CALM book keeps only picks with 60d volatility in the calmer half of that month's picks AND
residual momentum (vs XIU, beta-adjusted, 12-1 month, scaled by residual vol) in the top half.
"""
import json, os, sys, datetime as dt
import re
import numpy as np, pandas as pd, yfinance as yf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import stock_filter as sf  # same stock-only universe as the live bot
FUND = re.compile(r"Fund|Pool|Portfolio|Class\b|Alternative|Bond|Yield|Savings|Target 20|Split|"
                  r"Income Trust|Private|Mint|Trust Units|Corton|Arbitrage|Long Short|Market Neutral|ETF|"
                  r"Leveraged|Inverse|Daily|Bull|Bear|2x|3x", re.I)
EXCLUDE = {t.strip().upper() for t in os.environ.get("VMM_EXCLUDE", "LCFS.TO,TWM.TO").split(",") if t.strip()}
DIR = os.path.join(ROOT, "results", "vmm_shadow"); os.makedirs(DIR, exist_ok=True)
STATE = os.path.join(DIR, "state.json"); START_CASH = 10000.0; SLOTS = 10; COST = 0.005

def load_prices():
    tk = [t for t in json.load(open(os.path.join(ROOT, "universe_tickers.json")))
          if t.endswith(".TO") and "-" not in t and "UN" not in t and t.upper() not in EXCLUDE
          and sf.is_stock(t) and (sf.company(t) or "") and not FUND.search(sf.company(t) or "")] + ["XIU.TO"]
    frames = []
    for i in range(0, len(tk), 200):
        d = yf.download(tk[i:i+200], period="2y", progress=False, auto_adjust=True, threads=True)
        frames.append(d[["Close", "Volume"]])
    P = pd.concat(frames, axis=1)
    C = P["Close"].loc[:, lambda x: ~x.columns.duplicated()]
    V = P["Volume"].loc[:, lambda x: ~x.columns.duplicated()]
    return C.dropna(how="all"), V

def signals(C, V):
    xiu = C["XIU.TO"]; S = C.drop(columns="XIU.TO"); Vs = V.reindex(columns=S.columns)
    d = S.index[-1]
    if not xiu.iloc[-1] > xiu.rolling(200).mean().iloc[-1]: return [], []
    R = S.pct_change(fill_method=None); xr = xiu.pct_change()
    r12 = S.iloc[-1] / S.iloc[-253] - 1
    ok = S.iloc[-1].between(1, 100) & ((S * Vs).iloc[-60:].median() >= 3e5) & \
         (S.iloc[-1] > S.iloc[-200:].mean()) & r12.notna() & (S.iloc[-253:].notna().sum() > 240)
    r = r12[ok]
    if len(r) < 10: return [], []
    picks = r[r >= r.quantile(.9)].sort_values(ascending=False)
    W = R[picks.index].iloc[-252:]; X = xr.iloc[-252:]
    beta = W.apply(lambda s: s.cov(X) / X.var())
    res = W - np.outer(X.values, beta.values)
    rmom = res.iloc[:-21].sum() / res.iloc[:-21].std()
    vol = R[picks.index].iloc[-60:].std()
    calm = picks[(vol.rank(pct=True) <= .5) & (rmom.rank(pct=True) > .5)]
    return list(picks.index), list(calm.index)

def book_step(b, C, buy_list, park=False):
    px = C.iloc[-1]; s200 = C.iloc[-200:].mean()
    x = float(px["XIU.TO"])
    if park and b.get("xiu_last") and not np.isnan(x):   # idle cash rides XIU (backtest: +3 pts/yr, deeper drawdown)
        b["cash"] *= x / b["xiu_last"]
    b["xiu_last"] = x
    for t in list(b["pos"]):
        p = px.get(t)
        if p is None or np.isnan(p): continue
        pos = b["pos"][t]; pos["peak"] = max(pos["peak"], p)
        if p <= pos["peak"] * .72 or p < s200[t]:
            b["cash"] += pos["sh"] * p * (1 - COST)
            b["log"].append(f"{C.index[-1].date()} SELL {t} @ {p:.2f} ({p/pos['entry']-1:+.1%})"); del b["pos"][t]
    val = b["cash"] + sum(v["sh"] * px.get(t, v["peak"]) for t, v in b["pos"].items())
    for t in buy_list:
        if len(b["pos"]) >= SLOTS: break
        p = px.get(t)
        if t in b["pos"] or p is None or np.isnan(p): continue
        amt = min(val / SLOTS, b["cash"])
        if amt < val / SLOTS * .5: break
        b["pos"][t] = {"sh": amt * (1 - COST) / p, "entry": float(p), "peak": float(p), "date": str(C.index[-1].date())}
        b["cash"] -= amt; b["log"].append(f"{C.index[-1].date()} BUY {t} @ {p:.2f}")
    b["value"] = round(b["cash"] + sum(v["sh"] * px.get(t, v["peak"]) for t, v in b["pos"].items()), 2)
    b["hist"].append([str(C.index[-1].date()), b["value"]])

def main():
    st = json.load(open(STATE)) if os.path.exists(STATE) else {
        "started": None, "last_date": None, "pending": {"live": [], "calm": []}, "signal_month": None,
        "books": {k: {"cash": START_CASH, "pos": {}, "log": [], "hist": [], "value": START_CASH} for k in ("live", "calm", "calm_park")}}
    C, V = load_prices()
    last = str(C.index[-1].date())
    if st["last_date"] == last: print("already ran for", last); return
    st["started"] = st["started"] or last
    st["books"].setdefault("calm_park", {"cash": START_CASH, "pos": {}, "log": [], "hist": [], "value": START_CASH})
    st["pending"].setdefault("calm_park", st["pending"].get("calm", []))
    for k in ("live", "calm", "calm_park"): book_step(st["books"][k], C, st["pending"][k], park=(k == "calm_park"))
    st["pending"] = {"live": [], "calm": [], "calm_park": []}
    nxt = C.index[-1] + pd.offsets.BDay(1)
    if nxt.month != C.index[-1].month or st["signal_month"] is None:   # month-end (or first run): new signals
        live, calm = signals(C, V)
        st["pending"] = {"live": live, "calm": calm, "calm_park": calm}; st["signal_month"] = last[:7]
    st["last_date"] = last
    json.dump(st, open(STATE, "w"), indent=1)
    L = [f"# VMM shadow books (paper only) - {last}", f"Started {st['started']} with ${START_CASH:,.0f} each.", "",
         "| Book | Value | Return | Positions |", "|---|---|---|---|"]
    for k, b in st["books"].items():
        L.append(f"| {k} | ${b['value']:,.0f} | {b['value']/START_CASH-1:+.1%} | {', '.join(sorted(b['pos'])) or '-'} |")
    L += ["", "Pending buys next run: live " + (", ".join(st["pending"]["live"][:10]) or "-") +
          " | calm " + (", ".join(st["pending"]["calm"][:10]) or "-"), "", "## Recent trades"]
    for k, b in st["books"].items(): L += [f"- {k}: {x}" for x in b["log"][-10:]]
    open(os.path.join(DIR, "REPORT.md"), "w").write("\n".join(L)); print("\n".join(L))

if __name__ == "__main__": main()
