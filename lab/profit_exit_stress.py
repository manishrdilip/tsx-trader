"""Second look at the rules that passed lab/profit_exit_test.py: is F (sell all at +25%, TFSA) real or one lucky path?
Written AFTER seeing the main result, so it can only take the pass away, never add one.
Set before running - F keeps its pass only if, against today's rules on the TFSA settings, it has the better
return/drawdown in (1) at least 70% of fresh 3-year starts, one per quarter, (2) at least 14 of 20 runs with a random
30% of stocks removed, and (3) with every stock-day move above +/-60% treated as a data error.
Also reported: calendar years, re-buy waits, the real account (one-way ETF parking) from today's size, tiny account.
"""
import json, os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profit_exit_test as P

A, DR, F = None, ("trail", .15, .12), ("all", .25)
SH = {"A": A, "D": DR, "F": F}


def job(a):
    k, sg, ac, ru, pr, kw = a
    m = P.sim(P.SIGS[sg], ac, ru, pr, **kw); w = m.pop("series")
    if k[0] == "main": m["years"] = {str(y): round(((g.iloc[-1] / b) - 1) * 100, 1) for y, g, b in _yrs(w)}
    return k, m


def _yrs(w):
    prev = 1.0
    for y, g in w.groupby(w.index.year):
        yield y, g, prev
        prev = g.iloc[-1]


def run(jobs):
    from concurrent.futures import ProcessPoolExecutor; import multiprocessing as mp
    with ProcessPoolExecutor(mp.cpu_count(), mp_context=mp.get_context("fork")) as ex: return dict(ex.map(job, jobs, chunksize=2))


