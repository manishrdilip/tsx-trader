"""Independent as-traded historical portfolio simulation for the Graham audit."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from math import floor, isfinite

import numpy as np
import pandas as pd

try:
    from .audit_ledger import Ledger
    from .backtest import slippage
except ImportError:
    from audit_ledger import Ledger
    from backtest import slippage


@dataclass(frozen=True)
class Split:
    date: object
    sym: str
    ratio: float
    cash_in_lieu: float | None = None


@dataclass(frozen=True)
class Dividend:
    ex_date: object
    sym: str
    event_id: str
    per_share: float
    pay_date: object | None = None


@dataclass(frozen=True)
class Terminal:
    date: object
    sym: str
    cash_per_share: float | None
    reason: str


@dataclass(frozen=True)
class Review:
    date: object
    sym: str
    reason: str


@dataclass(frozen=True)
class Actions:
    splits: tuple = ()
    dividends: tuple = ()
    terminals: tuple = ()
    reviews: tuple = ()


@dataclass
class Cfg:
    capital: float = 5000.
    fee: float = .005
    max_pos: int = 20
    min_dvol: float = 20_000.
    max_pct_dvol: float = .05
    min_price: float = .20
    min_slot: float = 0.
    settlement_sessions: int = 0
    contributions: dict = field(default_factory=dict)
    execution_delay_sessions: int = 0
    record_order_log: bool = False
    liquidity_slippage: bool = True
    fx_spread: float = 0.
    stale_mark_sessions: int = 20
    opening_limits: tuple[float, float] | None = None


@dataclass(frozen=True)
class Order:
    signal: pd.Timestamp
    session: int
    ready: int
    symbol: str
    slip: float
    reason: str
    budget: float = 0.
    fraction: float = 1.
    limit: float | None = None


TRADE_COLUMNS = (
    "sym", "entry", "exit", "ret", "pnl", "why", "days", "shares",
    "entry_px", "exit_px", "entry_fee", "exit_fee", "buy_signal", "sell_signal",
    "dividends", "cash_in_lieu",
)


def _session(value):
    return pd.Timestamp(value).tz_localize(None).normalize()


def _panel_arrays(panel):
    """Cache aligned views on the shared research panel."""
    cached = getattr(panel, "_independent_execution_arrays", None)
    if cached is not None:
        return cached
    opening = panel.raw_open
    closing = getattr(panel, "raw_close", None)
    if closing is None:
        closing = panel.close
    volume = panel.dvol20
    signal = getattr(panel, "adj", closing)
    dates = pd.DatetimeIndex(opening.index)
    if dates.tz is not None or not dates.equals(dates.normalize()) or dates.has_duplicates or not dates.is_monotonic_increasing:
        raise ValueError("Raw opening prices require sorted distinct tz-naive exchange dates")
    if opening.columns.has_duplicates:
        raise ValueError("Raw opening prices require unambiguous symbol columns")
    for frame in (closing, volume, signal):
        if not opening.index.equals(frame.index) or not opening.columns.equals(frame.columns):
            raise ValueError("Open, close, liquidity and signal frames must share dates and symbols")
    exchange = getattr(panel, "mkt", "CA")
    if exchange in ("CA", "CAD"):
        fx_open = fx_close = np.ones(len(dates))
    elif exchange in ("US", "USD"):
        fx_open = _rates(panel.fx_open, dates)
        fx_close = _rates(panel.fx_close, dates)
    else:
        raise ValueError("The independent engine accepts Canadian and US listings")
    result = (
        dates, {sym: i for i, sym in enumerate(opening.columns)},
        opening.to_numpy(copy=False), closing.to_numpy(copy=False),
        volume.to_numpy(copy=False), signal.to_numpy(copy=False), fx_open, fx_close,
    )
    # Panels are immutable across matched runs. Slot-only adapters can build their
    # own cached frame views without changing their interface.
    if hasattr(panel, "__dict__"):
        panel._independent_execution_arrays = result
    return result


def _rates(rates, dates):
    """Open and close FX inputs are dated CAD per unit of listing currency."""
    if isinstance(rates, pd.Series) and not dates.equals(rates.index):
        raise ValueError("Currency rates must share the exchange date index")
    values = np.asarray(rates, dtype=float)
    if values.shape != (len(dates),) or np.isinf(values).any() or np.any(values <= 0):
        raise ValueError("Invalid CAD-per-listing-currency FX rate vector")
    return values


def _schedule_actions(actions, dates, first, stop, columns):
    schedule = defaultdict(list)

    def add(date, kind, item):
        if _session(date) < dates[first] or _session(date) > dates[stop - 1]:
            return
        day = dates.searchsorted(_session(date))
        if day < stop and item.sym in columns:
            schedule[day].append((_session(date), kind, item))

    seen = set()
    for split in actions.splits:
        key = split.sym, _session(split.date)
        if key in seen or not Ledger.valid(split.ratio):
            raise ValueError("Duplicate or invalid split")
        seen.add(key)
        add(split.date, "split", split)
    for dividend in actions.dividends:
        if not dividend.event_id or dividend.event_id in seen or not Ledger.valid(dividend.per_share):
            raise ValueError("Duplicate or invalid dividend")
        seen.add(dividend.event_id)
        add(dividend.ex_date, "ex", dividend)
        if dividend.pay_date is not None:
            if _session(dividend.pay_date) < _session(dividend.ex_date):
                raise ValueError("Dividend payment precedes ex date")
            add(dividend.pay_date, "pay", dividend)
    for terminal in actions.terminals:
        key = "terminal", terminal.sym
        if key in seen or not terminal.reason:
            raise ValueError("Every dated issuer cessation needs a unique record and rationale")
        if terminal.cash_per_share is not None and (
            not isfinite(terminal.cash_per_share) or terminal.cash_per_share < 0
        ):
            raise ValueError("Invalid documented per-share settlement")
        seen.add(key)
        add(terminal.date, "terminal", terminal)
    for review in getattr(actions, "reviews", ()):
        add(review.date, "review", review)
    return {
        day: tuple((kind, item) for _, kind, item in sorted(events, key=lambda row: row[0]))
        for day, events in schedule.items()
    }


def _cached_actions(panel, actions, dates, first, stop, columns):
    if actions is None:
        return {}
    cache = getattr(panel, "_independent_action_schedule", None)
    if cache is not None and cache[0] is actions and cache[1:3] == (first, stop):
        return cache[3]
    schedule = _schedule_actions(actions, dates, first, stop, columns)
    if hasattr(panel, "__dict__"):
        panel._independent_action_schedule = (actions, first, stop, schedule)
    return schedule


class _Book:
    def __init__(self, cfg, recovery, convert_currency):
        self.cfg = cfg
        self.recovery = recovery
        self.ledger = Ledger(cash=float(cfg.capital), fee=float(cfg.fee))
        self.position = {}
        self.marks = {}
        self.last_mark_date = {}
        self.mark_gap = {}
        self.mark_gap_events = []
        self.settlements = defaultdict(float)
        self.contributed = float(cfg.capital)
        self.pending_cash = 0.
        self.dividend_claims = {}
        self.fx_spread = cfg.fx_spread if convert_currency else 0.
        self.convert_currency = convert_currency
        self.trades = []
        self.orders = []
        self.unresolved = []
        self.count = Counter()
        self.gross_turnover = 0.
        self.slippage_paid = 0.
        self.fx_paid = 0.
        self.restricted = set()

    def fund(self, session, contribution):
        settling = self.settlements.pop(session, 0.)
        self.ledger.cash += settling + contribution
        self.pending_cash -= settling
        self.contributed += contribution

    def _mark_value(self, symbol):
        mark = self.marks[symbol]
        if self.mark_gap.get(symbol, 0) >= self.cfg.stale_mark_sessions:
            return mark * self.recovery
        return mark

    def invested(self):
        return sum(n * self._mark_value(s) for s, n in self.ledger.shares.items())

    def equity(self):
        return self.ledger.cash + self.invested() + sum(self.ledger.receivables.values()) + self.pending_cash

    def mark(self, day, row, columns, fx):
        stale = 0
        for symbol in self.ledger.shares:
            price = row[columns[symbol]]
            if Ledger.valid(price):
                self.marks[symbol] = price * fx
                self.last_mark_date[symbol] = day
                self.mark_gap[symbol] = 0
            else:
                stale += 1
                age = self.mark_gap.get(symbol, 0) + 1
                self.mark_gap[symbol] = age
                if age == self.cfg.stale_mark_sessions:
                    self.mark_gap_events.append(dict(
                        symbol=symbol, date=day.date().isoformat(), missing_sessions=age,
                        scenario_value=self.ledger.shares[symbol] * self.marks[symbol] * self.recovery,
                        latest_mark_date=self.last_mark_date[symbol].date().isoformat(),
                    ))
                    self.count["stale_mark_scenario_events"] += 1
        self.count["stale_position_sessions"] += stale
        return stale

    def _log(self, side, order, day, result, quantity=0, price=None):
        self.count[f"{side}_{result}"] += 1
        if self.cfg.record_order_log:
            self.orders.append({
                "date": day.date().isoformat(), "signal": order.signal.date().isoformat(),
                "side": side, "sym": order.symbol, "reason": order.reason,
                "status": result, "quantity": quantity, "price": price,
            })

    def buy(self, order, day, price, causal_basis, fx):
        symbol = order.symbol
        if not Ledger.valid(price):
            self._log("buy", order, day, "no_valid_open")
            return False
        before = self.ledger.cash
        cad_price = float(price * fx)
        combined_slip = (1 + order.slip) * (1 + self.fx_spread) - 1
        n = self.ledger.buy(symbol, cad_price, order.budget, combined_slip)
        if not n:
            self._log("buy", order, day, "unaffordable")
            return False
        fee = self.ledger.events[-1][-1]
        self.position[symbol] = dict(
            entry_date=day, entry_px=float(price), basis_signal=causal_basis,
            broker_average=float(price * (1 + order.slip)),
            cost=before - self.ledger.cash, sh=n, signal=order.signal, fee=fee,
            dividends=0., cash_in_lieu=0.,
        )
        self.marks[symbol] = cad_price
        self.last_mark_date[symbol] = day
        self.mark_gap[symbol] = 0
        self.gross_turnover += n * cad_price * (1 + order.slip)
        self.slippage_paid += n * cad_price * order.slip
        self.fx_paid += n * cad_price * (1 + order.slip) * self.fx_spread
        self._log("buy", order, day, "filled", n, float(price))
        return True

    def _close(self, symbol, day, shares, received, reason, price, fee=0., sell_signal=None, partial_lot=None):
        lot = partial_lot
        if lot is None:
            lot = self.position.pop(symbol)
            self.marks.pop(symbol, None)
            self.last_mark_date.pop(symbol, None)
        self.mark_gap.pop(symbol, None)
        pnl = received + lot["dividends"] + lot["cash_in_lieu"] - lot["cost"]
        closed = dict(
            sym=symbol, entry=lot["entry_date"], exit=day,
            pnl=pnl, ret=pnl / lot["cost"], why=reason, days=(day - lot["entry_date"]).days,
            shares=shares, entry_px=lot["entry_px"], exit_px=price,
            entry_fee=lot["fee"], exit_fee=fee, buy_signal=lot["signal"], sell_signal=sell_signal,
            dividends=lot["dividends"], cash_in_lieu=lot["cash_in_lieu"],
        )
        self.trades.append(closed)
        lot["closed_trade"] = closed

    def sell(self, order, day, session, price, fx):
        symbol = order.symbol
        shares = self.ledger.shares[symbol]
        if not Ledger.valid(price):
            self._log("sell", order, day, "no_valid_open")
            return False
        held = shares
        if order.fraction < 1:
            shares = floor(held * order.fraction)
            if shares == 0:
                self._log("sell", order, day, "below_one_share")
                return True
            if self.convert_currency:
                raise ValueError("Partial exits require CAD accounting")
        before = self.ledger.cash
        cad_price = float(price * fx)
        combined_slip = 1 - (1 - order.slip) * (1 - self.fx_spread)
        if not self.ledger.sell(symbol, cad_price, combined_slip, units=shares if shares != held else None):
            raise RuntimeError("Valid opening sell failed")
        fee = self.ledger.events[-1][-1]
        received = self.ledger.cash - before
        if self.cfg.settlement_sessions:
            self.ledger.cash -= received
            self.settlements[session + self.cfg.settlement_sessions] += received
            self.pending_cash += received
        self.gross_turnover += shares * cad_price * (1 - order.slip)
        self.slippage_paid += shares * cad_price * order.slip
        self.fx_paid += shares * cad_price * (1 - order.slip) * self.fx_spread
        partial_lot = None
        if shares != held:
            remaining = self.position[symbol]
            partial_lot = dict(remaining)
            for key in ("cost", "fee", "dividends", "cash_in_lieu"):
                partial_lot[key] *= shares / held
                remaining[key] -= partial_lot[key]
            remaining["sh"] = held - shares
            remaining["partial_completed"] = True
        self._close(symbol, day, shares, received, order.reason, float(price), fee, order.signal, partial_lot)
        self._log("sell", order, day, "filled", shares, float(price))
        return True

    def _split(self, action, day, fx):
        symbol = action.sym
        n = self.ledger.shares[symbol]
        exact = n * action.ratio
        shares = floor(exact + 1e-9)
        fractional = exact - shares
        amount = 0.
        if fractional > 1e-8 and not Ledger.valid(action.cash_in_lieu):
            # Actual whole shares still changed. Keep the unpaid fractional
            # entitlement separately and assign no spendable cash to it.
            if shares:
                self.ledger.shares[symbol] = shares
            else:
                self.ledger.shares.pop(symbol)
            self.unresolved.append(dict(
                symbol=symbol, date=day.date().isoformat(), reason="unpriced_split_fraction",
                fractional_shares=fractional,
            ))
        else:
            before = self.ledger.cash
            cil = action.cash_in_lieu
            self.ledger.split(symbol, action.ratio, cil * fx if cil is not None else None)
            amount = self.ledger.cash - before
        self.position[symbol]["cash_in_lieu"] += amount
        self.position[symbol]["sh"] = shares
        if "broker_average" in self.position[symbol]:
            self.position[symbol]["broker_average"] /= action.ratio
        self.count["splits_applied"] += 1
        if shares:
            self.marks[symbol] /= action.ratio
        else:
            self._close(symbol, day, 0, 0., "cash_in_lieu" if amount else "unpriced_split_fraction", None)

    def _terminal(self, action, day, fx):
        symbol = action.sym
        shares = self.ledger.shares[symbol]
        amount = action.cash_per_share * fx if action.cash_per_share is not None else None
        reason = "documented_terminal"
        if amount is None:
            amount = self.marks[symbol] * self.recovery
            reason = "unresolved_terminal_scenario"
            self.unresolved.append(dict(
                symbol=symbol, date=day.date().isoformat(), reason=action.reason,
                scenario_cash_per_share=amount, shares=shares,
                latest_mark_date=self.last_mark_date[symbol].date().isoformat(),
            ))
        self.ledger.terminal_event(symbol, amount, action.reason)
        self._close(symbol, day, shares, amount * shares, reason,
                    action.cash_per_share)
        self.count[reason] += 1

    def revalue_dividends(self, fx):
        for event_id, (native, lot) in self.dividend_claims.items():
            value = native * fx
            adjustment = value - self.ledger.receivables[event_id]
            self.ledger.receivables[event_id] = value
            lot["dividends"] += adjustment
            closed = lot.get("closed_trade")
            if closed is not None:
                closed["dividends"] += adjustment
                closed["pnl"] += adjustment
                closed["ret"] = closed["pnl"] / lot["cost"]

    def apply_actions(self, day, events, fx):
        self.revalue_dividends(fx)
        for kind, action in events:
            if kind == "terminal":
                self.restricted.add(action.sym)
                if action.sym in self.ledger.shares:
                    self._terminal(action, day, fx)
            elif kind == "pay":
                if action.event_id in self.ledger.receivables:
                    self.ledger.dividend_pay(action.event_id)
                    self.dividend_claims.pop(action.event_id, None)
                    self.count["dividends_paid"] += 1
            elif action.sym in self.ledger.shares:
                if kind == "split":
                    self._split(action, day, fx)
                elif kind == "review":
                    self.unresolved.append(dict(symbol=action.sym, date=day.date().isoformat(),
                                                reason=action.reason))
                    self.count["unverified_corporate_action"] += 1
                else:
                    self.ledger.dividend_ex(action.sym, action.event_id, action.per_share * fx)
                    lot = self.position[action.sym]
                    lot["dividends"] += self.ledger.receivables[action.event_id]
                    if self.convert_currency:
                        self.dividend_claims[action.event_id] = (
                            self.ledger.shares[action.sym] * action.per_share, lot
                        )
                    self.count["dividends_earned"] += 1

    def quarantine_final(self, symbol, day):
        shares = self.ledger.shares[symbol]
        scenario_value = shares * self.marks[symbol] * self.recovery
        self.unresolved.append(dict(
            symbol=symbol, date=day.date().isoformat(), reason="no_final_open",
            shares=shares, scenario_value=scenario_value,
            latest_mark_date=self.last_mark_date[symbol].date().isoformat(),
        ))
        self.count["unresolved_final_position"] += 1
        return scenario_value


def run(panel, strat, cfg=None, start=None, end=None, *, actions=None, recovery=0.):
    """Run a dated, long-only CAD portfolio with as-traded shares.

    A strategy sees only closed-session decisions via its callbacks. Orders wait
    for the first eligible raw opening price. Fresh ranks replace pending buys,
    while pending exits remain valid. Actual final orders are precommitted to
    the final opening price. A missing terminal opening price remains an
    unresolved holding, valued at the stated recovery fraction for this view.
    Holdings with a long quote gap use the same valuation scenario and retain
    their slot. A reopened quote replaces the scenario mark prospectively.
    For US listings, the input supplies causal CAD-per-USD FX rates. Trading
    and mark values are CAD and broker share quantities are integral USD units.
    """
    cfg = cfg or Cfg()
    if not Ledger.valid(cfg.capital) or not 0 <= cfg.fee < 1 or not 0 <= recovery <= 1:
        raise ValueError("Invalid starting capital, fee or unresolved recovery scenario")
    if not 0 <= cfg.fx_spread < .5:
        raise ValueError('Invalid modeled FX spread')
    if cfg.max_pos < 1 or cfg.min_slot < 0 or cfg.min_dvol < 0 or cfg.min_price < 0:
        raise ValueError("Invalid position and liquidity thresholds")
    delay = getattr(cfg, "execution_delay_sessions", 0)
    if not isinstance(delay, int) or delay < 0:
        raise ValueError("Execution delay must be a nonnegative integer")
    if not isinstance(cfg.settlement_sessions, int) or cfg.settlement_sessions < 0:
        raise ValueError("Settlement delay must be a nonnegative integer")
    if not isinstance(cfg.stale_mark_sessions, int) or cfg.stale_mark_sessions < 1:
        raise ValueError("Stale mark cutoff must be a positive session count")
    dates, columns, opening, closing, liquidity, signal, fx_open, fx_close = _panel_arrays(panel)
    convert_currency = getattr(panel, 'mkt', 'CA') in ('US', 'USD')
    first = dates.searchsorted(_session(start)) if start is not None else 0
    stop = dates.searchsorted(_session(end), side="right") if end is not None else len(dates)
    if first >= stop:
        raise ValueError("No exchange sessions inside the requested run")
    active = dates[first:stop]
    if not (np.isfinite(fx_open[first:stop]).all() and np.isfinite(fx_close[first:stop]).all()):
        raise ValueError("The requested US replay includes sessions without a known prior FX rate")
    decisions = set(strat.decision_days(active))
    actions_by_day = _cached_actions(panel, actions, dates, first, stop, columns)
    contributions = {_session(d): float(v) for d, v in cfg.contributions.items()}
    if any(not isfinite(v) or v < 0 for v in contributions.values()):
        raise ValueError("Contributions must be nonnegative finite CAD amounts")
    book = _Book(cfg, recovery, convert_currency)
    pending_buys, pending_sells = {}, {}
    equity_rows = []
    begin_day = getattr(strat, "begin_day", None)
    size = getattr(strat, "purchase_budget", None)
    keep_until_exit = getattr(strat, "keep_until_exit", False)
    use_slip = getattr(cfg, "liquidity_slippage", True)
    exit_order = getattr(strat, "exit_order", None)
    limits = cfg.opening_limits
    if limits is not None and (len(limits) != 2 or not limits[0] >= 1 > limits[1] > 0):
        raise ValueError("Expected opening buy markup and sell markdown multipliers")

    def order(symbol, day, session, reason, budget=0., fraction=1.):
        dv = liquidity[session, columns[symbol]] * fx_close[session] if session >= 0 else np.nan
        limit = None
        if limits is not None and reason != "final_open":
            signal_price = closing[session, columns[symbol]]
            if Ledger.valid(signal_price):
                limit = round(signal_price * limits[0 if budget > 0 else 1], 2)
        return Order(day, session, session + 1 + delay, symbol, slippage(dv) if use_slip else 0.,
                     reason, budget, fraction, limit)

    def allowed_at_open(item, price, buying, splits):
        if limits is None:
            return True
        if item.symbol in splits or item.limit is None or not Ledger.valid(price):
            return False
        compared = price * (1 + item.slip if buying else 1 - item.slip)
        return compared <= item.limit if buying else compared >= item.limit

    for i in range(first, stop):
        day = dates[i]
        book.fund(i, contributions.get(day, 0.))
        events = actions_by_day.get(i, ())
        day_splits = {action.sym: action.ratio for kind, action in events if kind == "split"}
        book.apply_actions(day, events, fx_open[i])

        if i == stop - 1:
            # This order is determined by the preregistered horizon, before
            # today's open. Use the last day only for actual opening fills.
            # Pending research signals do not enter positions at liquidation.
            previous = dates[i-1] if i else day
            unresolved_value = 0.
            for symbol in tuple(book.ledger.shares):
                final_order = order(symbol, previous, i - 1, "final_open")
                if not book.sell(final_order, day, i, opening[i, columns[symbol]], fx_open[i]):
                    unresolved_value += book.quarantine_final(symbol, day)
            equity = book.ledger.cash + book.pending_cash + sum(book.ledger.receivables.values()) + unresolved_value
            equity_rows.append((day, equity, unresolved_value, book.contributed,
                                book.ledger.cash, sum(book.ledger.receivables.values()),
                                book.pending_cash, len(book.ledger.shares)))
            break

        for symbol, sell_order in tuple(pending_sells.items()):
            if limits is not None and i >= sell_order.ready:
                price = opening[i, columns[symbol]]
                if symbol in book.ledger.shares and allowed_at_open(sell_order, price, False, day_splits):
                    book.sell(sell_order, day, i, price, fx_open[i])
                elif symbol in book.ledger.shares:
                    book.count["opening_sell_limit_not_filled"] += 1
                    book._log("sell", sell_order, day, "opening_limit_not_filled")
                pending_sells.pop(symbol)
                continue
            if symbol not in book.ledger.shares or (
                i >= sell_order.ready and book.sell(sell_order, day, i, opening[i, columns[symbol]], fx_open[i])
            ):
                pending_sells.pop(symbol)
        buying = tuple(pending_buys.items())
        for symbol, buy_order in buying:
            if symbol in book.restricted or symbol in book.ledger.shares:
                pending_buys.pop(symbol)
                continue
            if i < buy_order.ready:
                continue
            if len(book.ledger.shares) >= cfg.max_pos:
                if limits is not None:
                    pending_buys.pop(symbol)
                continue
            j = columns[symbol]
            px = opening[i, j]
            if not allowed_at_open(buy_order, px, True, day_splits):
                book.count["opening_buy_limit_not_filled"] += 1
                book._log("buy", buy_order, day, "opening_limit_not_filled")
                pending_buys.pop(symbol)
                continue
            known_raw = closing[i-1, j]
            known_signal = signal[i-1, j]
            basis = float(px)
            if Ledger.valid(px) and Ledger.valid(known_raw) and Ledger.valid(known_signal):
                basis *= known_signal / known_raw * day_splits.get(symbol, 1.)
            if book.buy(buy_order, day, px, basis, fx_open[i]):
                pending_buys.pop(symbol)
            elif limits is not None:
                pending_buys.pop(symbol)

        stale = book.mark(day, closing[i], columns, fx_close[i])
        book.revalue_dividends(fx_close[i])
        equity = book.equity()
        marked_invested = book.invested()
        equity_rows.append((day, equity, marked_invested, book.contributed,
                            book.ledger.cash, sum(book.ledger.receivables.values()),
                            book.pending_cash, stale))
        if book.ledger.cash < -1e-7 or equity < -1e-7:
            raise RuntimeError("Simulated portfolio overdrew its cash or equity")

        if begin_day is not None:
            begin_day(day, book.position, book.ledger.cash, equity)
        if getattr(strat, "daily_exits", False):
            for symbol, position in book.position.items():
                if exit_order is None:
                    if symbol not in pending_sells and strat.exit_now(day, symbol, position):
                        pending_sells[symbol] = order(symbol, day, i, "exit_signal")
                    continue
                pending = pending_sells.get(symbol)
                if pending and pending.fraction == 1:
                    continue
                decision = exit_order(day, symbol, position)
                if decision is not None and (pending is None or decision[1] == 1):
                    reason, fraction = decision
                    pending_sells[symbol] = order(symbol, day, i, reason, fraction=fraction)
        if day not in decisions:
            continue
        # A daily strategy may wait for yesterday's open fill. Keep a pending
        # schedule during the delay sensitivity so new signals cannot move an
        # already committed order perpetually out of reach.
        if delay and any(i < item.ready for item in pending_buys.values()):
            continue
        wanted = strat.decide(day, set(book.position))
        if wanted is None:
            continue
        wanted = tuple(dict.fromkeys(wanted))
        wanted_set = set(wanted)
        for symbol in book.position:
            if symbol not in pending_sells and (
                symbol not in wanted_set and not keep_until_exit
                or not getattr(strat, "daily_exits", False) and keep_until_exit
                and strat.exit_now(day, symbol, book.position[symbol])
            ):
                pending_sells[symbol] = order(symbol, day, i, "rebalance")
        pending_buys.clear()
        for symbol in wanted:
            if symbol in book.position or symbol in book.restricted or symbol not in columns:
                continue
            j = columns[symbol]
            dv, raw_close = liquidity[i, j] * fx_close[i], closing[i, j] * fx_close[i]
            if not Ledger.valid(raw_close) or raw_close < cfg.min_price or not isfinite(dv) or dv < cfg.min_dvol:
                book.count["signal_liquidity_rejected"] += 1
                continue
            slot = size(day, symbol, equity) if size else max(equity / cfg.max_pos, cfg.min_slot)
            budget = min(slot, cfg.max_pct_dvol * dv)
            if not Ledger.valid(budget):
                continue
            pending_buys[symbol] = order(symbol, day, i, "entry_signal", budget)

    curve = pd.DataFrame(equity_rows, columns=[
        "date", "equity", "invested", "contributed", "cash", "receivables",
        "unsettled_cash", "stale_positions",
    ]).set_index("date")
    trades = pd.DataFrame(book.trades, columns=TRADE_COLUMNS)
    audit = dict(
        fees=float(book.ledger.fees), slippage=float(book.slippage_paid), fx_cost=float(book.fx_paid),
        currency="CAD", listing_currency=("USD" if convert_currency else "CAD"),
        turnover_gross=float(book.gross_turnover), counts=dict(book.count),
        orders=book.orders, unresolved=book.unresolved, mark_gaps=book.mark_gap_events,
        stale_mark_sessions=cfg.stale_mark_sessions,
        qualifying_terminal_values=not book.unresolved,
        unpaid_dividend_receivables={k: float(v) for k, v in book.ledger.receivables.items()},
        unsettled_sale_cash=float(book.pending_cash),
        unresolved_recovery_scenario=float(recovery), settlement_sessions=cfg.settlement_sessions,
        execution_delay_sessions=delay, final_session=active[-1].date().isoformat(),
    )
    return curve, trades, audit
