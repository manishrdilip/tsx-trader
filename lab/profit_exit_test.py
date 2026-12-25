"""Profit-exit backtest for the live VMM bot (research only: no broker, no orders, no bot code touched).

Question (Dilip, 24 Dec 2026): does any profit exit beat today's rules, for the TFSA and RRSP settings?
  A today's rules        B sell half at +20%       C sell half at +30%
  D once up 15%, 28% trail becomes 12%             E once up 20%, never close at/below the buy price
  F sell everything at +25%

FIXED BEFORE THE FIRST RUN
  In-sample 2006-2015, out-of-sample (OOS) 2016 to today; each period starts fresh with cash.
  PASS = OOS return/drawdown above A AND OOS max drawdown no worse than A, on the STOCK money ($20,000 start, no
         deposits, spare cash earns nothing), 0.5% cost per side, profit exits never bought back (= the live 28% rule).
  Why stock money only: a development run on the survivors-only file showed that parking is one-way (the bot buys
         VFV/VEQT with spare cash and never sells it), so after 10 years ~98% of the simulated account is the ETF
         and no exit rule can be told apart. The full account as it runs is still reported. This choice was made
         before any run on the delisted-included data.
  Luck check for anything that passes: 20 runs with a random 10% of stocks removed; must beat A in >= 14 of 20.
  Everything else below (1% cost, re-buy rules, start years, full account, spare cash in the ETF, other thresholds) is for information.

Mirrors vmm_bot/plan.py + vmm_bot.yml as of 24 Dec 2026: signal on the close, morning order next session
(buy limit +1%, sell limit -3%), afternoon run reuses sale cash, whole shares, order cap, market guard, loss halt,
XIU>200d buy gate, top-10% buy, 200d / top-40% / 28%-trail sells, trail sales never re-bought.
  TFSA: 8 stocks, review Jan/Apr/Jul/Oct, 182-day hold (trail daily), buys at review or with $300+ cash, spare cash in VFV.
  RRSP: daily, 20 stocks, calm filter on, spare cash in VEQT.
Usage: python lab/profit_exit_test.py            (needs EODHD_API_KEY; data stays in memory, only results are written)
       python lab/profit_exit_test.py --parquet prices.parquet   (survivors-only file, for development)
"""
import json, os, re, sys, time
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor
import multiprocessing as mp
import numpy as np, pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import stock_filter as sf  # noqa: E402
FUND = re.compile(r"Fund|Pool|Portfolio|Class\b|Alternative|Bond|Yield|Savings|Target 20|Split|"
                  r"Income Trust|Private|Mint|Trust Units|Corton|Arbitrage|Long Short|Market Neutral", re.I)  # = plan.py
JUMP = 3.0     # a one-day move above +200% or below -85% is treated as a data error, using only data known that day
API = "https://eodhd.com/api"
RULES = {"A today's rules": None, "B half at +20%": ("half", .20), "C half at +30%": ("half", .30),
         "D 12% trail once +15%": ("trail", .15, .12), "E break-even once +20%": ("be", .20), "F sell all at +25%": ("all", .25)}
ACCT = {"TFSA": dict(slow=True, slots=8, calm=False, start=5000.0), "RRSP": dict(slow=False, slots=20, calm=True, start=700.0)}
IS, OOS = ("2006-01-01", "2015-12-31"), ("2016-01-01", "2099-01-01")
D = {}  # shared arrays


# ---------- data ----------
def _get(path, **q):
    import requests
    for k in range(4):
        try:
            r = requests.get(f"{API}/{path}", params={"api_token": os.environ["EODHD_API_KEY"], "fmt": "json", **q}, timeout=90)
            if r.status_code == 200: return r.json()
            if r.status_code == 404: return None
        except Exception:
            pass
        time.sleep(2 * (k + 1))
    return None


def _frame(sym):
    j = _get(f"eod/{sym}", **{"from": "2004-01-01"})
    if not isinstance(j, list) or len(j) < 260: return None
    d = pd.DataFrame(j); d.index = pd.to_datetime(d.date)
    return d[~d.index.duplicated(keep="last")]