def main():
    P.load_parquet(sys.argv[2]) if len(sys.argv) > 2 else P.load_eodhd()
    P.SIGS["full"] = P.signals(); n = len(P.D["cols"]); rng = np.random.default_rng(7)
    for k in range(20): P.SIGS[f"x{k}"] = P.signals(rng.random(n) < .30)
    end = P.D["idx"][-1]
    qs = [d for d in pd.date_range("2006-01-01", end - pd.DateOffset(years=3), freq="QS")]
    J = []
    for ac in P.ACCT:
        for s, r in SH.items():
            J += [(("main", ac, s, p), "full", ac, r, pr, {}) for p, pr in (("IS", P.IS), ("OOS", P.OOS))]
            J += [((f"x{k}", ac, s, "OOS"), f"x{k}", ac, r, P.OOS, {}) for k in range(20)]
            J += [(("win", ac, s, str(q.date())), "full", ac, r, (str(q.date()), str((q + pd.DateOffset(years=3)).date())), {}) for q in qs]
            J += [(("livewin", ac, s, str(q.date())), "full", ac, r, (str(q.date()), str((q + pd.DateOffset(years=3)).date())),
                   dict(mode="live", start=2300.0 if ac == "TFSA" else 700.0, monthly=350.0)) for q in qs]
            J += [((f"rb{x}", ac, s, "OOS"), "full", ac, r, P.OOS, dict(rebuy=x)) for x in (20, 120, 250, 500) if r]
            J += [(("tiny", ac, s, "OOS"), "full", ac, r, P.OOS, dict(start=2300.0))]
    R = run(J)
    keep = {k: P.D[k] for k in ("EL",)}                       # (3) stricter data-error screen
    C5 = pd.DataFrame(P.D["C5"]); q = C5 / C5.shift(1); j = ((q > 1.6) | (q < .4))
    P.D["EL"] = P.D["EL"] & ~j.rolling(252, min_periods=1).max().astype(bool).values; P.D["JUMP"] = j.values
    P.SIGS["strict"] = P.signals()
    R |= run([(("strict", ac, s, p), "strict", ac, r, pr, {}) for ac in P.ACCT for s, r in SH.items() for p, pr in (("IS", P.IS), ("OOS", P.OOS))])
    T = ["# Second look at the profit exits that passed", "", f"Data: {P.D['meta']}", "",
         "Code and the conditions set in advance: `lab/profit_exit_stress.py`. A = today's rules, D = 12% trail once +15%, F = sell all at +25%.", ""]
    for ac in P.ACCT:
        T += [f"## {ac}", "", "| Check | A | D | F |", "|---|---|---|---|"]
        row = lambda n, k, p: T.append(f"| {n} | " + " | ".join((lambda m: f"{m['cagr']:.1f}% / {m['dd']:.1f}% / {m['ratio']:.2f}" if m else "-")(R.get((k, ac, s, p))) for s in SH) + " |")
        row("Out-of-sample return / dd / ratio", "main", "OOS"); row("Stricter data-error screen, out-of-sample", "strict", "OOS"); row("Stricter data-error screen, in-sample", "strict", "IS")
        for x in (20, 120, 250, 500): row(f"Re-buy allowed after {x} trading days", f"rb{x}", "OOS")
        row("Stock money starts at $2,300", "tiny", "OOS")
        for nm, k in (("Fresh 3-year starts", "win"), ("Fresh 3-year starts, real account with ETF parking", "livewin")):
            for lab, sel in (("all", lambda q: True), ("start 2006-2012", lambda q: q.year < 2013), ("start 2013+", lambda q: q.year >= 2013)):
                Q = [str(q.date()) for q in qs if sel(q)]; g = lambda s, f: np.array([R[(k, ac, s, q)][f] for q in Q])
                T.append(f"| {nm} ({lab}, {len(Q)}): beats A on ratio / on return / drawdown no worse | - | " + " | ".join(
                    f"{(g(s, 'ratio') > g('A', 'ratio')).mean() * 100:.0f}% / {(g(s, 'cagr') > g('A', 'cagr')).mean() * 100:.0f}% / {(g(s, 'dd') >= g('A', 'dd')).mean() * 100:.0f}%" for s in ("D", "F")) + " |")
                T.append(f"| {nm} ({lab}): median return / median dd | " + " | ".join(f"{np.median(g(s, 'cagr')):.1f}% / {np.median(g(s, 'dd')):.1f}%" for s in SH) + " |")
        z = lambda s, f: np.array([R[(f"x{k}", ac, s, "OOS")][f] for k in range(20)])
        T.append("| 30% of stocks removed, 20 runs: beats A on ratio / on return / drawdown no worse | - | " + " | ".join(
            f"{int((z(s, 'ratio') > z('A', 'ratio')).sum())} / {int((z(s, 'cagr') > z('A', 'cagr')).sum())} / {int((z(s, 'dd') >= z('A', 'dd')).sum())}" for s in ("D", "F")) + " |")
        T.append("| 30% of stocks removed: median return / dd | " + " | ".join(f"{np.median(z(s, 'cagr')):.1f}% / {np.median(z(s, 'dd')):.1f}%" for s in SH) + " |")
        T += ["", "| Year | A | D | F |", "|---|---|---|---|"]
        for p in ("IS", "OOS"):
            for y in R[("main", ac, "A", p)]["years"]: T.append(f"| {y} | " + " | ".join(f"{R[('main', ac, s, p)]['years'][y]:.1f}%" for s in SH) + " |")
        w = lambda s, f: np.array([R[("win", ac, s, str(q.date()))][f] for q in qs])
        c1 = (w("F", "ratio") > w("A", "ratio")).mean() >= .70; c2 = (z("F", "ratio") > z("A", "ratio")).sum() >= 14
        c3 = R[("strict", ac, "F", "OOS")]["ratio"] > R[("strict", ac, "A", "OOS")]["ratio"]
        T += ["", f"**{ac}, F against the three conditions: 3-year starts {'ok' if c1 else 'FAIL'}, 30% removal {'ok' if c2 else 'FAIL'}, strict data {'ok' if c3 else 'FAIL'}**", ""]
    out = os.path.join(P.ROOT, "results/profit_exit"); os.makedirs(out, exist_ok=True)
    open(f"{out}/STRESS.md", "w").write("\n".join(T) + "\n"); print("\n".join(T))


if __name__ == "__main__": main()
