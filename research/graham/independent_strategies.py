"""Frozen legacy Graham rules and independent VMM challengers."""
import numpy as np
import pandas as pd

from backtest import Strategy
from independent_panel import INDEX
from independent_vmm import ResearchRules, VMMReference, benchmark, variants
from strategies import graham as G, hybrids as H
from strategies.common import ScreenStrategy


class Cash(Strategy):
    name = "CASH"
    n = 1

    def decide(self, d, held):
        return []


class LegacyVMM(VMMReference):
    """Archived Graham branch's VMM rule approximated on the corrected ledger."""
    def __init__(self, p, name="VMM_ARCHIVED_GRAHAM_RULES", allowed=None):
        super().__init__(p, name=name, index_symbol=INDEX[p.mkt],
                         rules=ResearchRules(max_slots=20, review_months=(), hold_days=0, loss_halt=1.))
        self.is_stock = self.columns.isin(p.stock_symbols)
        self.allowed = allowed

    def _snapshot(self, d):
        i = self.dates.get_loc(d)
        if self._i == i:
            return
        super()._snapshot(d)
        self._eligible = (self.is_stock & self._observed(self._close) & np.isfinite(self._ret)
                          & (self.raw[i] >= 2.) & (self.dvol20[i] >= 1_000_000.))
        if self._eligible.any():
            self._entry_cut, self._exit_cut = np.quantile(self._ret[self._eligible], [.9, .6])
        else:
            self._entry_cut, self._exit_cut = np.inf, -np.inf

    def exit_now(self, d, sym, position):
        self._snapshot(d)
        j = self.col[sym]
        price = self._close[j]
        if not self._observed(price):
            return False
        peak = max(self._peaks.get(sym, price), price)
        self._peaks[sym] = peak
        return price < self._sma[j] or self._ret[j] < self._exit_cut or price < .72 * peak

    def decide(self, d, held):
        names = super().decide(d, held)
        if self.allowed is not None and any(s not in held for s in names):
            allowed = self.allowed(d)
            return [s for s in names if s in held or s in allowed]
        return names

    def purchase_budget(self, d, symbol, equity):
        return equity / self.n


class Challenger(VMMReference):
    def __init__(self, p, name, xs, *, pullback=None, adaptive=False, blend=None):
        super().__init__(p, name=name, index_symbol=INDEX[p.mkt], xs=xs)
        self.pullback, self.adaptive, self.blend = pullback, adaptive, blend
        self.adaptive_peaks = {}

    def begin_day(self, d, positions, cash, equity):
        super().begin_day(d, positions, cash, equity)
        self.adaptive_peaks = {s: v for s, v in self.adaptive_peaks.items() if s in positions}

    def exit_now(self, d, sym, position):
        if super().exit_now(d, sym, position):
            return True
        if not self.adaptive:
            return False
        j, i = self.col[sym], self.dates.get_loc(d)
        hist = self.adj[max(0, i - 20):i + 1, j]
        if len(hist) != 21 or not self._observed(hist).all():
            return False
        peak = max(self.adaptive_peaks.get(sym, hist[-1]), hist[-1])
        self.adaptive_peaks[sym] = peak
        stop = np.clip(2 * np.std(hist[1:] / hist[:-1] - 1) * np.sqrt(20), .10, .25)
        return hist[-1] < peak * (1 - stop)

    def decide(self, d, held):
        out = super().decide(d, held)
        names = [s for s in out if s not in held]
        month = pd.Timestamp(d.year, d.month, 1)
        if self.pullback and names:
            i = self.dates.get_loc(d)
            hist = self.adj[max(0, i - 19):i + 1, [self.col[s] for s in names]]
            finite = self._observed(hist).all(axis=0)
            pct = np.divide(hist[-1], np.where(finite, np.where(np.isfinite(hist), hist, -np.inf).max(axis=0), np.nan)) - 1
            a, b = self.pullback
            eligible = finite & (pct >= -b) & (pct <= -a) & (hist[-1] > hist[-2])
            names = [s for s, ok in zip(names, eligible) if ok]
        if self.blend and names:
            # Reuse the last observed month end. The current month cannot be
            # identified as complete using a future price observation.
            date = self.dates.searchsorted(month) - 1
            f = self.xs(self.dates[date]).reindex(names) if date >= 0 else self.xs(d).reindex(names)
            gn = np.sqrt(22.5 * f.eps3_now.where(f.eps3_now > 0) * f.bvps.where(f.bvps > 0))
            val = (gn / f.price).rank(pct=True)
            qual = (f.roe.rank(pct=True) + f.pos5.rank(pct=True)) / 2
            mom = pd.Series(self._ret[[self.col[s] for s in names]], index=names).rank(pct=True)
            if self.blend == "graham_quality":
                accepted = val.notna() & (f.price <= .75 * gn) & (f.pos5 >= 4)
                names = mom[accepted].sort_values(ascending=False, kind="stable").index.tolist()
            else:
                score = .6 * mom + .2 * qual.fillna(.5) + .2 * val.fillna(.5)
                names = score.sort_values(ascending=False, kind="stable").index.tolist()
        return sorted(held) + names


