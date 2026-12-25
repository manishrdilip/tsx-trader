"""Search for a better plan than the live VMM bot (research only: no broker, no orders).

PART 1 explains why PR 85's engine and PR 86's simulator disagree, by switching on the stricter assumptions one at a time.
PART 2 compares a short list FIXED BEFORE THE RUN, taken from earlier project notes, with today's rules:
  S0 TFSA live    S1 RRSP live (calm filter)    S2 TFSA live + calm filter    S3 TFSA live ranked by return/volatility
  S4 "D": 12m+6m return/volatility, within 10% of the 1-year high, buy top 10%, keep top 50%, 182-day hold, monthly
     review, 20 stocks, no trail        S5 "E": as D, buy top 5%, keep top 60%
  each also as 75% stocks / 25% gold and 60% stocks / 20% S&P 500 / 20% gold (January rebalance); S4g/S5g = idle cash in gold.
SETTINGS  kind = PR 86 fills, delisted stocks paid at last price; strict = next-open fills only, no same-day re-use of cash,
  next-day settlement, extra slippage for thin stocks; harsh = strict, and every delisted stock is worth ZERO.
PASS (against the live plan of the same account), in BOTH strict and harsh, from fresh 5-year starts every quarter:
  better return/drawdown in >= 70% of starts, drawdown no worse in >= 70%, median return not lower,
  and the first two also >= 60% in each half (starts 2006-2012, 2013-2021); then >= 14 of 20 runs with 30% of stocks removed.
"""
import os, sys, json
import numpy as np, pandas as pd
import multiprocessing as mp
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profit_exit_test as P
D = P.D
SETS = {"kind": {}, "strict": dict(openonly=True, slip=True), "harsh": dict(openonly=True, slip=True, recov=0.0)}
LIVE = dict(slots=8, review=(1, 4, 7, 10), hold=182, trail=.28)
DD = dict(slots=20, review=tuple(range(1, 13)), hold=182, trail=0)
BOOKS = {"S0": ("r12", LIVE), "S1": ("calm", dict(slots=20, review=None, hold=0, trail=.28)), "S2": ("calm", LIVE), "S3": ("radj", LIVE),
         "S4": ("D", DD), "S5": ("E", DD), "S4g": ("D", {**DD, "idle": "gold"}), "S5g": ("E", {**DD, "idle": "gold"})}
SIG = {}


def score_signals(drop=None):
    EL = D["EL"] if drop is None else D["EL"] & ~drop
    base = P.signals(drop); out = {"r12": (base[0], base[2], D["R12"]), "calm": (base[1], base[2], D["R12"])}
    C, S, V = D["C5"], D["SMA"], D["VOL"]; T = len(C)
    for nm, (bq, kq, near) in {"radj": (.9, .6, 0), "D": (.9, .5, .9), "E": (.95, .4, .9)}.items():
        rk, cut, sc = [()] * T, np.full(T, np.nan), np.full(C.shape, np.nan, np.float32)
        for i in range(253, T):
            a = D["R12"][i] / V[i]; e = np.flatnonzero(EL[i] & np.isfinite(a) & np.isfinite(D["R6"][i]))
            if len(e) < 10: continue
            if nm == "radj": sc[i] = a
            else:                                                   # percentile among today's eligible stocks, applied to all
                b = D["R6"][i] / V[i]; n = len(e)
                sc[i] = (np.searchsorted(np.sort(a[e]), a) + np.searchsorted(np.sort(b[e]), b)) / (2 * n)
                sc[i][~np.isfinite(a) | ~np.isfinite(b)] = np.nan
            z = sc[i, e]; q, cut[i] = np.quantile(z, [bq, kq])
            p = e[(z >= q) & (C[i, e] > S[i, e]) & (C[i, e] >= near * D["HI"][i, e])]
            rk[i] = tuple(p[np.argsort(-sc[i, p], kind="stable")].tolist())
        out[nm] = (rk, cut, sc)
    return out


def slipf(dv): return .01 if not np.isfinite(dv) else .0005 if dv >= 5e6 else .001 if dv >= 1e6 else .0025 if dv >= 2e5 else .006


