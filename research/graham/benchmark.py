"""VMM v1 re-implemented from vmm_bot/plan.py rules on the SAME point-in-time universe (incl. delisted):
Buy: 12m return in top 10%, close > 200d SMA, index (XIU/SPY) > its 200d SMA, free slot (max 20).
Sell (daily): close < 200d SMA, or 12m return below top-40% cut, or 28% below peak since entry.
Not modelled: monthly vol-split XIU leg (bot runs with INDEX_LEG=false), VEQT parking, VIX guard,
loss-halt. Optional `allowed(d)` filter makes Graham+VMM hybrids."""
import numpy as np, pandas as pd
from backtest import Strategy


def add_bench(panel, syms):
    import os
    from panel import DC
    for s in syms:
        fp = f"{DC}/bench_{s.replace('.', '_')}.parquet"
        if not os.path.exists(fp) or s in panel.adj.columns: continue
        b = pd.read_parquet(fp); b["date"] = pd.to_datetime(b.date); b = b.set_index("date")
        f = b.adjusted_close / b.close
        for attr, ser in (("adj", b.adjusted_close), ("close", b.close), ("adj_open", b.open * f),
                          ("dvol", b.close * 0 + 1e9), ("dvol20", b.close * 0 + 1e9)):
            m = getattr(panel, attr)
            m[s] = ser.reindex(m.index)
    panel.g = panel.g.reindex(columns=panel.adj.columns, fill_value=1.0)


class VMM(Strategy):
    daily_exits = True
    keep_until_exit = True

    def __init__(self, panel, index_sym, name="VMM", allowed=None, n=20, trail=0.28, min_price=2.0, min_dvol=1e6):
        self.p, self.name, self.allowed, self.n, self.trail = panel, name, allowed, n, trail
        A = panel.adj
        self.r12 = A / A.shift(252) - 1
        self.sma = A.rolling(200, min_periods=200).mean()
        elig = (panel.close >= min_price) & (panel.dvol20 >= min_dvol)
        r = self.r12.where(elig)
        bench_cols = [c for c in A.columns if not c.endswith(("." + panel.mkt,)) and c in (index_sym,)]
        r = r.drop(columns=[c for c in ("XIU.TO", "XBB.TO", "XSB.TO", "SPY.US", "AGG.US", "IEF.US", "VEQT.TO", "XIC.TO") if c in r.columns])
        self.top10 = r.quantile(0.9, axis=1)
        self.top40 = r.quantile(0.6, axis=1)
        self.rr = r
        idx = A[index_sym]
        self.reg = idx > idx.rolling(200, min_periods=200).mean()
        self.peak = {}

    def decision_days(self, dates):
        return set(dates)

    def exit_now(self, d, s, p):
        c = self.p.adj.at[d, s]; sm = self.sma.at[d, s]; r = self.r12.at[d, s]
        if not np.isfinite(c): return False
        pk = max(self.peak.get((s, p["entry_date"]), 0), c); self.peak[(s, p["entry_date"])] = pk
        if np.isfinite(sm) and c < sm: return True
        if np.isfinite(r) and r < self.top40.at[d]: return True
        return self.trail > 0 and c < pk * (1 - self.trail)

    def decide(self, d, held):
        if len(held) >= self.n or not bool(self.reg.get(d, False)):
            return list(held)
        r = self.rr.loc[d]
        ok = (r >= self.top10.at[d]) & (self.p.adj.loc[d] > self.sma.loc[d])
        c = r[ok].dropna().sort_values(ascending=False)
        if self.allowed is not None:
            al = self.allowed(d)
            c = c[c.index.isin(al)]
        return list(held) + [s for s in c.index if s not in held]