def _with_stop(strat, panel, mode, stop):
    old_exit, old_days = strat.exit_now, strat.decision_days
    basis, peaks, decisions = {}, {}, set()

    def schedule(dates):
        decisions.clear()
        decisions.update(old_days(dates))
        return decisions

    def exit_now(d, s, pos):
        if d in decisions and old_exit(d, s, pos):
            return True
        px = panel.adj.at[d, s]
        if not np.isfinite(px):
            return False
        key = (s, pos["entry_date"])
        initial = pos.get("basis_signal", np.nan)
        basis.setdefault(key, initial if np.isfinite(initial) and initial > 0 else px)
        peaks[key] = max(peaks.get(key, basis[key]), px)
        return px < (basis[key] if mode == "fixed" else peaks[key]) * (1 - stop)

    strat.daily_exits = True
    strat.decision_days, strat.exit_now = schedule, exit_now
    strat.name += f"+{mode}stop{int(stop * 100)}"
    return strat


def _dividend_quality(xs):
    def pick(x):
        x = G.liquid(x, 100_000)
        pay = x.divpaid / (x.eps * x.shares)
        c = x[(x.pos5 >= 5) & (x.divpaid > 0) & pay.between(0, .6) & (x.divpaid <= x.fcf)
              & (x.accruals < .05) & ((x.shares / x.sh_lag3) < 1.06)
              & x.pe3.between(0, 20, inclusive="right") & (x.div_ttm > 0)]
        return c.sort_values("div_ttm", ascending=False, kind="stable")
    return ScreenStrategy(xs, "G13_div_quality", pick, None, "A", 10**6, 20, keep=False)


class RandomControl(ScreenStrategy):
    def __init__(self, xs, freq, seed):
        super().__init__(xs, f"RANDOM_{freq}_{seed}", None, None, freq, 10**6, 20, keep=False)
        self.rng = np.random.default_rng(seed)

    def decide(self, d, held):
        x = G.liquid(self.xs(d))
        x = x[x.eps.notna()]
        return list(self.rng.choice(x.index.values, min(20, len(x)), replace=False))


def stock_cases(panel, xs):
    idx = INDEX[panel.mkt]
    output = [benchmark(panel), Cash(), LegacyVMM(panel)]
    output.extend(_dividend_quality(xs) if s.name == "G13_div_quality" else s for s in G.all_originals(xs))
    output.extend([H.h01_value_momentum(xs), H.h03_ncav_trend(xs), H.h05_multifactor(xs),
                   H.h06_ncav_nobankrupt(xs), H.h08_grahamnum_meanrev(xs, panel), H.RidgeRank(xs, panel)])
    output.extend(H.h_regime(s, panel, idx) for s in (G.g04(xs, .25), G.g01(xs), G.g03(xs)))
    allowed = {}
    filters = {
        "H02_VMM+graham_strength": lambda x: (x.cr >= 1.5) & (x.pos5 >= 4) & (x.pe3 > 0),
        "H02b_VMM+not_expensive": lambda x: (x.pe3 > 0) & (x.pe3 * x.pb <= 50),
        "H02c_VMM+earnings_quality": lambda x: (x.pos5 >= 5) & (x.cr >= 1.2) & (x.accruals < .1),
    }

    def monthly_pass(d, name, check):
        i = panel.dates.searchsorted(pd.Timestamp(d.year, d.month, 1)) - 1
        if i < 0:
            return set()
        last = panel.dates[i]
        key = (name, last)
        if key not in allowed:
            x = xs(last)
            allowed[key] = set(x.index[check(x)])
        return allowed[key]

    for name, check in filters.items():
        output.append(LegacyVMM(panel, name, lambda d, n=name, c=check: monthly_pass(d, n, c)))
    output.extend([_with_stop(G.g04(xs, .25), panel, "fixed", .20),
                   _with_stop(G.g04(xs, .25), panel, "trail", .25),
                   _with_stop(G.g01(xs), panel, "fixed", .30),
                   _with_stop(G.g01(xs), panel, "trail", .30)])
    def completed_month_xs(d):
        i = panel.dates.searchsorted(pd.Timestamp(d.year, d.month, 1)) - 1
        return xs(panel.dates[i] if i >= 0 else d)

    output.extend(variants(panel, completed_month_xs))
    output.extend([
        Challenger(panel, "VMM_PULLBACK_3_8", xs, pullback=(.03, .08)),
        Challenger(panel, "VMM_PULLBACK_5_12", xs, pullback=(.05, .12)),
        Challenger(panel, "VMM_ADAPTIVE_EXIT", xs, adaptive=True),
        Challenger(panel, "VMM_GRAHAM_NUMBER_QUALITY", xs, blend="graham_quality"),
        Challenger(panel, "VMM_QUALITY_VALUE_MOMENTUM", xs, blend="quality_value"),
        Challenger(panel, "VMM_PULLBACK_QUALITY_ADAPTIVE", xs, pullback=(.03, .08),
                   adaptive=True, blend="quality_value"),
    ])
    output.extend(RandomControl(xs, freq, seed) for freq in ("M", "A") for seed in range(10))
    return output