def sim(sig, b, d0, d1, cost=.005, openonly=False, slip=False, recov=1.0, start=5000.0, idle=None, profit=None, rebuy=None):
    rk, cut, sc = sig; idx = D["idx"]
    O, H, L, C, C5, RAW, SMA, BAR, LB, DV, XOK, J = (D[k] for k in ("O", "H", "L", "C", "C5", "RAW", "SMA", "bar", "LASTBAR", "DV", "XOK", "JUMP"))
    GU = D["GUARD"]; G = D["GOLD"]; idle = idle or b.get("idle"); slow = b["review"] is not None
    i0 = max(int(idx.searchsorted(pd.Timestamp(d0))), 254); i1 = int(idx.searchsorted(pd.Timestamp(d1), side="right"))
    cash, due, pos, block, W, dead, n = start, 0.0, {}, {}, [], 0, 0; revm = None; hist = []
    days, mon, ym = D["DAYS"], D["MON"], D["YM"]
    sl = (lambda i, t: slipf(DV[i, t])) if slip else (lambda i, t: 0.0)
    for i in range(i0, i1):
        s = i - 1; cash += due; due = 0.0
        if idle and i > i0: cash *= G[i] / G[s]
        for t in list(pos):
            p = pos[t]
            if J[i, t] or i - LB[i, t] > 20:
                gone = not J[i, t]; cash += p["u"] * p["last"] * (1 - cost) * ((D["REC"][t] if recov == "real" else recov) if gone else 1.0); dead += gone; del pos[t]; block[t] = 10 ** 9
        for t, p in pos.items():
            if np.isfinite(C5[s, t]): p["last"] = C5[s, t]
            if BAR[s, t] and s >= p["i"]: p["pk"] = max(p["pk"], C[s, t])
        eq = cash + sum(p["u"] * p["last"] for p in pos.values()); hist.append(eq)
        guard = eq < .85 * max(hist[-6:]) or (GU[i] and not openonly)
        review = not slow or (revm != ym[s] and mon[s] in b["review"])
        if review: revm = ym[s]
        sold, sells = set(), []
        for t, p in pos.items():
            c = C[s, t]
            if not np.isfinite(c): continue
            tr = bool(b["trail"]) and c <= p["pk"] * (1 - b["trail"])
            weak = (c < SMA[s, t] or sc[s, t] < cut[s]) and (not slow or (review and days[i] - days[p["i"]] >= b["hold"]))
            pr = profit is not None and c >= p["cost"] * (1 + profit)
            if tr or weak or pr: sells.append((t, c, tr, pr))
        nk = len(pos) - len(sells); back = 0.0
        for t, c, tr, pr in sells:
            sold.add(t)
            if tr or (pr and rebuy is None): block[t] = 10 ** 9
            elif pr: block[t] = i + rebuy
            if not BAR[i, t]: continue
            lim = c * .97; px = O[i, t] if (O[i, t] >= lim or openonly) else (lim if H[i, t] >= lim else None)
            if px is None: continue
            back += pos[t]["u"] * px * (1 - sl(s, t)) * (1 - cost); del pos[t]; n += 1
        sent = set(); cap = max(800.0, .10 * eq); per = eq / min(b["slots"], max(5, eq // 400))
        for run in ((0,) if openonly else (0, 1)):
            if run: cash += back; back = 0.0
            if guard or not XOK[s] or (slow and not (review and run == 0) and cash < 300): continue
            free = b["slots"] - (nk if run == 0 else len(set(pos) | sent)); av = cash
            for t in rk[s]:
                if free <= 0: break
                if t in pos or t in sold or t in sent or block.get(t, -1) >= i: continue
                lr = RAW[s, t] * 1.01
                if not np.isfinite(lr) or lr > min(av, cap): continue
                k = max(1, int(min(per, av, cap) // lr)); av -= k * lr; free -= 1; sent.add(t)
                if not BAR[i, t] or J[i, t]: continue
                a, lim = (O if run == 0 else C)[i, t], C5[s, t] * 1.01
                if a < C5[s, t] * .85: continue
                px = a if (a <= lim or openonly) else (lim if run == 0 and L[i, t] <= lim else None)
                if px is None: continue
                px *= 1 + sl(s, t); u = k * RAW[s, t] / C5[s, t]; pay = u * px * (1 + cost)
                if pay > cash: u *= cash / pay; pay = cash
                if pay <= 0: continue
                cash -= pay; n += 1; pos[t] = dict(u=u, cost=px, pk=C[i, t], i=i, last=C[i, t])
        due = back                                                # strict: sale cash is usable the next day
        W.append(cash + due + sum(p["u"] * (C[i, t] if np.isfinite(C[i, t]) else p["last"]) for t, p in pos.items()))
    return pd.Series(np.array(W) / start, index=idx[i0:i1]), dead, n


def stats(w):
    y = len(w) / 252; c = w.iloc[-1] ** (1 / y) - 1; d = (w / np.maximum(w.cummax(), 1) - 1).min()
    return c * 100, d * 100, c / abs(d) if d < 0 else 9.0


def blend(w, ws, wg):
    """January rebalance of stocks / S&P 500 in CAD / gold in CAD, 0.2% cost on the money moved."""
    if not ws and not wg: return w
    ix = D["idx"].get_indexer(w.index); R = np.c_[np.r_[w.iloc[0], w.values[1:] / w.values[:-1]], D["SP"][ix] / D["SP"][ix - 1], D["GOLD"][ix] / D["GOLD"][ix - 1]]
    tgt = np.array([1 - ws - wg, ws, wg]); h = tgt.copy(); out = []; yr = w.index.year
    for k in range(len(R)):
        if k and yr[k] != yr[k - 1]: v = h.sum(); h = tgt * (v - .002 * np.abs(h - tgt * v).sum())
        h = h * R[k]; out.append(h.sum())
    return pd.Series(out, index=w.index)


MIX = {"": (0, 0), " 75/25 gold": (0, .25), " 60/20 S&P/20 gold": (.2, .2)}


def job(a):
    key, sg, bk, d0, d1, kw = a; nm, b = BOOKS[bk]
    w, dead, n = sim(SIG[sg][nm], b, d0, d1, **kw)
    r = {m: stats(blend(w, *x)) for m, x in MIX.items()}; return key, dict(r=r, dead=dead, n=n / (len(w) / 252))


def run(J):
    with ProcessPoolExecutor(mp.cpu_count(), mp_context=mp.get_context("fork")) as ex: return dict(ex.map(job, J, chunksize=4))


def main():
    dev = len(sys.argv) > 2
    P.load_parquet(sys.argv[2]) if dev else P.load_eodhd()
    idx = D["idx"]; C5 = pd.DataFrame(D["C5"], index=idx); D["R6"] = (C5 / C5.shift(126) - 1).values
    D["VOL"] = pd.DataFrame(D["RET"]).rolling(126, min_periods=100).std().values; D["HI"] = C5.rolling(252, min_periods=200).max().values
    D["DAYS"] = idx.values.astype("datetime64[D]").astype(int); D["MON"] = idx.month.values; D["YM"] = idx.year.values * 12 + idx.month.values
    D["SP"] = D["PARK"]["TFSA"]
    if dev: D["GOLD"] = np.ones(len(idx)); D["DV"] = np.full(D["C"].shape, 1e6)
    else:
        g, fx = P._frame("GLD.US").adjusted_close.astype(float), P._frame("USDCAD.FOREX").close.astype(float)
        D["GOLD"] = (g.reindex(idx, method="ffill") * fx.reindex(idx, method="ffill")).bfill().values
    end = str(idx[-1].date()); last = idx[-1]
    SIG["full"] = score_signals(); rng = np.random.default_rng(3); N = len(D["cols"])
    for k in range(20): SIG[f"x{k}"] = score_signals(rng.random(N) < .30)
    print("signals ready", flush=True)
    st = [d for d in pd.date_range("2006-01-01", last - pd.DateOffset(years=5), freq="QS")]
    m72 = [str(d.date()) for d in pd.date_range("2016-01-01", "2021-12-01", freq="MS")]
    J = []
    steps = {"PR 86 assumptions": {}, "+ next-open fills, no same-day cash": dict(openonly=True), "+ slippage (= strict)": SETS["strict"],
             "+ delisted worth 0 (= harsh)": SETS["harsh"], "PR 86, delisted worth 0 only": dict(recov=0.0)}
    for s, kw in steps.items():
        for f, pk in (("A", {}), ("F", dict(profit=.25))):
            J += [((s, f, d), "full", "S0", d, "2026-11-30", {**kw, **pk}) for d in m72]
    for sn, kw in SETS.items():
        for bk in BOOKS:
            J += [((sn, bk, str(q.date())), "full", bk, str(q.date()), str((q + pd.DateOffset(years=5)).date()), kw) for q in st]
            J += [((sn, bk, p), "full", bk, a, e, kw) for p, a, e in (("06-15", "2006-01-01", "2015-12-31"), ("16-26", "2016-01-01", end))]
            if sn != "kind": J += [((sn, bk, f"x{k}"), f"x{k}", bk, "2006-01-01", end, kw) for k in range(20)]
    print(len(J), "sims", flush=True); R = run(J)
    md = lambda v: float(np.median(v)); T = ["# Better-plan search", "", __doc__.replace("\n", "\n\n", 1), "", str(D["meta"]) + f" to {end}", "",
         "## Part 1: why the two simulators disagree (TFSA, 72 start months 2016-21, $5,000)", "",
         "| Assumptions | A median return / drop | F (sell all +25%, never re-buy) | F better ratio and drop no worse | F higher return | delisted holdings per run A / F |", "|---|---|---|---|---|---|"]
    for s in steps:
        A, F = ([R[(s, f, d)] for d in m72] for f in "AF"); a, f = (np.array([x["r"][""] for x in z]) for z in (A, F))
        T.append(f"| {s} | {md(a[:,0]):.1f} / {md(a[:,1]):.1f} | {md(f[:,0]):.1f} / {md(f[:,1]):.1f} | {((f[:,2]>a[:,2])&(f[:,1]>=a[:,1])).sum()} of 72 | {(f[:,0]>a[:,0]).sum()} of 72 | {np.mean([x['dead'] for x in A]):.1f} / {np.mean([x['dead'] for x in F]):.1f} |")
    qs = [str(q.date()) for q in st]; h1 = np.array([q.year < 2013 for q in st])
    bench = {}
    for nm, ser in (("XIU", D["XC"]), ("S&P 500 in CAD", D["SP"]), ("VEQT-style world mix", D["PARK"]["RRSP"])):
        w = pd.Series(ser, index=idx); f = lambda a, e: stats((lambda z: z / z.iloc[0])(w[a:e]))
        z = np.array([f(str(q.date()), str((q + pd.DateOffset(years=5)).date())) for q in st]); bench[nm] = z
        T += ([""] + ["## Benchmarks (return / worst drop)", "", "| | 2006-15 | 2016-26 | median 5-year start |", "|---|---|---|---|"] if nm == "XIU" else [])
        x, y = f("2006-01-01", "2015-12-31"), f("2016-01-01", end); T.append(f"| {nm} | {x[0]:.1f} / {x[1]:.1f} | {y[0]:.1f} / {y[1]:.1f} | {md(z[:,0]):.1f} / {md(z[:,1]):.1f} |")
    verdict = {}
    for ac, ref in (("TFSA", "S0"), ("RRSP", "S1")):
        for sn in SETS:
            T += ["", f"## Against the live {ac} plan, {sn} settings ({len(st)} fresh 5-year starts)", "",
                  "| Plan | 2006-15 | 2016-26 | median 5-year | better ratio | drop no worse | halves (ratio; drop) | 30% removed: better ratio | trades/yr |", "|---|---|---|---|---|---|---|---|---|"]
            B = np.array([R[(sn, ref, q)]["r"][""] for q in qs])
            for bk in BOOKS:
                for m in MIX:
                    if bk.endswith("g") and m: continue
                    z = np.array([R[(sn, bk, q)]["r"][m] for q in qs]); a, dd = z[:, 2] > B[:, 2], z[:, 1] >= B[:, 1]; hv = [a[h1].mean(), a[~h1].mean(), dd[h1].mean(), dd[~h1].mean()]
                    x, y = R[(sn, bk, "06-15")], R[(sn, bk, "16-26")]
                    w = sum(R[(sn, bk, f"x{k}")]["r"][m][2] > R[(sn, ref, f"x{k}")]["r"][""][2] for k in range(20)) if sn != "kind" else -1
                    ok = a.mean() >= .7 and dd.mean() >= .7 and md(z[:, 0]) >= md(B[:, 0]) and min(hv) >= .6 and w >= 14
                    if sn != "kind": verdict.setdefault((ac, bk + m), []).append(ok)
                    if bk + m == ref: tag = " (live)"
                    else: tag = " PASS" if ok else ""
                    T.append(f"| {bk}{m}{tag} | {x['r'][m][0]:.1f} / {x['r'][m][1]:.1f} | {y['r'][m][0]:.1f} / {y['r'][m][1]:.1f} | {md(z[:,0]):.1f} / {md(z[:,1]):.1f} | {a.mean()*100:.0f}% | {dd.mean()*100:.0f}% | "
                             f"{hv[0]*100:.0f},{hv[1]*100:.0f}; {hv[2]*100:.0f},{hv[3]*100:.0f} | {w if w >= 0 else '-'} | {y['n']:.0f} |")
    T += ["", "## PASS in both strict and harsh"] + [f"- {a}: " + (", ".join(p for (x, p), v in verdict.items() if x == a and all(v)) or "none") for a in ("TFSA", "RRSP")]
    os.makedirs(os.path.join(P.ROOT, "results/plan_search"), exist_ok=True)
    open(os.path.join(P.ROOT, "results/plan_search", "DEV.md" if dev else "REPORT.md"), "w").write("\n".join(T) + "\n"); print("\n".join(T))


if __name__ == "__main__": main()
