"""Run every strategy on Canada (primary) and USA (secondary) with the common engine, then validate.
India is not available in this EODHD plan (documented in API_ENTITLEMENT.md)."""
import json, os, sys, time, traceback
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from panel import Panel
from backtest import Cfg, run, metrics, Strategy
from benchmark import VMM, add_bench
from strategies.common import XSCache, ScreenStrategy
from strategies import graham as G, hybrids as H
import allocation as AL
import validation as V

RES = os.path.join(HERE, "results")
MARKETS = os.environ.get("MARKETS", "CA,US").split(",")
INDEX = {"CA": "XIU.TO", "US": "SPY.US"}
BOND = {"CA": "XBB.TO", "US": "IEF.US"}
START = {"CA": "2001-01-01", "US": "2001-01-01"}


class Random(ScreenStrategy):
    def __init__(self, xs, n, freq, seed):
        super().__init__(xs, f"RANDOM_{freq}_{seed}", None, None, freq, 10**6, n, keep=False)
        self.rng = np.random.default_rng(seed)

    def decide(self, d, held):
        x = G.liquid(self.xs(d))
        x = x[x.eps.notna()]
        k = min(self.n, len(x))
        return list(self.rng.choice(x.index.values, k, replace=False)) if k else []


def with_stop(strat, panel, kind, pct):
    A = panel.adj; base_exit = strat.exit_now; peaks = {}
    def exit_now(d, s, p):
        c = A.at[d, s]
        if np.isfinite(c):
            pk = max(peaks.get((s, p["entry_date"]), p["entry_px"]), c); peaks[(s, p["entry_date"])] = pk
            ref = p["entry_px"] if kind == "fixed" else pk
            if c < ref * (1 - pct): return True
        return False
    strat.daily_exits = True
    old = strat.exit_now
    strat._daily = exit_now
    class W(Strategy): pass
    w = W(); w.name = f"{strat.name}+{kind}stop{int(pct*100)}"; w.daily_exits = True
    w.keep_until_exit = strat.keep_until_exit
    w.decision_days = strat.decision_days; w.decide = strat.decide
    def ex(d, s, p):
        if d in w._dd and base_exit(d, s, p): return True
        return exit_now(d, s, p)
    w.exit_now = ex
    w._dd = None
    orig_dd = strat.decision_days
    def dd(dates):
        w._dd = orig_dd(dates); return w._dd
    w.decision_days = dd
    return w


def event_study(panel, xs, strat, dates, horizons=(1, 3, 5, 10, 20, 30, 60, 90, 180, 252, 504)):
    A = panel.adj; out = {h: [] for h in horizons}
    me = sorted(pd.Series(dates, index=dates).groupby([dates.year, dates.month]).max())
    for d in me[::3]:
        x = xs(d)
        try:
            picks = strat.pick(x).index[: strat.n]
        except Exception:
            continue
        if not len(picks): continue
        uni = G.liquid(x).index
        i = A.index.get_loc(d)
        for h in horizons:
            if i + 1 + h >= len(A): continue
            base = A.iloc[i + 1]
            fr = A.iloc[i + 1 + h] / base - 1
            out[h].append(float(fr.reindex(picks).clip(-1, 10).mean() - fr.reindex(uni).clip(-1, 10).mean()))
    return {h: (round(float(np.nanmean(v)), 4) if v else None, len(v)) for h, v in out.items()}


