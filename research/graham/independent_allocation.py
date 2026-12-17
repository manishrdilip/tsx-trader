"""As-traded Graham ETF allocation cases on the common CAD research ledger."""

from dataclasses import dataclass, field, replace
from math import floor, isfinite, nextafter
import numpy as np
import pandas as pd

from independent_engine import (
    Cfg, Ledger, Order, TRADE_COLUMNS, _Book, _cached_actions, _panel_arrays,
    _session, slippage,
)

ASSETS = {"CA": ("XIU.TO", "XBB.TO"), "US": ("SPY.US", "IEF.US")}
FREQUENCIES = {
    "monthly": tuple(range(1, 13)),
    "quarterly": (3, 6, 9, 12),
    "semiannual": (6, 12),
    "annual": (12,),
}
CURVE_COLUMNS = (
    "date", "equity", "invested", "contributed", "cash", "receivables",
    "unsettled_cash", "stale_positions",
)


@dataclass(frozen=True)
class AllocationCase:
    name: str
    stock: str
    bond: str | None = None
    kind: str = "lump"
    stock_weight: float = 1.
    review: tuple = ()
    installments: int = 1
    months_per_installment: int = 1


def allocation_cases(panel):
    market = "US" if panel.mkt in ("US", "USD") else "CA"
    stock, bond = ASSETS[market]
    for weight in (.25, .50, .75):
        for frequency, months in FREQUENCIES.items():
            yield AllocationCase(
                f"G11_{int(weight*100)}stock_{frequency}", stock, bond,
                kind="static", stock_weight=weight, review=months,
            )
    yield AllocationCase(
        "G10_G11_drawdown_band_25_75", stock, bond, kind="band", review=FREQUENCIES["monthly"],
    )
    yield AllocationCase("G10_panic_buy_index_dd20", stock, bond, kind="panic")
    yield AllocationCase("INDEX_buy_and_hold", stock)
    yield AllocationCase("G12_lump_sum", stock)
    yield AllocationCase(
        "G12_dca_12_months", stock, kind="dca", installments=12, months_per_installment=1,
    )
    yield AllocationCase(
        "G12_dca_quarterly_8q", stock, kind="dca", installments=8, months_per_installment=3,
    )


class _AllocationBook(_Book):
    """Reuse fees, marks, actions and settlement for weighted-average partial lots."""

    def __init__(self, cfg, recovery, convert_currency):
        super().__init__(cfg, recovery, convert_currency)
        self.split_claims = {}

    def buy(self, order, day, price, causal_basis, fx):
        symbol = order.symbol
        existing = self.position.get(symbol)
        if not super().buy(order, day, price, causal_basis, fx):
            return False
        if existing is not None:
            added = self.position[symbol]
            shares = existing["sh"] + added["sh"]
            existing["entry_px"] = (
                existing["entry_px"] * existing["sh"] + added["entry_px"] * added["sh"]
            ) / shares
            existing["sh"] = shares
            existing["cost"] += added["cost"]
            existing["fee"] += added["fee"]
            self.position[symbol] = existing
        return True

    def take_partial(self, order, day, session, price, fx, quantity):
        symbol = order.symbol
        held = self.ledger.shares[symbol]
        if not 0 < quantity <= held:
            raise ValueError("Allocation sale exceeds whole shares held")
        if quantity == held:
            return self.sell(order, day, session, price, fx)
        if not Ledger.valid(price):
            return False

        existing = self.position[symbol]
        sold = dict(existing, sh=quantity)
        fraction = quantity / held
        for name in ("cost", "fee", "dividends", "cash_in_lieu"):
            sold[name] = existing[name] * fraction
            existing[name] -= sold[name]
        existing["sh"] -= quantity
        for event_id, (_, lot) in self.dividend_claims.items():
            weights = self.split_claims.get(event_id, [(lot, 1.)])
            updated = []
            for recipient, weight in weights:
                if recipient is existing:
                    updated.extend(((existing, weight * (1-fraction)), (sold, weight*fraction)))
                else:
                    updated.append((recipient, weight))
            self.split_claims[event_id] = updated
        mark = self.marks[symbol]
        marked = self.last_mark_date[symbol]
        gap = self.mark_gap.get(symbol, 0)
        self.position[symbol] = sold
        self.ledger.shares[symbol] = quantity
        if not self.sell(order, day, session, price, fx):
            raise RuntimeError("Validated partial sale failed")
        self.position[symbol] = existing
        self.ledger.shares[symbol] = held - quantity
        self.marks[symbol] = mark
        self.last_mark_date[symbol] = marked
        self.mark_gap[symbol] = gap
        return True

    def revalue_dividends(self, fx):
        for event_id in set(self.split_claims) - set(self.dividend_claims):
            del self.split_claims[event_id]
        for event_id, (native, lot) in self.dividend_claims.items():
            value = native * fx
            delta = value - self.ledger.receivables[event_id]
            self.ledger.receivables[event_id] = value
            for recipient, share in self.split_claims.get(event_id, [(lot, 1.)]):
                adjustment = delta * share
                recipient["dividends"] += adjustment
                closed = recipient.get("closed_trade")
                if closed is not None:
                    closed["dividends"] += adjustment
                    closed["pnl"] += adjustment
                    closed["ret"] = closed["pnl"] / recipient["cost"]