def load_eodhd():
    rows = []
    for dl in (0, 1):
        for x in _get("exchange-symbol-list/TO", delisted=dl) or []:
            rows.append({**x, "dl": dl})
    S = pd.DataFrame(rows); S = S[S.Type.eq("Common Stock")]
    S = S[~S.Name.fillna("").str.contains(FUND) & ~S.Code.str.contains("-DB|-PF|-PR|-WT|-RT")]
    S = S[[sf.is_stock(c + ".TO") for c in S.Code]].drop_duplicates("Code")
    print("symbols:", len(S), "of which delisted:", int(S.dl.sum()), flush=True)
    with ThreadPoolExecutor(8) as ex:
        F = {c: d for c, d in zip(S.Code, ex.map(lambda c: _frame(c + ".TO"), S.Code)) if d is not None}
        X = dict(zip(["XIU", "VFV", "VEQT", "SPY", "EFA", "FX", "VIX"], ex.map(
            _frame, ["XIU.TO", "VFV.TO", "VEQT.TO", "SPY.US", "EFA.US", "USDCAD.FOREX", "VIX.INDX"])))
    meta = {"loaded": len(F), "delisted": int(sum(S.set_index("Code").dl.get(c, 0) for c in F)), "source": "EODHD incl. delisted"}
    fld = lambda n: pd.DataFrame({c: d[n].astype(float) for c, d in F.items()})
    raw, adj = fld("close"), fld("adjusted_close")
    k = (adj / raw.where(raw > 0))
    return build(X, raw, adj, fld("open") * k, fld("high") * k, fld("low") * k, fld("volume"), meta)


def load_parquet(p):
    d = pd.read_parquet(p, filters=[("Date", ">=", pd.Timestamp("2004-01-01")), ("market", "in", ["TSX", "BENCH"])]).drop_duplicates(["Date", "ticker"])
    d["ticker"] = d.ticker.astype(str)
    sp = {t: d[d.ticker == t].set_index("Date") for t in ("XIU.TO", "VFV.TO", "VEQT.TO")}
    for v in sp.values():
        v["adjusted_close"] = v.Close.astype(float); v["close"] = v.Close.astype(float); v["open"] = v.Open.astype(float)
    ok = [t for t in d.ticker.unique() if sf.is_stock(t) and sf.company(t) and not FUND.search(sf.company(t))
          and not any(x in t for x in ("-DB", "-PF", "-WT"))]
    d = d[d.ticker.isin(ok)]
    w = {n: d.pivot_table(index="Date", columns="ticker", values=n, observed=True).astype(float) for n in ("Open", "High", "Low", "Close", "Volume")}
    X = {"XIU": sp["XIU.TO"], "VFV": sp["VFV.TO"], "VEQT": sp["VEQT.TO"]}
    return build(X, w["Close"], w["Close"], w["Open"], w["High"], w["Low"], w["Volume"],
                 {"loaded": len(ok), "delisted": 0, "source": "survivors only (development)"})


