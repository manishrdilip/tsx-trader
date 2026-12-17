"""Independent VMM signal rules for the Graham research comparison.

The Canadian reference is a frozen approximation of the TFSA workflow defaults
in 92051ac. See MODEL_SCOPE for the differences from production. The module
only consumes completed historical bars and the research ledger's state.
"""

from dataclasses import dataclass
import numpy as np
import pandas as pd


SOURCE_COMMIT = "92051acb5756be78a47db579ff309e8cf44f0cec"
SOURCE_BLOBS = {
    "vmm_bot/plan.py": "4ce3e055f50c39705d5993421a35d7bd76431310",
    ".github/workflows/vmm_bot.yml": "65c4eb6c7c861246e088c38dd6b739333dad98cc",
}
MODEL_SCOPE = (
    "Frozen workflow defaults, fresh cash account, no existing holdings or live settings.",
    "The dated research universe includes delisted common shares. The Canadian reference "
    "ranks TSX (.TO) shares and uses XIU. The US analog ranks USD shares and uses SPY.",
    "Momentum and moving averages use the panel's causal signal prices. Price bounds and "
    "turnover use nominal contemporaneous units. Yahoo adjusted price screens can differ.",
    "The common research ledger uses the next observed open, whole shares, and stated fees. "
    "It does not model the production 9:40/13:40 order schedules, day limits, partial fills, "
    "or live brokerage and tax-account state.",
    "Uninvested cash remains cash. Production ETF parking and funding, external holdings, "
    "current VIX and XIU intraday shocks, manual and AI blocks are outside the reference.",
    "The seven-calendar-day equity halt uses research close marks. Quarterly review follows "
    "the first completed session in the applicable quarter month.",
)
EXCLUDED = frozenset({
    "XIU.TO", "AIQ.TO", "SPCX.TO", "SPCX", "LCFS.TO", "TWM.TO",
    "VEQT.TO", "VFV.TO", "XIC.TO", "XBB.TO", "XSB.TO", "SPY.US", "AGG.US",
    "IEF.US", "QQQ.US", "VTI.US", "IWM.US",
})
QUARTER_MONTHS = (1, 4, 7, 10)
PRODUCTION_MIN_PRICE = 1.
PRODUCTION_MAX_PRICE = 100.
PRODUCTION_MIN_DOLLAR_VOLUME = 300_000.
MIN_HISTORY = 253
DATA_WINDOW = 504
SMA_WINDOW = 200
STOP_DRAW_DOWN = .28


@dataclass(frozen=True)
class ResearchRules:
    max_slots: int = 8
    review_months: tuple = QUARTER_MONTHS
    hold_days: int = 182
    spare_cash_gate: float = 300.
    loss_halt: float = .15
    valuation_weight: float = 0.
    minimum_breadth: float = 0.
    calm: bool = False


