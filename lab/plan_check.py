"""Follow-up to lab/plan_search.py. Research only. Written after its result, so it can only weaken a pass.
1 How did delisted holdings really look at the end? cash-deal-like = last 15 closes within a 6% range; else unclear;
  collapsed = last price under half of its 1-year high.  'real' setting = strict, collapsed ones worth 0, others last price x 0.95.
2 F (sell all at +25%, never re-buy) against today's TFSA rules under that setting.
3 The 60/20/20 mix: other weights, gold and S&P returns cut by 5 points a year, 20 years in one go, against plain S&P 500."""
import os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plan_search as Q, profit_exit_test as P
D = P.D
W = [(1, 0, 0), (.8, 0, .2), (.75, 0, .25), (.8, .2, 0), (.6, .4, 0), (.5, .5, 0), (.7, .15, .15), (.6, .2, .2), (.5, .3, .2), (.4, .4, .2), (.5, .25, .25), (.25, .5, .25), (0, 1, 0), (0, .8, .2)]


def one(a):
    k, sg, bk, d0, d1, kw = a; nm, b = Q.BOOKS[bk]; w, dead, n = Q.sim(Q.SIG[sg][nm], b, d0, d1, **kw); return k, (w, dead, n)


def run(J):
    from concurrent.futures import ProcessPoolExecutor; import multiprocessing as mp
    with ProcessPoolExecutor(mp.cpu_count(), mp_context=mp.get_context("fork")) as ex: return dict(ex.map(one, J, chunksize=2))