def build(X, raw, adj, o, h, l, v, meta):
    xi = X["XIU"]; idx = xi.index[(xi.index.dayofweek < 5) & (xi.adjusted_close > 0)]   # real trading days only
    f = lambda a: a.reindex(index=idx, columns=raw.columns)
    adj = f(adj); adj = adj.where(adj > 0); raw = f(raw).where(adj.notna())
    o, h, l = (f(a).where(lambda z: z > 0) for a in (o, h, l))
    bar = adj.notna()
    o = o.fillna(adj).where(bar); h = h.fillna(adj).where(bar); l = l.fillna(adj).where(bar)
    h = np.maximum(h, np.maximum(o, adj)); l = np.minimum(l, np.minimum(o, adj))
    c5 = adj.ffill(limit=5)                                      # short gaps only; trading still needs a real bar
    rx = c5 / c5.shift(1); jump = (rx > JUMP) | (rx < .15)
    xc = xi.adjusted_close.reindex(idx).astype(float); xo = (xi.open * xi.adjusted_close / xi.close).reindex(idx).astype(float).fillna(xc)
    dv = (adj * f(v)).rolling(20).median()
    D.update(idx=idx, cols=list(raw.columns), O=o.values, H=h.values, L=l.values, C=adj.values, C5=c5.values, RAW=raw.ffill(limit=5).values,
             bar=bar.values, SMA=c5.rolling(200).mean().values, R12=(c5 / c5.shift(252) - 1).values,
             EL=((raw >= 1) & (raw <= 100) & (dv >= 3e5) & (bar.cumsum() >= 253) & ~jump.rolling(252, min_periods=1).max().astype(bool)).values,
             JUMP=jump.values, RET=c5.pct_change(fill_method=None).values, XC=xc.values, XR=xc.pct_change().values,
             XOK=(xc > xc.rolling(200).mean()).values, meta=meta)
    guard = (xo / xc.shift(1) - 1 <= -.02).values
    if X.get("VIX") is not None:
        vc = X["VIX"].close.astype(float).reindex(idx).ffill(); vo = X["VIX"].open.astype(float).reindex(idx).fillna(vc)
        guard = guard | (vo >= 30).values | (vo / vc.shift(1) - 1 >= .20).values
    D["DV"] = dv.values; D["GUARD"] = guard
    ret = lambda s: s.reindex(idx).ffill().pct_change()
    xr = xc.pct_change()
    if X.get("SPY") is not None:
        fx = X["FX"].close.astype(float).reindex(idx, method="ffill"); us = ret(X["SPY"].adjusted_close.astype(float).reindex(idx).ffill() * fx)
        ef = ret(X["EFA"].adjusted_close.astype(float).reindex(idx).ffill() * fx)
        pv, pq = us, .45 * us + .30 * xr + .25 * ef              # stand-ins before the ETFs existed
    else: pv, pq = xr, xr
    D["PARK"] = {"TFSA": np.cumprod(1 + ret(X["VFV"].adjusted_close.astype(float)).fillna(pv).fillna(0).values),
                 "RRSP": np.cumprod(1 + ret(X["VEQT"].adjusted_close.astype(float)).fillna(pq).fillna(0).values)}
    last = np.where(D["bar"], np.arange(len(idx))[:, None], -1); D["LASTBAR"] = np.maximum.accumulate(last, axis=0)
    print("days", idx[0].date(), idx[-1].date(), len(idx), "| stocks", raw.shape[1], "| jumps flagged", int(jump.values.sum()),
          "| guard days", int(np.nansum(guard)), flush=True)


def signals(drop=None):
    """Per day: ranked buys (strongest 12m first), calm subset, top-40% cut. Uses closes up to that day only."""
    EL = D["EL"] if drop is None else D["EL"] & ~drop
    R, C, S, RET, XR = D["R12"], D["C5"], D["SMA"], D["RET"], D["XR"]
    rk, cm, cut = [()] * len(R), [()] * len(R), np.full(len(R), np.nan)
    for i in range(253, len(R)):
        e = np.flatnonzero(EL[i] & np.isfinite(R[i]))
        if len(e) < 10: continue
        r = R[i, e]; q90, cut[i] = np.quantile(r, [.9, .6])
        p = e[(r >= q90) & (C[i, e] > S[i, e])]; p = p[np.argsort(-R[i, p], kind="stable")]
        rk[i] = tuple(p.tolist())
        if len(p) < 4: cm[i] = rk[i]; continue
        W = RET[i - 251:i + 1][:, p]; x = XR[i - 251:i + 1]
        xm = x - x.mean(); W0 = np.nan_to_num(W); beta = (xm[:, None] * (W0 - W0.mean(0))).sum(0) / (xm ** 2).sum()
        res = W0 - x[:, None] * beta; a = res[:-21]
        rm = a.sum(0) / a.std(0, ddof=1); vol = W0[-60:].std(0, ddof=1); n = len(p)
        pr = lambda z: pd.Series(z).rank(pct=True).values
        cm[i] = tuple(p[(pr(vol) <= .5) & (pr(rm) > .5)].tolist())
    return rk, cm, cut


