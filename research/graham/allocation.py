"""G10 (index-level Mr. Market), G11 (stock/bond allocation), G12 (dollar-cost averaging).
Same cost rules as backtest.py: whole shares, 0.5% fee per trade, next-open fills, no leverage."""
import numpy as np, pandas as pd


def run_alloc(px_close, px_open, weight_fn, rebal_days, capital=5000.0, fee=0.005, contrib=None, slip=0.0005):
    """px_*: DataFrame [date x assets] adjusted prices. weight_fn(d) -> dict asset->target weight."""
    assets = list(px_close.columns)
    sh = {a: 0 for a in assets}; cash = capital; fees = 0.0; pending = None
    rows, trades = [], 0
    contrib = contrib or {}
    put_in = capital
    for k, d in enumerate(px_close.index):
        if d in contrib: cash += contrib[d]; put_in += contrib[d]
        if pending is not None:
            o = px_open.loc[d]
            val = cash + sum(sh[a] * o[a] for a in assets if np.isfinite(o[a]))
            tgt = {a: int(val * pending.get(a, 0) / (o[a] * (1 + slip) * (1 + fee))) if np.isfinite(o[a]) else sh[a] for a in assets}
            for a in assets:  # sells first
                if tgt[a] < sh[a]:
                    q = sh[a] - tgt[a]; g = q * o[a] * (1 - slip); cash += g * (1 - fee); fees += g * fee; sh[a] = tgt[a]; trades += 1
            for a in assets:
                if tgt[a] > sh[a]:
                    unit = o[a] * (1 + slip) * (1 + fee)
                    q = min(tgt[a] - sh[a], int(cash // unit))
                    if q > 0:
                        cash -= q * unit; fees += q * o[a] * (1 + slip) * fee; sh[a] += q; trades += 1
            pending = None
        c = px_close.loc[d]
        mv = sum(sh[a] * c[a] for a in assets if np.isfinite(c[a]))
        rows.append((d, cash + mv, mv, put_in))
        if d in rebal_days or d in contrib:
            pending = weight_fn(d)
    E = pd.DataFrame(rows, columns=["date", "equity", "invested", "contributed"]).set_index("date")
    return E, trades, fees


def period_ends(dates, months):
    s = pd.Series(dates, index=dates)
    m = s.groupby([dates.year, dates.month]).max()
    return set(m[m.dt.month.isin(months)])
