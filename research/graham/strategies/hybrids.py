"""Modern hybrids (NOT Graham's methods): Graham screens combined with momentum/trend/regime/quality/ML."""
import numpy as np, pandas as pd
from strategies.common import ScreenStrategy
from strategies.graham import liquid, FIN, g01
from benchmark import VMM


def h01_value_momentum(xs, n=15):
    def pick(x):
        x = liquid(x, 200_000)
        pool = x[(x.pe3 > 0) & (x.pe3 * x.pb <= 22.5) & (x.cr >= 1.5) & (x.pos5 >= 5)]
        c = pool[pool.sma200_ok == True]
        return c.sort_values("mom12", ascending=False)
    return ScreenStrategy(xs, "H01_graham_pool_x_momentum", pick, None, "M", 10**6, n, keep=False)


def h03_ncav_trend(xs, k=2 / 3):
    base = g01(xs, k)
    def pick(x):
        c = base.pick(x)
        return c[c.sma200_ok == True]
    return ScreenStrategy(xs, "H03_NCAV_plus_200d_trend", pick, base.exit_rule, "M", 730, 20)


def h05_multifactor(xs, n=20):
    def pick(x):
        x = liquid(x, 200_000)
        x = x[(x.pe3 > 0) & (x.pb > 0) & (x.cr.notna() | x.sector.isin(FIN))]
        val = (1 / x.pe3).rank(pct=True) + (1 / x.pb).rank(pct=True)
        qual = x.roe.rank(pct=True) + x.pos5.rank(pct=True)
        mom = x.mom12.rank(pct=True)
        return x.assign(s=val / 2 + qual / 2 + mom).sort_values("s", ascending=False)
    return ScreenStrategy(xs, "H05_multifactor_value_quality_mom", pick, None, "M", 10**6, n, keep=False)


def h06_ncav_nobankrupt(xs, k=2 / 3):
    base = g01(xs, k)
    def pick(x):
        c = base.pick(x)
        return c[(c.equity > 0) & ~((c.ebit_ / c.ta < 0) & (c.cr < 1.5)) & (c.fcf.fillna(0) > -0.1 * c.ncav.abs())]
    return ScreenStrategy(xs, "H06_NCAV_plus_distress_filter", pick, base.exit_rule, "M", 730, 20)


def h08_grahamnum_meanrev(xs, panel, n=20):
    A = panel.adj
    def pick(x):
        x = liquid(x)
        gn = np.sqrt(22.5 * x.eps3_now.clip(lower=0) * x.bvps.clip(lower=0))
        c = x[(gn > 0) & (x.price <= 0.75 * gn)]
        d = getattr(x, "_d", None)
        return c.assign(r=c.price / gn.reindex(c.index)).sort_values("r")
    return ScreenStrategy(xs, "H08_grahamnum25_quarterly_reval", pick,
                          lambda r, p: r.price >= np.sqrt(22.5 * max(r.eps3_now, 0) * max(r.bvps, 0)), "Q", 504, n)


def h_regime(strat, panel, index_sym):
    """Graham screen + market regime: no new buys while index < 200d SMA."""
    A = panel.adj[index_sym]; reg = A > A.rolling(200, min_periods=200).mean()
    inner = strat.decide
    def decide(d, held):
        w = inner(d, held)
        return w if bool(reg.get(d, False)) else list(held)
    strat.decide = decide
    strat.name = strat.name + "+regime"
    return strat


def vmm_graham_filter(panel, xs, index_sym, rule, name):
    cache = {}
    dates = panel.adj.index
    me = pd.Series(dates, index=dates).groupby([dates.year, dates.month]).max()
    def allowed(d):
        k = me[me <= d]
        if not len(k): return set()
        m = k.iloc[-1]
        if m not in cache:
            x = xs(m); cache[m] = set(x[rule(x)].index)
        return cache[m]
    return VMM(panel, index_sym, name, allowed=allowed)


class RidgeRank(ScreenStrategy):
    """H09: walk-forward ridge regression ranking (ML). Trains at each annual decision on past
    cross-sections whose 12-month forward return was fully known before the decision date."""
    FEATS = ["pe3", "pb", "cr", "pos5", "roe", "mom12", "accruals", "div_years"]

    def __init__(self, xs, panel, n=20):
        super().__init__(xs, "H09_ML_ridge_rank", None, None, "A", 10**6, n, keep=False)
        self.panel = panel
        self.hist = []

    def _feat(self, x):
        f = pd.DataFrame({"ey": 1 / x.pe3.where(x.pe3 > 0), "by": 1 / x.pb.where(x.pb > 0), "cr": x.cr.clip(0, 10),
                          "pos5": x.pos5, "roe": x.roe.clip(-1, 1), "mom": x.mom12.clip(-1, 3),
                          "acc": x.accruals.clip(-1, 1), "dy": x.div_years.clip(0, 30)}, index=x.index)
        return f.rank(pct=True).fillna(0.5)

    def decide(self, d, held):
        x = liquid(self.xs(d), 100_000)
        A = self.panel.adj
        i = A.index.get_loc(d)
        X, Y = [], []
        for (dd, F) in self.hist:
            j = A.index.get_loc(dd)
            if j + 252 > i: continue
            fr = (A.iloc[j + 252] / A.iloc[j] - 1).reindex(F.index)
            m = fr.notna()
            if m.sum() > 20:
                X.append(F[m].values); Y.append(fr[m].rank(pct=True).values)
        F = self._feat(x)
        self.hist.append((d, F))
        if len(X) < 3:
            return []
        Xa, Ya = np.vstack(X), np.concatenate(Y)
        Xa = np.c_[np.ones(len(Xa)), Xa]
        w = np.linalg.solve(Xa.T @ Xa + 10 * np.eye(Xa.shape[1]), Xa.T @ Ya)
        s = np.c_[np.ones(len(F)), F.values] @ w
        return list(pd.Series(s, index=F.index).sort_values(ascending=False).index[: self.n])