# ---------- simulator ----------
def sim(sig, acct, rule, period, cost=.005, rebuy=None, mode="cash", start=20000.0, monthly=0.0):
    """rebuy: None = never re-buy a profit exit; N = wait N trading days (0 = from the next day).
    mode: cash = spare cash earns 0; sweep = spare cash earns the ETF return but stays available; live = one-way parking."""
    A = ACCT[acct]; rk, cm, cut = sig; cand = cm if A["calm"] else rk
    idx, O, H, L, C, C5, RAW, SMA, R12, BAR, LB = (D[k] for k in ("idx", "O", "H", "L", "C", "C5", "RAW", "SMA", "R12", "bar", "LASTBAR"))
    PK, GU, XOK, J = D["PARK"][acct], D["GUARD"], D["XOK"], D["JUMP"]
    i0 = max(int(idx.searchsorted(pd.Timestamp(period[0]))), 254); i1 = int(idx.searchsorted(pd.Timestamp(period[1]), side="right"))
    park = mode == "live"; cash = float(start or A["start"]); parked = 0.0; pos = {}; block = {}; hist = []; rets = []; closed = []; nord = 0
    V = cash; rev_m = None; pm = None; days = idx.values.astype("datetime64[D]").astype(int); mon = idx.month.values; ym = idx.year.values * 12 + mon
    for i in range(i0, i1):
        s = i - 1; dep = 0.0
        if mode == "sweep" and i > i0: cash *= PK[i] / PK[s]
        if pm is not None and ym[i] != pm: dep = monthly; cash += dep
        pm = ym[i]
        for t in list(pos):                                       # delisted / halted 20 days, or a data error
            p = pos[t]
            if i - LB[i, t] > 20 or J[i, t]:
                px = C5[s, t] if J[i, t] and np.isfinite(C5[s, t]) else C[LB[i, t], t]
                if J[i, t] and not np.isfinite(px): px = p["last"]
                got = p["u"] * px * (1 - cost); cash += got; p["got"] += got
                closed.append((p["got"] / p["paid"] - 1, p["pk"] / p["cost"] - 1, i - p["i"])); del pos[t]; block[t] = 10 ** 9
        for t, p in pos.items():
            if np.isfinite(C5[s, t]): p["last"] = C5[s, t]
            if BAR[s, t] and s >= p["i"]: p["pk"] = max(p["pk"], C[s, t])
        held = sum(p["u"] * p["last"] for p in pos.values()); eq = held + cash; tot = eq + parked * PK[s]
        hist.append(tot); halted = tot < .85 * max(hist[-6:])
        guard = bool(GU[i]) or halted
        m = ym[s]; review = (not A["slow"]) or (rev_m != m and mon[s] in (1, 4, 7, 10))
        if review: rev_m = m
        sold = set(); sells = []
        for t, p in pos.items():                                  # sell decisions from yesterday's close
            c = C[s, t]
            if not np.isfinite(c): continue
            g, mg = c / p["cost"] - 1, p["pk"] / p["cost"] - 1
            full = trail = prof = False; half = 0
            if c <= p["pk"] * .72: full = trail = True
            if c < SMA[s, t] or R12[s, t] < cut[s]:
                if not A["slow"] or (review and days[i] - days[p["i"]] >= 182): full = True
            if rule and not full:
                if rule[0] == "half" and not p["half"] and g >= rule[1]: half = p["sh"] // 2     # 1 share: keep it
                elif rule[0] == "trail" and mg >= rule[1] and c <= p["pk"] * (1 - rule[2]): full = prof = True
                elif rule[0] == "be" and mg >= rule[1] and c <= p["cost"]: full = prof = True
                elif rule[0] == "all" and g >= rule[1]: full = prof = True
            if full or half: sells.append((t, c, full, trail, prof, half))
        nkeep = len(pos) - sum(1 for z in sells if z[2])
        proceeds = 0.0
        for t, c, full, trail, prof, half in sells:
            if full: sold.add(t)
            if trail: block[t] = 10 ** 9
            elif prof: block[t] = 10 ** 9 if rebuy is None else i + rebuy
            if not BAR[i, t]: continue
            lim = c * .97; px = O[i, t] if O[i, t] >= lim else (lim if H[i, t] >= lim else None)
            if px is None: continue                               # limit missed: still held, retried tomorrow
            p = pos[t]; frac = 1.0 if full else half / p["sh"]
            got = p["u"] * frac * px * (1 - cost); proceeds += got; p["got"] += got; nord += 1
            if full:
                closed.append((p["got"] / p["paid"] - 1, p["pk"] / p["cost"] - 1, i - p["i"])); del pos[t]
            else: p["u"] *= 1 - frac; p["sh"] -= half; p["half"] = True
        did_park = False; sent = set()
        for run in (0, 1):                                        # morning (open), afternoon (close; sale cash is back)
            if run: cash += proceeds
            q = O if run == 0 else C
            cap = max(800.0, .10 * eq)
            if not guard and XOK[s] and (not A["slow"] or (review and run == 0) or cash >= 300):
                per = eq / min(A["slots"], max(5, eq // 400)); free = A["slots"] - (nkeep if run == 0 else len(set(pos) - sold)) - (0 if run == 0 else len(sent - set(pos)))
                avail = cash
                for t in cand[s]:
                    if free <= 0: break
                    if t in pos or t in sold or t in sent or block.get(t, -1) >= i: continue
                    f = RAW[s, t] / C5[s, t]; lr = RAW[s, t] * 1.01
                    if not np.isfinite(lr) or lr > avail or lr > cap: continue
                    n = max(1, int(min(per, avail, cap) // lr)); avail -= n * lr; free -= 1; sent.add(t)
                    if not BAR[i, t] or J[i, t]: continue
                    lim = C5[s, t] * 1.01; a = q[i, t]
                    if a < C5[s, t] * .85: continue               # broker price check: too far from the data
                    px = a if a <= lim else (lim if run == 0 and L[i, t] <= lim else None)
                    if px is None: continue
                    u = n * f; pay = u * px * (1 + cost)
                    if pay > cash: continue
                    cash -= pay; nord += 1
                    pos[t] = dict(sh=n, u=u, cost=px * (1 + cost), paid=pay, got=0.0, pk=C[i, t], i=i, half=False, last=C[i, t])
            left = cash - 20
            if park and left >= 100 and not did_park:
                x = min(left, cap); parked += x * .999 / PK[i]; cash -= x; did_park = True
        V1 = cash + parked * PK[i] + sum(p["u"] * (C[i, t] if np.isfinite(C[i, t]) else p["last"]) for t, p in pos.items())
        rets.append((V1 - dep) / V - 1); V = V1
    r = pd.Series(rets, index=idx[i0:i1]); w = (1 + r).cumprod(); yrs = len(r) / 252
    cg = w.iloc[-1] ** (1 / yrs) - 1; dd = (w / np.maximum(w.cummax(), 1) - 1).min()
    t = np.array(closed) if closed else np.zeros((0, 3)); win = t[:, 0] > 0
    up = t[:, 1] >= .15
    return dict(cagr=cg * 100, dd=dd * 100, ratio=cg / abs(dd), win=win.mean() * 100 if len(t) else 0,
                aw=t[win, 0].mean() * 100 if win.any() else 0, al=t[~win, 0].mean() * 100 if (~win).any() else 0,
                tpy=len(t) / yrs, opy=nord / yrs, n=len(t), wl=int((up & ~win).sum()), up=int(up.sum()),
                end=V, parked=parked * PK[i1 - 1] / V * 100, series=w)


# ---------- experiment ----------
SIGS = {}


def job(a):
    key, sg, acct, rule, period, kw = a
    m = sim(SIGS[sg], acct, rule, period, **kw); m.pop("series"); return key, m


def run_all(jobs):
    with ProcessPoolExecutor(mp.cpu_count(), mp_context=mp.get_context("fork")) as ex:
        return dict(ex.map(job, jobs, chunksize=2))


def main():
    out = os.path.join(ROOT, "results/profit_exit"); os.makedirs(out, exist_ok=True)
    dev = "--parquet" in sys.argv
    load_parquet(sys.argv[sys.argv.index("--parquet") + 1]) if dev else load_eodhd()
    n = len(D["cols"]); rng = np.random.default_rng(20261224)
    SIGS["full"] = signals(); print("signals ready", flush=True)
    K = 20
    for k in range(K): SIGS[f"r{k}"] = signals(rng.random(n) < .10)
    print("removal signals ready", flush=True)
    J = []; P = {"IS": IS, "OOS": OOS}
    grid = {f"half at +{x}%": ("half", x / 100) for x in (15, 25, 40, 50, 100, 200)}
    grid |= {f"{b}% trail once +{a}%": ("trail", a / 100, b / 100) for a in (10, 15, 20, 30, 50, 100) for b in (10, 12, 15, 20)}
    grid |= {f"break-even once +{x}%": ("be", x / 100) for x in (10, 15, 30, 50)}
    grid |= {f"sell all at +{x}%": ("all", x / 100) for x in (15, 35, 50, 100, 200)}
    for ac in ACCT:
        for rn, ru in RULES.items():
            for pn, pr in P.items():
                J.append((("main", ac, rn, pn), "full", ac, ru, pr, {}))
                J.append((("cost1", ac, rn, pn), "full", ac, ru, pr, dict(cost=.01)))
                J.append((("sweep", ac, rn, pn), "full", ac, ru, pr, dict(mode="sweep")))
                J.append((("live", ac, rn, pn), "full", ac, ru, pr, dict(mode="live", start=None, monthly=350.0)))
                if ru and ru[0] != "half":
                    for rb in (0, 60): J.append(((f"rebuy{rb}", ac, rn, pn), "full", ac, ru, pr, dict(rebuy=rb)))
            for y in (2017, 2018, 2019, 2020, 2021, 2022, 2023): J.append(((f"from{y}", ac, rn, "OOS"), "full", ac, ru, (f"{y}-01-01", "2099-01-01"), {}))
            for k in range(K): J.append(((f"r{k}", ac, rn, "OOS"), f"r{k}", ac, ru, OOS, {}))
        for gn, gr in grid.items():
            for pn, pr in P.items(): J.append((("grid", ac, gn, pn), "full", ac, gr, pr, {}))
    t0 = time.time(); R = run_all(J); print(len(J), "simulations in", round(time.time() - t0), "s", flush=True)
    T = [f"# Profit-exit test for the VMM bot ({pd.Timestamp.now():%Y-%m-%d})", "",
         f"Data: {D['meta']['source']}; {D['meta']['loaded']} TSX common stocks, {D['meta']['delisted']} of them delisted; "
         f"{D['idx'][0].date()} to {D['idx'][-1].date()}. Rules, pass test and costs are in `lab/profit_exit_test.py`.",
         "In-sample = 2006-2015. Out-of-sample = 2016 to today. Main tables: the stock money only ($20,000, no deposits, spare cash earns 0). XIU for comparison is shown first.", ""]
    verdict = {}
    for pn, pr in P.items():
        x = pd.Series(D["XC"], index=D["idx"])[pr[0]:pr[1]]; g = ((x.iloc[-1] / x.iloc[0]) ** (252 / len(x)) - 1) * 100; d = (x / x.cummax() - 1).min() * 100
        T.append(f"- XIU buy and hold, {pn}: {g:.1f}% a year, max drawdown {d:.1f}%, return/drawdown {g / abs(d):.2f}")
    T.append("")
    for ac in ACCT:
        for pn in P:
            T += [f"## {ac}: {'out-of-sample 2016 to today' if pn == 'OOS' else 'in-sample 2006-2015'}", "",
                  "| Rule | Yearly return | Max drawdown | Return/drawdown | Win rate | Avg win | Avg loss | Positions closed/yr | Orders/yr | Up 15%+ but closed at a loss |", "|---|---|---|---|---|---|---|---|---|---|"]
            for rn in RULES:
                m = R[("main", ac, rn, pn)]
                T.append(f"| {rn} | {m['cagr']:.1f}% | {m['dd']:.1f}% | {m['ratio']:.2f} | {m['win']:.0f}% | +{m['aw']:.1f}% | {m['al']:.1f}% | {m['tpy']:.1f} | {m['opy']:.1f} | {m['wl']} of {m['up']} |")
            T.append("")
        T += [f"### {ac}: pass test and checks (out-of-sample unless said)", "",
              "| Rule | PASS? | Beats A in random-removal runs: ratio / both ratio and drawdown | Return/dd at 1% cost | Spare cash earning ETF return: return / dd / ratio | Full account with $350/mo and one-way ETF parking: return / dd / ratio (ETF share at end) | Re-buy next day: ratio / dd | Re-buy after 60 days: ratio / dd | Start years 2017-23 beating A on ratio |", "|---|---|---|---|---|---|---|---|---|"]
        a = "A today's rules"
        for rn, ru in RULES.items():
            m, b = R[("main", ac, rn, "OOS")], R[("main", ac, a, "OOS")]
            ok = m["ratio"] > b["ratio"] and m["dd"] >= b["dd"]
            w1 = sum(R[(f"r{k}", ac, rn, "OOS")]["ratio"] > R[(f"r{k}", ac, a, "OOS")]["ratio"] for k in range(K))
            w2 = sum(R[(f"r{k}", ac, rn, "OOS")]["ratio"] > R[(f"r{k}", ac, a, "OOS")]["ratio"] and R[(f"r{k}", ac, rn, "OOS")]["dd"] >= R[(f"r{k}", ac, a, "OOS")]["dd"] for k in range(K))
            sy = sum(R[(f"from{y}", ac, rn, "OOS")]["ratio"] > R[(f"from{y}", ac, a, "OOS")]["ratio"] for y in range(2017, 2024))
            verdict[(ac, rn)] = (ok, w1, w2); s, l = R[("sweep", ac, rn, "OOS")], R[("live", ac, rn, "OOS")]
            rb = [f"{R[(f'rebuy{x}', ac, rn, 'OOS')]['ratio']:.2f} / {R[(f'rebuy{x}', ac, rn, 'OOS')]['dd']:.1f}%" if ru and ru[0] != "half" else "-" for x in (0, 60)]
            T.append(f"| {rn} | {'-' if ru is None else ('PASS' if ok else 'fail')} | {'-' if ru is None else f'{w1}/{K} / {w2}/{K}'} | {R[('cost1', ac, rn, 'OOS')]['ratio']:.2f} | "
                     f"{s['cagr']:.1f}% / {s['dd']:.1f}% / {s['ratio']:.2f} | {l['cagr']:.1f}% / {l['dd']:.1f}% / {l['ratio']:.2f} ({l['parked']:.0f}%) | {rb[0]} | {rb[1]} | {'-' if ru is None else f'{sy}/7'} |")
        T += ["", f"### {ac}: other thresholds (information only, not used to pick)", "",
              "| Rule | In-sample return / dd / ratio | Out-of-sample return / dd / ratio |", "|---|---|---|"]
        for gn in [a] + list(grid):
            k0 = "main" if gn == a else "grid"; x, y = R[(k0, ac, gn, "IS")], R[(k0, ac, gn, "OOS")]
            T.append(f"| {gn} | {x['cagr']:.1f}% / {x['dd']:.1f}% / {x['ratio']:.2f} | {y['cagr']:.1f}% / {y['dd']:.1f}% / {y['ratio']:.2f} |")
        T.append("")
    name = "DEV" if dev else "REPORT"
    open(f"{out}/{name}.md", "w").write("\n".join(T) + "\n")
    json.dump({"|".join(k): {a: round(float(b), 4) for a, b in v.items()} for k, v in R.items()}, open(f"{out}/{name.lower()}.json", "w"), indent=0)
    print("\n".join(T))


if __name__ == "__main__":
    main()