@dataclass
class _Pending:
    signal: pd.Timestamp
    session: int
    ready: int
    targets: dict
    slips: dict
    target_shares: dict = field(default_factory=dict)
    dca_remaining: float | None = None


def _exec_unit(book, price, fx, slip):
    return price * fx * (1 + slip) * (1 + book.fx_spread) * (1 + book.cfg.fee)


def _fill_pending(book, pending, i, d, marks, fx, *, split_events=()):
    spent = 0.
    for kind, action in split_events:
        if kind == "split" and action.sym in pending.target_shares:
            pending.target_shares[action.sym] = floor(pending.target_shares[action.sym] * action.ratio + 1e-9)
    if i < pending.ready:
        return spent
    available = []
    for symbol, amount in tuple(pending.targets.items()):
        if symbol in book.restricted:
            pending.targets.pop(symbol)
            continue
        price = marks[symbol]
        if not Ledger.valid(price):
            book.count["allocation_open_unavailable"] += 1
            continue
        slip = pending.slips[symbol]
        unit = _exec_unit(book, price, fx, slip)
        if symbol not in pending.target_shares:
            buyable = floor(amount / unit)
            pending.target_shares[symbol] = (
                book.ledger.shares.get(symbol, 0) + buyable if pending.dca_remaining is not None else buyable
            )
        wanted = pending.target_shares[symbol]
        held = book.ledger.shares.get(symbol, 0)
        order = Order(pending.signal, pending.session, pending.ready, symbol, slip, "allocation")
        if held > wanted:
            book.take_partial(order, d, i, price, fx, held - wanted)
        available.append((symbol, price, unit, order))

    for symbol, price, unit, order in available:
        remaining = pending.target_shares[symbol] - book.ledger.shares.get(symbol, 0)
        if remaining > 0:
            budget = nextafter(remaining * unit, float("inf"))
            if pending.dca_remaining is not None:
                budget = min(budget, max(0., pending.dca_remaining))
            before = book.ledger.cash
            book.buy(replace(order, budget=budget), d, price, price, fx)
            incurred = before - book.ledger.cash
            spent += incurred
            if pending.dca_remaining is not None:
                pending.dca_remaining -= incurred
        filled = pending.target_shares[symbol] <= book.ledger.shares.get(symbol, 0)
        if filled or book.pending_cash < unit or pending.dca_remaining is not None:
            pending.targets.pop(symbol)
    return spent


def _weight(case, drawdown):
    if case.kind == "band":
        return .75 if drawdown <= -.20 else .50 if drawdown <= -.10 else .25
    if case.kind == "panic":
        return 1. if drawdown <= -.20 else 0.
    return case.stock_weight


