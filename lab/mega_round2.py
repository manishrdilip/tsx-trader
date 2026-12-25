"""Round 2: keep today's stock rules, change what happens to the rest of the money (research only).
IDLE = where spare cash sits, sold again when the bot wants a stock (0.1% cost on each move). MIX = fixed slices, January rebalance.
Every plan is run 40 times with a random 15% of stocks removed, so one lucky stock cannot decide it.
SET BEFORE RUNNING. A plan PASSES if, against 60/20/20 on the same stock rules, in the realistic AND the harsh (delisted = 0) setting:
median return at least 1 point a year higher and median worst drop no deeper than 1 point in BOTH halves (2006-15, 2016-26),
and it has the higher return in >= 65% and the better return/drop in >= 65% of all 5-year windows (every quarter x 40 runs)."""
import os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mega_search as S, profit_exit_test as P
D = P.D; SEEDS = 40


def main():
    dev = sys.argv[2] if len(sys.argv) > 2 else None; idx, i0, me, A = S.prep(dev); A = list(A); ser = {"XIU": D["XC"], "SP": D["PARK"]["TFSA"], "WORLD": D["PARK"]["RRSP"]}
    if dev: ser |= {k: D["PARK"]["TFSA"] for k in ("GOLD", "QQQ", "IEF")}
    else:
        fx = P._frame("USDCAD.FOREX").close.astype(float).reindex(idx, method="ffill")
        for k in ("GLD", "QQQ", "IEF"): ser["GOLD" if k == "GLD" else k] = (P._frame(k + ".US").adjusted_close.astype(float).reindex(idx, method="ffill") * fx).bfill().values
    ret = {k: pd.Series(v, index=idx).pct_change().fillna(0).values for k, v in ser.items()}
    up = {k: (lambda x: (x > x.rolling(200).mean()).shift(1).fillna(False).values)(pd.Series(v)) for k, v in ser.items()}       # known the day before
    tr = np.where(up["SP"], ret["SP"], np.where(up["GOLD"], ret["GOLD"], 0)); half = .5 * ret["SP"] + .5 * ret["GOLD"]
    trh = .5 * np.where(up["SP"], ret["SP"], 0) + .5 * np.where(up["GOLD"], ret["GOLD"], 0)
    IDLE = {"cash": 0 * tr, "S&P": ret["SP"], "gold": ret["GOLD"], "S&P+gold": half, "S&P+gold+bonds": (ret["SP"] + ret["GOLD"] + ret["IEF"]) / 3, "world": ret["WORLD"], "TSX": ret["XIU"],
            "trend S&P then gold": tr, "S&P+gold, each only above 200d": trh, "Nasdaq": ret["QQQ"]}
    cut = np.r_[1, np.full(len(idx) - 1, np.exp(-.05 / 252))]
    def G(c=1.0): return np.vstack([np.ones(len(idx))] + [np.cumprod((1 + v) * c) for v in list(IDLE.values())[1:]])
    mon = lambda v: (lambda s: (s[1:][me[i0:]], np.r_[s[0], s[1:][me[i0:]][:-1]]))(v[i0 - 1:])
    def sleeve(r, c=1.0):
        v = np.cumprod((1 + r) * c); e, b = mon(v); g = np.cumsum(np.r_[0, me[i0:][:-1]]).astype(int); return e / b, np.minimum(1, pd.Series(v[i0:]).groupby(g).min().values / b)
    ym = idx[i0:][me[i0:]]; Y = np.array(ym.year); n = len(Y)
    MIX = {"100": {}, "80/20 S&P": dict(SP=.2), "80/20 gold": dict(GOLD=.2), "60/20/20": dict(SP=.2, GOLD=.2), "60/40 S&P": dict(SP=.4), "70/15/15": dict(SP=.15, GOLD=.15), "50/30/20": dict(SP=.3, GOLD=.2),
           "40/40/20": dict(SP=.4, GOLD=.2), "60/20 Nasdaq/20 gold": dict(QQQ=.2, GOLD=.2), "40/40 Nasdaq/20 gold": dict(QQQ=.4, GOLD=.2)}
    books = {"TFSA": S.LIVE["TFSA live"], "RRSP": S.LIVE["RRSP live"]}
    PM = np.array([[({**books[b], "idle": k, "seed": s + 1})[c] for c in S.F] for b in books for k in range(len(IDLE)) for s in range(SEEDS)], float)
    ib = {(b, k): i * SEEDS + np.arange(SEEDS) for i, (b, k) in enumerate((b, k) for b in books for k in IDLE)}
    def met(R, L):
        c = np.cumprod(R, 1); p = np.c_[np.ones(len(R)), c[:, :-1]]; pk = np.maximum.accumulate(p, 1); dd = (p * L / pk).min(1) - 1; g = c[:, -1] ** (12 / R.shape[1]) - 1
        return np.c_[g * 100, dd * 100, g / np.maximum(-dd, .01)]
    def blend(R, L, m, sl):
        if not m: return R, L
        w = np.r_[1 - sum(m.values()), list(m.values())]; h = np.tile(w, (len(R), 1)); oR, oL = np.empty_like(R), np.empty_like(L); ss = [sl[k] for k in m]
        for i in range(n):
            t = h.sum(1, keepdims=True)
            if i and Y[i] != Y[i - 1]: h = w * (t - .002 * np.abs(h - w * t).sum(1, keepdims=True))
            t = h.sum(1); oL[:, i] = (h[:, 0] * L[:, i] + sum(h[:, j + 1] * x[1][i] for j, x in enumerate(ss))) / t
            h = np.c_[h[:, 0] * R[:, i], *[h[:, j + 1] * x[0][i] for j, x in enumerate(ss)]]; oR[:, i] = h.sum(1) / t
        return oR, oL
    REC = A[8]; SET = {"real": (REC, .005, 1.0), "harsh": (REC * 0, .005, 1.0), "real, 1% cost": (REC, .01, 1.0), "real, ETFs cut 5 pts/yr": (REC, .005, cut)}; Q = {}; PORT = {}
    win = [(a, a + 60) for a in range(0, n - 59, 3)]; H = [slice(0, n), slice(0, int((Y <= 2015).sum())), slice(int((Y <= 2015).sum()), n)]
    for sn, (rec, cost, c) in SET.items():
        A[8] = rec; M, L, NT = np.ones((len(PM), n)), np.ones((len(PM), n)), np.zeros(len(PM)); S.many(PM, i0, me, me, *A, cost, G(c), M, L, NT); sl = {k: sleeve(ret[k], c) for k in ("SP", "GOLD", "QQQ")}
        for b in books:
            for k in IDLE:
                for m in MIX:
                    R, Lo = blend(M[ib[b, k]], L[ib[b, k]], MIX[m], sl); Q[sn, b, k, m] = ([met(R[:, h], Lo[:, h]) for h in H], np.stack([met(R[:, x:y], Lo[:, x:y]) for x, y in win]), np.median(NT[ib[b, k]]) / n * 12)
                    if sn == "real": PORT[b, k, m] = (R, Lo)
    T = ["# Round 2: same stock rules, better use of the rest", "", __doc__, "", f"{D['meta']} to {idx[-1].date()}; {len(IDLE)} idle-cash choices x {len(MIX)} mixes per account, {len(win)} five-year windows"]
    md = lambda x: np.median(x, 0); f3 = lambda x: "%.1f / %.1f" % tuple(md(x)[:2])
    for b in books:
        rows = []
        for k in IDLE:
            for m in MIX:
                ok = []; w1 = w2 = 0
                for sn in ("real", "harsh"):
                    q, r = Q[sn, b, k, m], Q[sn, b, "cash", "60/20/20"]; w = [(q[1][..., 0] > r[1][..., 0]).mean(), (q[1][..., 2] > r[1][..., 2]).mean()]
                    ok.append(all(md(q[0][h])[0] >= md(r[0][h])[0] + 1 and md(q[0][h])[1] >= md(r[0][h])[1] - 1 for h in (1, 2)) and min(w) >= .65)
                    if sn == "real": w1, w2 = w
                q = Q["real", b, k, m]; rows.append((md(q[0][0])[2], all(ok), k, m, q, w1, w2))
        rows.sort(key=lambda z: (-z[1], -z[0])); keep = [z for z in rows if z[1]] + [z for z in rows if not z[1]][:14] + [z for z in rows if (z[2], z[3]) in (("cash", "100"), ("cash", "60/20/20"), ("S&P", "100"), ("world", "100"))]
        T += ["", f"## {b} stock rules (medians of {SEEDS} runs: return / worst drop)", "", "| Spare cash in | Mix | 2006-26 | 2006-15 | 2016-26 | harsh 2006-26 | 1% cost | ETFs cut 5 pts | 5-yr windows vs 60/20/20: higher return, better ratio | worst 5-yr, per year | stock trades/yr |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        for ra, ok, k, m, q, w1, w2 in keep:
            g = lambda s: f3(Q[s, b, k, m][0][0]); T.append(f"| {k} | {m}{' **PASS**' if ok else ''} | {f3(q[0][0])} | {f3(q[0][1])} | {f3(q[0][2])} | {g('harsh')} | {g('real, 1% cost')} | {g('real, ETFs cut 5 pts/yr')} | {w1*100:.0f}%, {w2*100:.0f}% | {np.percentile(q[1][...,0], 5):.1f} | {q[2]:.0f} |")
        T.append(f"\nPassed: {sum(z[1] for z in rows)} of {len(rows)}")
    # walk-forward choice among all these portfolios (no Nasdaq), by past return/drop or return
    T += ["", "## Walk-forward: each January pick the portfolio with the best past record, 2011-26 (median return / drop / ratio)", ""]
    for b in books:
        ks = [(b, k, m) for k in IDLE for m in MIX if "Nasdaq" not in k + m]; wf = {o: ([], []) for o in (0, 2)}
        for y in range(2011, Y.max() + 1):
            sc = np.array([md(met(PORT[z][0][:, Y < y], PORT[z][1][:, Y < y])) for z in ks])
            for o in wf: z = ks[int(np.argmax(sc[:, o]))]; wf[o][0].append(PORT[z][0][:, Y == y]); wf[o][1].append(PORT[z][1][:, Y == y])
        t = Y >= 2011; f = lambda R, L: "%.1f / %.1f / %.2f" % tuple(md(met(R, L)))
        T.append(f"- {b}: pick by return {f(np.hstack(wf[0][0]), np.hstack(wf[0][1]))}; pick by ratio {f(np.hstack(wf[2][0]), np.hstack(wf[2][1]))}; stocks only {f(*[x[:, t] for x in PORT[b,'cash','100']])}; 60/20/20 {f(*[x[:, t] for x in PORT[b,'cash','60/20/20']])}")
    os.makedirs("results/plan_search", exist_ok=True); open("results/plan_search/" + ("DEV.md" if dev else "ROUND2.md"), "w").write("\n".join(T) + "\n"); print("\n".join(T))


if __name__ == "__main__": main()