def main():
    os.makedirs(RES, exist_ok=True)
    summary, log = {}, []
    for mkt in MARKETS:
        t0 = time.time()
        p = Panel(mkt)
        add_bench(p, [INDEX[mkt], BOND[mkt]])
        xs = XSCache(p)
        idx = INDEX[mkt]
        cfg = Cfg()
        strats = [VMM(p, idx, "VMM_benchmark")]
        strats += G.all_originals(xs)
        strats += [H.h01_value_momentum(xs), H.h03_ncav_trend(xs), H.h05_multifactor(xs), H.h06_ncav_nobankrupt(xs),
                   H.h08_grahamnum_meanrev(xs, p), H.RidgeRank(xs, p)]
        strats += [H.h_regime(G.g04(xs, 0.25), p, idx), H.h_regime(G.g01(xs, 2 / 3), p, idx), H.h_regime(G.g03(xs), p, idx)]
        strats += [H.vmm_graham_filter(p, xs, idx, lambda x: (x.cr >= 1.5) & (x.pos5 >= 4) & (x.pe3 > 0), "H02_VMM+graham_strength"),
                   H.vmm_graham_filter(p, xs, idx, lambda x: (x.pe3 > 0) & (x.pe3 * x.pb <= 50), "H02b_VMM+not_expensive"),
                   H.vmm_graham_filter(p, xs, idx, lambda x: (x.pos5 >= 5) & (x.cr >= 1.2) & (x.accruals < 0.1), "H02c_VMM+earnings_quality")]
        strats += [with_stop(G.g04(xs, 0.25), p, "fixed", 0.2), with_stop(G.g04(xs, 0.25), p, "trail", 0.25),
                   with_stop(G.g01(xs, 2 / 3), p, "fixed", 0.3), with_stop(G.g01(xs, 2 / 3), p, "trail", 0.3)]
        strats += [Random(xs, 20, "M", s) for s in range(10)] + [Random(xs, 20, "A", s) for s in range(10)]
        import pickle
        ck = f"{RES}/partial_{mkt}.json"; rk = f"{RES}/rets_{mkt}.parquet"
        json.dump(p.audit, open(f"{RES}/clean_audit_{mkt}.json", "w"), indent=1); xk = f"{os.environ.get('GRAHAM_DATA', HERE + '/data_cache')}/xs_{mkt}_clean1.pkl"
        res = json.load(open(ck)) if os.path.exists(ck) else {}
        rets = {c: v for c, v in pd.read_parquet(rk).items()} if os.path.exists(rk) else {}
        if os.path.exists(xk):
            try: xs.c = pickle.load(open(xk, "rb"))
            except Exception: pass
        budget = float(os.environ.get("TIME_BUDGET_S", "17000")); tstart = time.time()
        for s in strats:
            if s.name in res and s.name in rets: continue
            if time.time() - tstart > budget:
                print("time budget reached; checkpoint saved, rerun to continue", flush=True); return
            t1 = time.time()
            try:
                E, T, fees = run(p, s, cfg, start=START[mkt])
                m, r = metrics(E, T, fees)
                m["splits"] = V.splits(r)
                res[s.name] = m; rets[s.name] = r
                E.resample("W").last().to_csv(f"{RES}/equity_{mkt}_{s.name}.csv.gz")
                if len(T): T.to_csv(f"{RES}/trades_{mkt}_{s.name}.csv.gz", index=False)
                json.dump(res, open(ck, "w"), default=str); pd.DataFrame(rets).to_parquet(rk)
                if len(xs.c) and (not os.path.exists(xk) or time.time() - os.path.getmtime(xk) > 600):
                    pickle.dump(xs.c, open(xk, "wb"))
                print(f"{mkt} {s.name}: final {m['final_capital']:.0f} cagr {m['cagr']:.3f} mdd {m['max_drawdown']:.2f} trades {m.get('trades')} ({time.time()-t1:.0f}s)", flush=True)
            except Exception as e:
                log.append({"mkt": mkt, "strategy": s.name, "error": repr(e), "tb": traceback.format_exc()[-800:]})
                print("FAILED", s.name, repr(e), flush=True)
        # allocation family (G10/G11/G12)
        ac = pd.DataFrame({"S": p.adj[idx], "B": p.adj[BOND[mkt]]}).dropna()
        ao = pd.DataFrame({"S": p.adj_open[idx], "B": p.adj_open[BOND[mkt]]}).reindex(ac.index).fillna(ac)
        ac, ao = ac[ac.index >= START[mkt]], ao[ao.index >= START[mkt]]
        dts = ac.index
        sched = {"monthly": range(1, 13), "quarterly": (3, 6, 9, 12), "semiannual": (6, 12), "annual": (12,)}
        S_ = ac.S; dd = S_ / S_.rolling(252, min_periods=20).max() - 1
        ey = None
        for w in (0.25, 0.5, 0.75):
            for nm, months in sched.items():
                E, ntr, fees = AL.run_alloc(ac, ao, lambda d, w=w: {"S": w, "B": 1 - w}, AL.period_ends(dts, months))
                m, r = metrics(E, pd.DataFrame(), fees); m["trades"] = ntr; m["splits"] = V.splits(r)
                k = f"G11_{int(w*100)}stock_{nm}"; res[k] = m; rets[k] = r
        # valuation-based (ADAPT): more stocks after drawdowns (Mr. Market pessimism), bounded 25..75 (Graham's band)
        def mr(d):
            x = dd.get(d, 0)
            w = 0.75 if x <= -0.20 else (0.5 if x <= -0.10 else 0.25)
            return {"S": w, "B": 1 - w}
        E, ntr, fees = AL.run_alloc(ac, ao, mr, AL.period_ends(dts, range(1, 13)))
        m, r = metrics(E, pd.DataFrame(), fees); m["trades"] = ntr; m["splits"] = V.splits(r); res["G10_G11_drawdown_band_25_75"] = m; rets["G10_G11_drawdown_band_25_75"] = r
        def panic(d):
            return {"S": 1.0, "B": 0.0} if dd.get(d, 0) <= -0.2 else {"S": 0.0, "B": 1.0}
        E, ntr, fees = AL.run_alloc(ac, ao, panic, set(dts))
        m, r = metrics(E, pd.DataFrame(), fees); m["trades"] = ntr; m["splits"] = V.splits(r); res["G10_panic_buy_index_dd20"] = m; rets["G10_panic_buy_index_dd20"] = r
        E, ntr, fees = AL.run_alloc(ac, ao, lambda d: {"S": 1.0}, {dts[0]})
        m, r = metrics(E, pd.DataFrame(), fees); m["trades"] = ntr; m["splits"] = V.splits(r); res["INDEX_buy_and_hold"] = m; rets["INDEX_buy_and_hold"] = r
        # G12 DCA: same $5,000 total; lump sum vs 12 monthly vs drawdown-triggered
        me = sorted(pd.Series(dts, index=dts).groupby([dts.year, dts.month]).max())
        dca = {}
        for nm, contrib, cap in (("lump", {}, 5000.0),):
            pass
        def alloc_once(capital, contrib, fn, days):
            E, ntr, fees = AL.run_alloc(ac[["S"]], ao[["S"]], fn, days, capital=capital, contrib=contrib)
            return E, ntr, fees
        tests = {}
        tests["G12_lump_sum"] = alloc_once(5000, {}, lambda d: {"S": 1.0}, {dts[0]})
        c12 = {d: 5000 / 12 for d in me[1:12]}
        tests["G12_dca_12_months"] = alloc_once(5000 / 12, c12, lambda d: {"S": 1.0}, {dts[0]} | set(c12))
        tests["G12_dca_quarterly_8q"] = alloc_once(625, {d: 625 for d in me[3:24:3]}, lambda d: {"S": 1.0}, {dts[0]} | set(me[3:24:3]))
        # drawdown accumulation: hold cash, deploy 25% of remaining each month index is >=10% off high (max 24 months, then all-in)
        cash_left = {"v": 5000.0}
        for k, (E, ntr, fees) in tests.items():
            m, r = metrics(E, pd.DataFrame(), fees); m["trades"] = ntr; res[k] = m; rets[k] = r
        # event study (holding periods) for main screens
        es = {}
        for s in strats:
            if isinstance(s, ScreenStrategy) and s.pick is not None and s.name.split("_")[0] in ("G01", "G02", "G03", "G04", "G05", "G06", "G07", "G08", "G13", "G15", "H01", "H05"):
                try: es[s.name] = event_study(p, xs, s, p.dates[p.dates >= START[mkt]])
                except Exception as e: es[s.name] = repr(e)
        # validation vs VMM
        R = pd.DataFrame(rets)
        vm = R["VMM_benchmark"]
        sr = (R.mean() / R.std()).replace([np.inf, -np.inf], np.nan)
        n_trials = R.shape[1] - 20  # random controls excluded
        rand_cagr = [res[k]["cagr"] for k in res if k.startswith("RANDOM_")]
        for k in res:
            if k not in R: continue
            res[k]["p_not_beating_vmm_bootstrap"] = V.block_bootstrap_p(R[k] - vm, n=500) if k != "VMM_benchmark" else None
            res[k]["deflated_sharpe_prob"] = V.deflated_sharpe(R[k], n_trials, float(sr.var()))
            res[k]["pct_of_random_controls_beaten"] = round(float(np.mean([res[k]["cagr"] > c for c in rand_cagr])), 2) if rand_cagr else None
            vnp = res["VMM_benchmark"]["net_profit"]
            res[k]["x_vmm_net_profit"] = round(res[k]["net_profit"] / vnp, 2) if vnp > 0 else None
        cand = [c for c in R.columns if not c.startswith(("RANDOM_", "G12_"))]
        summary[mkt] = {"results": res, "event_study": es, "pbo_all_configs": V.pbo(R[cand]),
                        "n_configs": len(cand), "runtime_s": round(time.time() - t0)}
        # untouched TEST-period fresh-start runs ($5,000 on 2019-01-01): VMM + top 5 chosen on TRAIN+VALIDATION only
        pre = {k: v["splits"]["validation"].get("sharpe", -9) if v.get("splits") else -9 for k, v in res.items()
               if not k.startswith(("RANDOM_", "G12_", "VMM"))}
        pre = {k: (v if np.isfinite(v) else -9) for k, v in pre.items()}
        top = sorted(pre, key=pre.get, reverse=True)[:5]
        test = {}
        byname = {s.name: s for s in strats}
        for k in ["VMM_benchmark"] + top:
            if k in byname:
                s = byname[k]
                if hasattr(s, "peak"): s.peak = {}
                if isinstance(s, H.RidgeRank): s.hist = []
                E, T, fees = run(p, s, cfg, start="2019-01-02")
                m, _ = metrics(E, T, fees); m.pop("annual_returns", None); test[k] = m
        vt = test["VMM_benchmark"]["net_profit"]
        for k in test: test[k]["x_vmm_net_profit"] = round(test[k]["net_profit"] / vt, 2) if vt > 0 else None
        summary[mkt]["test_period_fresh_runs"] = {"selected_on_validation_sharpe": top, "runs": test}
        json.dump(summary, open(f"{RES}/summary_{'_'.join(MARKETS)}.json", "w"), indent=1, default=str)
    json.dump(log, open(f"{RES}/failures_{'_'.join(MARKETS)}.json", "w"), indent=1)


if __name__ == "__main__":
    main()