class VMMReference:
    daily_exits = True
    keep_until_exit = True

    def __init__(self, panel, *, name, index_symbol, rules=None, xs=None):
        self.p = panel
        self.name = name
        self.rules = rules if rules is not None else ResearchRules()
        self.n = self.rules.max_slots
        self.xs = xs
        self.columns = panel.adj.columns
        self.dates = panel.adj.index
        if not self.dates.is_unique or not self.dates.is_monotonic_increasing:
            raise ValueError("VMM reference requires a unique chronological calendar")
        if index_symbol not in self.columns:
            raise ValueError(f"Missing VMM regime index {index_symbol}")
        self.index = self.columns.get_loc(index_symbol)
        self.col = {symbol: i for i, symbol in enumerate(self.columns)}
        raw = getattr(panel, "raw_close", None)
        raw = panel.close if raw is None else raw
        if not (raw.index.equals(self.dates) and raw.columns.equals(self.columns)
                and panel.dvol20.index.equals(self.dates) and panel.dvol20.columns.equals(self.columns)):
            raise ValueError("Mismatched VMM price and turnover axes")
        self.adj = panel.adj.to_numpy(copy=False)
        self.raw = raw.to_numpy(copy=False)
        self.dvol20 = panel.dvol20.to_numpy(copy=False)
        stocks = frozenset(panel.stock_symbols) - EXCLUDED - {index_symbol}
        self.is_stock = np.array([
            ticker in stocks and str(ticker).removesuffix("_dl").endswith(".TO" if index_symbol == "XIU.TO" else ".US")
            for ticker in self.columns
        ])
        self._i = None
        self._sum = np.zeros(len(self.columns), dtype=float)
        self._count = np.zeros(len(self.columns), dtype=np.int32)
        self._history = np.zeros(len(self.columns), dtype=np.int32)
        self.decision_days(self.dates)

    def decision_days(self, dates):
        """Reset portfolio-specific state for each fresh study window."""
        dates = pd.DatetimeIndex(dates)
        first = ~dates.to_period("M").duplicated()
        self._review = set(dates[first & dates.month.isin(self.rules.review_months)])
        self._peaks = {}
        self._blocked = set()
        self._session_equity = []
        self._head = 0
        self._halted = False
        self._cash = None
        return set(dates)

    @staticmethod
    def _observed(row):
        return np.isfinite(row) & (row > 0)

    def _rolling_close(self, i, prior_i):
        if prior_i is None or i != prior_i + 1:
            prices = self.adj[max(0, i-DATA_WINDOW+1):i+1]
            finite = self._observed(prices)
            self._history[:] = finite.sum(axis=0)
            self._count[:] = finite[-SMA_WINDOW:].sum(axis=0)
            self._sum[:] = np.where(finite[-SMA_WINDOW:], prices[-SMA_WINDOW:], 0).sum(axis=0, dtype=float)
            return

        now = self.adj[i]
        good = self._observed(now)
        self._history += good
        self._count += good
        self._sum += np.where(good, now, 0)
        if i >= SMA_WINDOW:
            removed = self.adj[i-SMA_WINDOW]
            known = self._observed(removed)
            self._count -= known
            self._sum -= np.where(known, removed, 0)
        if i >= DATA_WINDOW:
            self._history -= self._observed(self.adj[i-DATA_WINDOW])

    def _snapshot(self, d):
        i = self.dates.get_loc(d)
        if self._i == i:
            return
        self._rolling_close(i, self._i)
        self._i = i
        self._close = self.adj[i]
        self._sma = np.divide(self._sum, SMA_WINDOW, out=np.full_like(self._sum, np.nan),
                              where=self._count == SMA_WINDOW)
        self._ret = np.full(len(self.columns), np.nan)
        if i >= 252:
            prior = self.adj[i-252]
            np.divide(self._close, prior, out=self._ret, where=self._observed(prior))
            self._ret -= 1.
        self._eligible = (
            self.is_stock & self._observed(self._close) & np.isfinite(self._ret)
            & (self._history >= MIN_HISTORY)
            & (self.raw[i] >= PRODUCTION_MIN_PRICE)
            & (self.raw[i] <= PRODUCTION_MAX_PRICE)
            & (self.dvol20[i] >= PRODUCTION_MIN_DOLLAR_VOLUME)
        )
        self._above = self._close > self._sma
        if self._eligible.any():
            self._entry_cut, self._exit_cut = np.quantile(self._ret[self._eligible], [.9, .6])
        else:
            self._entry_cut, self._exit_cut = np.inf, -np.inf

    def begin_day(self, d, positions, cash, equity):
        self._cash = cash
        self._peaks = {symbol: peak for symbol, peak in self._peaks.items() if symbol in positions}
        expiration = d - pd.Timedelta(days=7)
        while self._head < len(self._session_equity) and self._session_equity[self._head][0] < expiration:
            self._head += 1
        recent = self._session_equity[self._head:]
        peak_equity = max((marked for _, marked in recent), default=equity)
        self._halted = equity < peak_equity * (1 - self.rules.loss_halt)
        self._session_equity.append((d, equity))

    def exit_now(self, d, sym, position):
        self._snapshot(d)
        j = self.col[sym]
        price = self._close[j]
        if not self._observed(price):
            return False
        peak = max(self._peaks.get(sym, price), price)
        self._peaks[sym] = peak
        if price <= peak * (1 - STOP_DRAW_DOWN):
            self._blocked.add(sym)
            return True
        if self.rules.review_months and (
            d not in self._review or (d-position["entry_date"]).days < self.rules.hold_days
        ):
            return False
        return price < self._sma[j] or self._ret[j] < self._exit_cut

    def _calm(self, ranked):
        """Apply the RRSP's calm and residual-strength filter to qualified names."""
        if len(ranked) < 4:
            return ranked
        history = np.r_[ranked, self.index]
        prices = self.adj[self._i-252:self._i+1, history]
        changes = np.full((len(prices)-1, len(history)), np.nan, dtype=float)
        np.divide(prices[1:], prices[:-1], out=changes,
                  where=self._observed(prices[:-1]) & self._observed(prices[1:]))
        returns = pd.DataFrame(changes - 1.)
        market = returns.pop(len(ranked))
        variance = market.var()
        if not np.isfinite(variance) or variance <= 0:
            return ranked[:0]
        beta = returns.apply(lambda stock: stock.cov(market)) / variance
        residual = returns - np.outer(market, beta)
        past = residual.iloc[:-21]
        residual_strength = (past.sum() / past.std()).rank(pct=True)
        vol_rank = returns.tail(60).std().rank(pct=True)
        return ranked[(vol_rank <= .5) & (residual_strength > .5)]

    def decide(self, d, held):
        held = sorted(held)
        if len(held) >= self.n or self._halted:
            return held
        if (self.rules.review_months and d not in self._review
                and (self._cash is None or self._cash < self.rules.spare_cash_gate)):
            return held
        self._snapshot(d)
        if not self._above[self.index]:
            return held
        if self.rules.minimum_breadth and (
            not self._eligible.any() or self._above[self._eligible].mean() < self.rules.minimum_breadth
        ):
            return held
        candidates = np.flatnonzero(self._eligible & (self._ret >= self._entry_cut) & self._above)
        if not len(candidates):
            return held
        ranked = candidates[np.argsort(-self._ret[candidates], kind="stable")]
        if self.rules.calm:
            ranked = self._calm(ranked)
        names = [self.columns[j] for j in ranked
                 if self.columns[j] not in held and self.columns[j] not in self._blocked]
        if self.rules.valuation_weight > 0 and len(names) > 1:
            financials = self.xs(d).reindex(names)
            eps = financials["eps3"]
            bvps = financials["bvps"]
            score = np.sqrt(22.5 * eps.where(eps > 0) * bvps.where(bvps > 0)) / financials["price"]
            valuation = score.rank(pct=True).fillna(.5)
            momentum = pd.Series(self._ret[[self.col[sym] for sym in names]], index=names).rank(pct=True)
            weight = self.rules.valuation_weight
            names = list((momentum*(1-weight)+valuation*weight).sort_values(ascending=False, kind="stable").index)
        return held + names

    def purchase_budget(self, d, symbol, equity):
        slots = min(self.n, max(5, int(equity // 400.)))
        return min(equity / slots, max(800., .10 * equity))


def benchmark(panel, index_symbol=None):
    """Return the frozen Canadian TFSA reference or explicitly labeled US analog."""
    canada = str(panel.mkt).upper() in {"CA", "CANADA", "TSX"}
    index_symbol = index_symbol or ("XIU.TO" if canada else "SPY.US")
    region = "CA_TFSA" if index_symbol == "XIU.TO" else "US_TFSA_ANALOG"
    return VMMReference(panel, name=f"VMM_{region}_REFERENCE_APPROX", index_symbol=index_symbol)


def variants(panel, xs=None, index_symbol=None):
    """Return preregistered VMM research alternatives, with the same calendar and ledger."""
    default = benchmark(panel, index_symbol)
    selected_index = default.columns[default.index]
    region = "CA" if selected_index == "XIU.TO" else "US_ANALOG"
    policies = [
        ("DAILY_CALM_APPROX", ResearchRules(max_slots=20, review_months=(), hold_days=0, calm=True), None),
        ("RISK_MANAGED", ResearchRules(loss_halt=.08, minimum_breadth=.50), None),
    ]
    if xs is not None:
        policies.append(("VALUE_TIEBREAK", ResearchRules(valuation_weight=.20), xs))
    return [
        VMMReference(panel, name=f"VMM_{region}_{name}", index_symbol=selected_index, rules=rules, xs=source)
        for name, rules, source in policies
    ]
