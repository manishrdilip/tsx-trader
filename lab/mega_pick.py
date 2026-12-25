"""Analysis of lab/mega_search.py. Does picking a stock rule set from past data work? Walk-forward: on 1 January of each year
pick with earlier months only, hold for the year. Drawdowns use the lowest daily value inside each month."""
import os, sys, itertools
import numpy as np
Z = np.load(os.environ.get("OUT", "/tmp/mega.npz")); PM, M, LO, NT, F = Z["PM"], Z["M"].astype(float), Z["LO"].astype(float), Z["NT"], list(Z["F"])
mo = Z["months"]; Y = np.array([int(x[:4]) for x in mo]); n = len(mo); et = {k[3:]: Z[k] for k in Z.files if k.startswith("et_")}
T = []; pr = lambda *a: (T.append(" ".join(map(str, a))), print(*a, flush=True))


def met(R, L, m):
    """CAGR %, max drawdown %, ratio for rows of monthly returns R and month-low L on month mask m."""
    R, L = np.atleast_2d(R)[:, m], np.atleast_2d(L)[:, m]; c = np.cumprod(R, 1); p = np.c_[np.ones(len(R)), c[:, :-1]]; pk = np.maximum.accumulate(p, 1)
    dd = np.minimum((np.c_[p * L] / pk).min(1), (c / np.maximum(pk, c)).min(1)) - 1; g = c[:, -1] ** (12 / m.sum()) - 1
    return g * 100, dd * 100, g / np.maximum(-dd, .01)


def mix(parts, yr=True):
    """parts = [(weight, R, L)...], January rebalance, 0.2% on money moved."""
    w = np.array([p[0] for p in parts]); h = w.copy(); R, L = np.ones(n), np.ones(n)
    for i in range(n):
        s = h.sum()
        if i and Y[i] != Y[i - 1]: h = w * (s - .002 * np.abs(h - w * s).sum())
        L[i] = sum(a * p[2][i] for a, p in zip(h, parts)) / s; h = h * np.array([p[1][i] for p in parts]); R[i] = h.sum() / s
    return R, L


