import numpy as np, pandas as pd
from backtest import Strategy


class XSCache:
    def __init__(self, panel):
        self.p, self.c = panel, {}

    def __call__(self, d):
        if d not in self.c:
            self.c[d] = self.p.xs(d)
        return self.c[d]


class ScreenStrategy(Strategy):
    """Generic Graham-style screen: pick() returns ranked candidates; holdings are kept until
    exit rule fires (fair value reached / screen broken / max hold), checked on decision days."""
    keep_until_exit = True
    freq = "M"          # M monthly, Q quarterly, A annual (decisions on last trading day)
    max_hold_days = 730

    def __init__(self, xs, name, pick, exit_rule=None, freq="M", max_hold_days=730, n=20, keep=True):
        self.xs, self.name, self.pick, self.exit_rule = xs, name, pick, exit_rule
        self.freq, self.max_hold_days, self.n, self.keep_until_exit = freq, max_hold_days, n, keep

    def decision_days(self, dates):
        s = pd.Series(dates, index=dates)
        if self.freq == "M": g = [dates.year, dates.month]
        elif self.freq == "Q": g = [dates.year, (dates.month - 1) // 3]
        else: g = [dates.year, dates.month >= 4]  # A: once a year after annual filings (last day of March)
        days = s.groupby(g).max()
        if self.freq == "A": days = days[days.dt.month == 3]
        return set(days)

    def decide(self, d, held):
        x = self.xs(d)
        self._x = x
        c = self.pick(x)
        return list(c.index[: self.n]) if c is not None else []

    def exit_now(self, d, sym, p):
        if (d - p["entry_date"]).days >= self.max_hold_days:
            return True
        x = getattr(self, "_x", None)
        if x is None or sym not in x.index:
            return False
        return bool(self.exit_rule(x.loc[sym], p)) if self.exit_rule else False