def main():
    dev = len(sys.argv) > 2; P.load_parquet(sys.argv[2]) if dev else P.load_eodhd()
    idx = D["idx"]; C5 = pd.DataFrame(D["C5"], index=idx); D["R6"] = (C5 / C5.shift(126) - 1).values
    D["VOL"] = pd.DataFrame(D["RET"]).rolling(126, min_periods=100).std().values; D["HI"] = C5.rolling(252, min_periods=200).max().values
    D["DAYS"] = idx.values.astype("datetime64[D]").astype(int); D["MON"] = idx.month.values; D["YM"] = idx.year.values * 12 + idx.month.values
    D["SP"] = D["PARK"]["TFSA"].copy()
    if dev: D["GOLD"] = np.linspace(1, 3, len(idx)); D["DV"] = np.full(D["C"].shape, 1e6)
    else:
        g, fx = P._frame("GLD.US").adjusted_close.astype(float), P._frame("USDCAD.FOREX").close.astype(float)
        D["GOLD"] = (g.reindex(idx, method="ffill") * fx.reindex(idx, method="ffill")).bfill().values
    s = Q.score_signals(); Q.SIG["full"] = {k: s[k] for k in ("r12", "calm")}; end = str(idx[-1].date())
    # --- 1: every stock that stopped trading while it was a top-10% momentum name within the last 60 sessions
    ranked_last = {}
    for i, r in enumerate(s["r12"][0]):
        for t in r: ranked_last[t] = i
    T = ["# Follow-up checks", "", __doc__, "", str(D["meta"]) + f" to {end}", "", "## 1. How ranked stocks looked when they stopped trading", ""]
    C = D["C"]; REC = np.full(C.shape[1], .95); cat = {"cash-deal-like": 0, "collapsed": 0, "unclear": 0}; fin = []
    for t in range(C.shape[1]):
        b = np.flatnonzero(D["bar"][:, t])
        if len(b) < 60 or b[-1] > len(idx) - 22: continue
        c = C[b, t]; hi = c[-252:].max(); col = c[-1] < .5 * hi; REC[t] = 0 if col else .95
        if t in ranked_last and b[-1] - ranked_last[t] <= 60:
            z = c[-15:]; k = "collapsed" if col else "cash-deal-like" if z.max() / z.min() - 1 <= .06 else "unclear"; cat[k] += 1; fin.append(c[-1] / hi)
    tot = max(1, sum(cat.values())); T += [f"- {k}: {v} of {tot} ({v/tot*100:.0f}%)" for k, v in cat.items()] + [f"- median last price: {np.median(fin or [0])*100:.0f}% of the 1-year high", ""]
    Q_sim = Q.sim; D["REC"] = REC
    real = dict(openonly=True, slip=True, recov="real"); strict, harsh = Q.SETS["strict"], Q.SETS["harsh"]
    m72 = [str(d.date()) for d in pd.date_range("2016-01-01", "2021-12-01", freq="MS")]
    qs = [d for d in pd.date_range("2006-01-01", idx[-1] - pd.DateOffset(years=5), freq="QS")]
    J = [((x, f, d), "full", "S0", d, "2026-11-30", {**kw, **pk}) for x, kw in (("real", real), ("half", {**strict, "recov": .5})) for f, pk in (("A", {}), ("F", dict(profit=.25))) for d in m72]
    J += [((x, bk, str(q.date())), "full", bk, str(q.date()), str((q + pd.DateOffset(years=5)).date()), kw) for x, kw in (("real", real), ("harsh", harsh)) for bk in ("S0", "S1") for q in qs]
    J += [((x, bk, p), "full", bk, a, e, kw) for x, kw in (("real", real), ("harsh", harsh)) for bk in ("S0", "S1") for p, a, e in (("all", "2006-01-01", end), ("06-15", "2006-01-01", "2015-12-31"), ("16-26", "2016-01-01", end))]
    R = run(J); st = Q.stats
    T += ["## 2. F against today's TFSA rules, 72 start months 2016-21", "", "| Delisted stocks worth | A median return / drop | F median return / drop | F passed | F higher return |", "|---|---|---|---|---|"]
    for x, lab in (("real", "0 if collapsed, else 95% of last price"), ("half", "half of last price")):
        a, f = (np.array([st(R[(x, z, d)][0]) for d in m72]) for z in "AF")
        T.append(f"| {lab} | {np.median(a[:,0]):.1f} / {np.median(a[:,1]):.1f} | {np.median(f[:,0]):.1f} / {np.median(f[:,1]):.1f} | {((f[:,2]>a[:,2])&(f[:,1]>=a[:,1])).sum()} | {(f[:,0]>a[:,0]).sum()} |")
    SP, GO = D["SP"].copy(), D["GOLD"].copy(); n = np.arange(len(idx)); cutf = np.exp(-.05 * n / 252)
    for x, xl in (("real", "realistic delisting"), ("harsh", "delisted worth 0")):
        for bk, ac in (("S0", "TFSA"), ("S1", "RRSP")):
            T += ["", f"## 3. {ac} stock rules mixed with S&P 500 and gold, {xl}", "", "| Stocks / S&P / gold | 2006-26 return / drop | 2006-15 | 2016-26 | 5-year starts: median return / drop / worst return | beats stocks-only ratio | with gold and S&P cut 5 pts a year: median 5-year, beats stocks-only ratio |", "|---|---|---|---|---|---|---|"]
            bw = [R[(x, bk, str(q.date()))][0] for q in qs]; B = np.array([st(w)[2] for w in bw])
            for (a, sp, g) in W:
                f = lambda w: st(Q.blend(w, sp, g)); D["SP"], D["GOLD"] = SP, GO
                v = [f(R[(x, bk, p)][0]) for p in ("all", "06-15", "16-26")]; z = np.array([f(w) for w in bw])
                D["SP"], D["GOLD"] = SP * cutf, GO * cutf; y = np.array([f(w) for w in bw])
                T.append(f"| {a*100:.0f} / {sp*100:.0f} / {g*100:.0f} | " + " | ".join(f"{q[0]:.1f} / {q[1]:.1f}" for q in v) + f" | {np.median(z[:,0]):.1f} / {np.median(z[:,1]):.1f} / {z[:,0].min():.1f} | {(z[:,2]>B).mean()*100:.0f}% | {np.median(y[:,0]):.1f} / {np.median(y[:,1]):.1f}, {(y[:,2]>B).mean()*100:.0f}% |")
            D["SP"], D["GOLD"] = SP, GO
    os.makedirs(os.path.join(P.ROOT, "results/plan_search"), exist_ok=True)
    open(os.path.join(P.ROOT, "results/plan_search", "DEV.md" if dev else "CHECK.md"), "w").write("\n".join(T) + "\n"); print("\n".join(T))


if __name__ == "__main__": main()