def run_allocation(panel, case, cfg=None, start=None, end=None, *, actions=None, recovery=0.):
    """Run a fully funded allocation against the same dates as the stock study."""
    cfg = cfg or Cfg()
    if (not Ledger.valid(cfg.capital) or not 0 <= cfg.fee < 1 or not 0 <= recovery <= 1
            or not 0 <= cfg.fx_spread < .5 or cfg.contributions):
        raise ValueError("Allocation requires fixed starting cash and valid execution costs")
    if not isinstance(cfg.settlement_sessions, int) or cfg.settlement_sessions < 0:
        raise ValueError("Settlement delay must be a nonnegative integer")
    delay = cfg.execution_delay_sessions
    if not isinstance(delay, int) or delay < 0:
        raise ValueError("Execution delay must be a nonnegative integer")
    dates, cols, opening, closing, liquidity, signal, fx_open, fx_close = _panel_arrays(panel)
    first = dates.searchsorted(_session(start)) if start is not None else 0
    stop = dates.searchsorted(_session(end), side="right") if end is not None else len(dates)
    if first >= stop:
        raise ValueError("No exchange sessions inside the requested allocation run")
    assets = (case.stock, case.bond) if case.bond else (case.stock,)
    if any(symbol not in cols for symbol in assets):
        raise ValueError(f"Missing ETF inputs for {case.name}")
    active = dates[first:stop]
    if not (np.isfinite(fx_open[first:stop]).all() and np.isfinite(fx_close[first:stop]).all()):
        raise ValueError("Allocation requires a known prior FX rate for every exchange session")
    month_ends = active[:-1][active[:-1].to_period("M") != active[1:].to_period("M")]
    month_reviews = set(month_ends[month_ends.month.isin(case.review)])
    installments = {active[0]}
    if case.kind == "dca":
        m = case.months_per_installment
        installments.update(month_ends[m:m*case.installments:m])
    exposures = pd.Series(signal[:, cols[case.stock]], index=dates)
    drawdown = exposures / exposures.rolling(252, min_periods=20).max() - 1.
    events = _cached_actions(panel, actions, dates, first, stop, cols)
    convert = panel.mkt in ("US", "USD")
    book = _AllocationBook(cfg, recovery, convert)
    rows = []
    pending = None
    released = 0.
    dca_spent = 0.
    previous_panic = None

    def slip(symbol, signal_session):
        if not cfg.liquidity_slippage:
            return 0.
        dvol = liquidity[signal_session, cols[symbol]] * fx_close[signal_session]
        return slippage(dvol)

    for i in range(first, stop):
        day = dates[i]
        book.fund(i, 0.)
        actions_today = events.get(i, ())
        book.apply_actions(day, actions_today, fx_open[i])
        if i == stop - 1:
            unresolved_value = 0.
            previous = max(0, i-1)
            for symbol in tuple(book.ledger.shares):
                order = Order(dates[previous], previous, i, symbol, slip(symbol, previous), "final_open")
                if not book.sell(order, day, i, opening[i, cols[symbol]], fx_open[i]):
                    unresolved_value += book.quarantine_final(symbol, day)
            receivables = sum(book.ledger.receivables.values())
            equity = book.ledger.cash + book.pending_cash + receivables + unresolved_value
            rows.append((day, equity, unresolved_value, book.contributed, book.ledger.cash,
                         receivables, book.pending_cash, len(book.ledger.shares)))
            break

        if pending:
            buy_prices = {symbol: opening[i, cols[symbol]] for symbol in pending.targets}
            spent = _fill_pending(book, pending, i, day, buy_prices, fx_open[i], split_events=actions_today)
            if case.kind == "dca":
                dca_spent += spent
            if not pending.targets:
                pending = None

        stale = book.mark(day, closing[i], cols, fx_close[i])
        book.revalue_dividends(fx_close[i])
        equity = book.equity()
        stock_mark = book.invested()
        rows.append((day, equity, stock_mark, book.contributed, book.ledger.cash,
                     sum(book.ledger.receivables.values()), book.pending_cash, stale))
        if equity < -1e-7 or book.ledger.cash < -1e-7 or dca_spent > released + 1e-7:
            raise RuntimeError("Allocation exceeded available funding")

        if case.kind in ("dca", "lump"):
            if day not in installments:
                continue
            if case.kind == "dca":
                released = min(cfg.capital, released + cfg.capital / case.installments)
                remaining = max(0., released - dca_spent)
                targets = {case.stock: remaining}
            else:
                targets = {case.stock: equity}
                remaining = None
        else:
            if case.kind != "panic" and day not in month_reviews:
                continue
            value = drawdown.iat[i]
            if case.kind != "static" and not isfinite(value):
                continue
            if any(not Ledger.valid(closing[i, cols[symbol]]) for symbol in assets):
                book.count["allocation_missing_signal_close"] += 1
                continue
            weight = _weight(case, value)
            if case.kind == "panic" and previous_panic == weight:
                continue
            targets = {case.stock: equity*weight, case.bond: equity*(1-weight)}
            remaining = None
        if pending is not None and i < pending.ready:
            continue
        if case.kind == "panic":
            previous_panic = weight
        pending = _Pending(day, i, i+1+delay, targets, {symbol: slip(symbol, i) for symbol in targets},
                           dca_remaining=remaining)

    curve = pd.DataFrame(rows, columns=CURVE_COLUMNS).set_index("date")
    trades = pd.DataFrame(book.trades, columns=TRADE_COLUMNS)
    audit = dict(
        fees=float(book.ledger.fees), slippage=float(book.slippage_paid), fx_cost=float(book.fx_paid),
        currency="CAD", listing_currency=("USD" if convert else "CAD"),
        turnover_gross=float(book.gross_turnover), counts=dict(book.count), orders=book.orders,
        unresolved=book.unresolved, qualifying_terminal_values=not book.unresolved,
        unpaid_dividend_receivables={key: float(v) for key, v in book.ledger.receivables.items()},
        unsettled_sale_cash=float(book.pending_cash), unresolved_recovery_scenario=float(recovery),
        settlement_sessions=cfg.settlement_sessions, execution_delay_sessions=delay,
        final_session=active[-1].date().isoformat(), dca_cash_released=released, dca_cash_spent=dca_spent,
        trade_cost_basis="weighted_average", opening_quantity_sized_from_precommitted_dollar_target=True,
        stale_mark_sessions=cfg.stale_mark_sessions, mark_gaps=book.mark_gap_events,
        panic_rebalances_on_weight_change=case.kind == "panic",
    )
    return curve, trades, audit