IS, OO, AL = Y <= 2015, Y >= 2016, Y > 0
E = lambda k: (et[k], et[k + "_lo"]); S0, S1 = (M[0], LO[0]), (M[1], LO[1])
line = lambda nm, s, ms=(AL, IS, OO): pr(f"| {nm} | " + " | ".join("%.1f / %.1f / %.2f" % tuple(x[0] for x in met(*s, m)) for m in ms) + " |")
if __name__ == "__main__":
    pr("# Mega search\n\nBooks:", len(PM) - 2, "months:", mo[0], "to", mo[-1]); pr("\n## References: return / worst drop / ratio\n\n| | 2006-26 | 2006-15 | 2016-26 |\n|---|---|---|---|")
    line("TFSA live", S0); line("RRSP live", S1)
    for k in et:
        if not k.endswith("_lo"): line(k, E(k))
    for nm, s in (("TFSA", S0), ("RRSP", S1)): line(nm + " 60/20 SP/20 gold", mix([(.6, *s), (.2, *E("SP")), (.2, *E("GOLD"))]))
    a, b = met(M, LO, IS), met(M, LO, OO); act = NT > 40
    pr("\n## All rule sets\n"); pr("Share beating live on ratio AND return in both halves: TFSA %.1f%%, RRSP %.1f%%" % tuple(100 * np.mean([(a[0] > a[0][k]) & (a[2] > a[2][k]) & (b[0] > b[0][k]) & (b[2] > b[2][k])]) for k in (0, 1)))
    rank = lambda x: np.argsort(np.argsort(x)); pr("Rank correlation 2006-15 vs 2016-26: return %.2f, drawdown %.2f, ratio %.2f" % tuple(np.corrcoef(rank(a[k]), rank(b[k]))[0, 1] for k in range(3)))
    pr("Percentiles 10/50/90/99, return 06-15:", np.percentile(a[0], [10, 50, 90, 99]).round(1), "16-26:", np.percentile(b[0], [10, 50, 90, 99]).round(1), "| ratio:", np.percentile(a[2], [10, 50, 90, 99]).round(2), np.percentile(b[2], [10, 50, 90, 99]).round(2))
    pr("\n## Effect of each setting (median return / drop / ratio), 2006-15 then 2016-26\n")
    for j, f in enumerate(F[:-1]):
        pr(f + ": " + "; ".join("%g: %.1f/%.0f/%.2f, %.1f/%.0f/%.2f" % ((v,) + tuple(np.median(z[k][2:][PM[2:, j] == v]) for z in (a, b) for k in range(3))) for v in np.unique(PM[2:, j])))
    # --- walk-forward
    X = np.column_stack([PM[:, j] == v for j in range(len(F) - 1) for v in np.unique(PM[2:, j])[1:]]).astype(float); X = np.c_[np.ones(len(X)), X]
    lev = X.copy(); XtX = np.linalg.inv(X[2:].T @ X[2:] + 1e-3 * np.eye(X.shape[1])) @ X[2:].T; first = 2011
    W = Y >= first; SEL = {}
    for obj in ("return", "ratio", "model-return", "model-ratio"):
        for N in (1, 10, 50, 300): SEL[obj, N] = (np.ones(n), np.ones(n))
    last = {}
    for y in range(first, Y.max() + 2):
        g, d, q = met(M, LO, Y < y); sc = {"return": g, "ratio": q}
        for k in ("return", "ratio"): sc["model-" + k] = X @ (XtX @ sc[k][2:])
        for obj, s in sc.items():
            s = s.copy(); s[:2] = -1e9; s[~act] = -1e9; o = np.argsort(-s)
            for N in (1, 10, 50, 300):
                if y > Y.max(): last[obj, N] = o[:N]; continue
                t = Y == y; R, L = M[o[:N]][:, t], LO[o[:N]][:, t]; c = np.cumprod(R, 1); p = np.c_[np.ones(N), c[:, :-1]]; v = c.mean(0); u = np.r_[1, v[:-1]]
                SEL[obj, N][0][t] = v / u; SEL[obj, N][1][t] = (p * L).mean(0) / u
    W1, W2 = (Y >= 2011) & (Y <= 2018), Y >= 2019; ms = (W, W1, W2)
    pr("\n## Walk-forward, never uses future data: return / worst drop / ratio\n\n| | 2011-26 | 2011-18 | 2019-26 |\n|---|---|---|---|")
    for nm, s in (("TFSA live", S0), ("RRSP live", S1), ("S&P 500 CAD", E("SP")), ("QQQ CAD", E("QQQ")), ("GOLD", E("GOLD"))): line(nm, s, ms)
    M6 = lambda s: mix([(.6, *s), (.2, *E("SP")), (.2, *E("GOLD"))])
    for nm, s in (("TFSA live 60/20/20", M6(S0)), ("RRSP live 60/20/20", M6(S1))): line(nm, s, ms)
    rnd = np.random.default_rng(0).choice(np.arange(2, len(M)), 2000); line("average of 2000 random rule sets", (M[rnd].mean(0), LO[rnd].mean(0)), ms)
    for (o, N), s in SEL.items(): line(f"pick by {o}, top {N}", s, ms)
    for (o, N), s in SEL.items():
        if N >= 50: line(f"pick by {o}, top {N}, 60/20/20", M6(s), ms)
    pr("\n## What the picker would choose today (most common settings, top 300)\n")
    for o in ("return", "ratio", "model-return", "model-ratio"):
        k = last[o, 300]; pr(o + ": " + ", ".join(f"{f}=" + "/".join("%g(%d%%)" % (v, 100 * c / 300) for v, c in sorted(zip(*np.unique(PM[k, j], return_counts=True)), key=lambda z: -z[1])[:3]) for j, f in enumerate(F[:-1])))
    os.makedirs("results/plan_search", exist_ok=True); open("results/plan_search/MEGA.md", "w").write("\n".join(T) + "\n")
