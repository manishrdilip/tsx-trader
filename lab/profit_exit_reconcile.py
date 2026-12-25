"""Why do PR #85 and PR #86 disagree on F (sell all at +25%, TFSA)? Same simulator as PR #86, moved step by step to
PR #85's settings: start 2018-01-02, $5,000, re-buy allowed 5 sessions after a profit exit, then higher cost.
Then the same comparison from many start dates, because one start date can be luck. Research only."""
import os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profit_exit_test as P

NM = {k[0]: (k, v) for k, v in P.RULES.items()}


def job(a):
    k, ac, ru, pr, kw = a
    m = P.sim(P.SIGS["full"], ac, ru, pr, **kw); m.pop("series"); return k, m


def main():
    from concurrent.futures import ProcessPoolExecutor; import multiprocessing as mp
    P.load_parquet(sys.argv[2]) if len(sys.argv) > 2 else P.load_eodhd()
    P.SIGS["full"] = P.signals(); end = "2026-11-30"
    steps = {"PR 86 settings: 2016 start, $20k, never re-buy": ("2016-01-01", dict()),
             "2018 start": ("2018-01-02", dict()),
             "2018 start, $5k": ("2018-01-02", dict(start=5000.0)),
             "2018 start, $5k, re-buy after 5 days (PR 85 rule)": ("2018-01-02", dict(start=5000.0, rebuy=5)),
             "same, 1% cost per side": ("2018-01-02", dict(start=5000.0, rebuy=5, cost=.01)),
             "2018 start, $5k, never re-buy, 1% cost per side": ("2018-01-02", dict(start=5000.0, cost=.01))}
    J = [((s, ac, r), ac, NM[r][1], (d, end), kw) for s, (d, kw) in steps.items() for ac in P.ACCT for r in NM]
    st = [str(d.date()) for d in pd.date_range("2016-01-01", "2021-12-01", freq="MS")]
    for nm, kw in (("never", {}), ("5d", dict(rebuy=5))):
        J += [((nm, ac, r, d), ac, NM[r][1], (d, end), dict(start=5000.0, **kw)) for d in st for ac in P.ACCT for r in NM]
    with ProcessPoolExecutor(mp.cpu_count(), mp_context=mp.get_context("fork")) as ex: R = dict(ex.map(job, J, chunksize=4))
    T = ["# Why PR 85 and PR 86 disagree", "", str(P.D["meta"]), ""]
    f = lambda m: f"{m['cagr']:.1f} / {m['dd']:.1f} / {m['ratio']:.2f}"
    for ac in P.ACCT:
        T += [f"## {ac} (return / worst drop / ratio)", "", "| Settings | " + " | ".join(NM) + " |", "|---|" + "---|" * len(NM)]
        T += [f"| {s} | " + " | ".join(f(R[(s, ac, r)]) for r in NM) + " |" for s in steps]
        T += ["", f"{len(st)} start months, Jan 2016 to Dec 2021, all to {end}: share beating A on ratio AND drop no worse / on return; median return / drop", ""]
        T += ["| Re-buy | " + " | ".join(NM) + " |", "|---|" + "---|" * len(NM)]
        for nm in ("never", "5d"):
            g = lambda r, k: np.array([R[(nm, ac, r, d)][k] for d in st]); c = []
            for r in NM:
                b = ((g(r, "ratio") > g("A", "ratio")) & (g(r, "dd") >= g("A", "dd"))).mean() * 100; q = (g(r, "cagr") > g("A", "cagr")).mean() * 100
                c.append(f"{b:.0f}% / {q:.0f}%; {np.median(g(r, 'cagr')):.1f} / {np.median(g(r, 'dd')):.1f}")
            T.append(f"| {nm} | " + " | ".join(c) + " |")
        T.append("")
    open(os.path.join(P.ROOT, "results/profit_exit/RECONCILE.md"), "w").write("\n".join(T) + "\n"); print("\n".join(T))


if __name__ == "__main__": main()
