"""Offline paired execution fixtures. No venue adapter or authenticated API."""
from argparse import ArgumentParser
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
import gzip
import json
import sqlite3
import sys

import nautilus_trader
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.config import BacktestEngineConfig, LoggingConfig
from nautilus_trader.model.currencies import USD
from nautilus_trader.model.data import BookOrder, OrderBookDelta, OrderBookDeltas, QuoteTick
from nautilus_trader.model.enums import AccountType, BookAction, BookType, OmsType, OrderSide, TimeInForce, TriggerType
from nautilus_trader.model.objects import Money, Price, Quantity
from nautilus_trader.test_kit.providers import TestInstrumentProvider
from nautilus_trader.trading.strategy import Strategy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from quote_sized_execution import Book, Level, execute

AT = datetime(2026, 1, 5, 15, tzinfo=UTC)
STAMP = int(AT.timestamp()) * 10**9
INSTRUMENT = TestInstrumentProvider.equity(symbol="AUDIT", venue="SIM")
CENTS = Decimal("0.01")


class FixedOrder(Strategy):
    def __init__(self, side, limit, quantity, stop=None):
        super().__init__()
        self.side = side
        self.limit = limit
        self.quantity = quantity
        self.stop_level = stop
        self.submitted = False
        self.protected = False
        self.fills = []

    def on_start(self):
        if self.stop_level is not None:
            self.subscribe_quote_ticks(INSTRUMENT.id)
        else:
            self.subscribe_order_book_deltas(INSTRUMENT.id, BookType.L2_MBP, managed=False)

    def on_order_book_deltas(self, deltas):
        if self.submitted:
            return
        self.submitted = True
        self.submit_order(self.order_factory.limit(INSTRUMENT.id, self.side, Quantity.from_int(self.quantity),
                                                   Price.from_str(str(self.limit)), time_in_force=TimeInForce.IOC))

    def on_quote_tick(self, tick):
        if not self.submitted:
            self.submitted = True
            self.submit_order(self.order_factory.market(INSTRUMENT.id, OrderSide.BUY, Quantity.from_int(self.quantity)))

    def on_order_filled(self, fill):
        self.fills.append((fill.order_side.name, int(fill.last_qty.as_decimal()), fill.last_px.as_decimal(), fill.ts_event))
        if self.stop_level is not None and fill.order_side == OrderSide.BUY and not self.protected:
            self.protected = True
            self.submit_order(self.order_factory.stop_market(
                INSTRUMENT.id, OrderSide.SELL, Quantity.from_int(self.quantity), Price.from_str(str(self.stop_level)),
                trigger_type=TriggerType.BID_ASK, reduce_only=True))


def simulate(strategy, feed, book_type):
    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(bypass_logging=True)))
    try:
        engine.add_venue(venue=INSTRUMENT.id.venue, oms_type=OmsType.NETTING, account_type=AccountType.CASH,
                         starting_balances=[Money(5000, USD)], book_type=book_type)
        engine.add_instrument(INSTRUMENT)
        engine.add_data(feed)
        engine.add_strategy(strategy)
        engine.run()
        return strategy.fills
    finally:
        engine.dispose()


def order_book(levels):
    entries = [(OrderSide.BUY, "99.50", 100)] + [(OrderSide.SELL, price, shares) for price, shares in levels]
    deltas = [
        OrderBookDelta(INSTRUMENT.id, BookAction.ADD,
                       BookOrder(side, Price.from_str(price), Quantity.from_int(shares), i + 1),
                       128 if i == len(entries) - 1 else 0, i + 1, STAMP, STAMP)
        for i, (side, price, shares) in enumerate(entries)
    ]
    return OrderBookDeltas(INSTRUMENT.id, deltas)


def quote(bid, ask, t):
    return QuoteTick(INSTRUMENT.id, Price.from_str(bid), Price.from_str(ask),
                     Quantity.from_int(100), Quantity.from_int(100), t, t)


def matched_limit(name, levels, limit, qty):
    route = "SIM"
    book = Book(AT, "continuous", (Level(Decimal("99.50"), 100, route),),
                tuple(Level(Decimal(price), shares, route) for price, shares in levels), True)
    left = execute(book, "buy", qty, Decimal(limit), Decimal("1"), arrive_at=AT,
                   venues={route}, eligible_quantity=qty, cash=Decimal("5000"))
    fills = simulate(FixedOrder(OrderSide.BUY, limit, qty), [order_book(levels)], BookType.L2_MBP)
    got = sum(item[1] for item in fills)
    gross = sum((item[1] * item[2] for item in fills), Decimal(0))
    equal = (left["filled"], left["gross"]) == (got, gross)
    return {"case": name, "status": "PASS" if equal else "FAIL", "requested": qty,
            "lab_filled": left["filled"], "nautilus_filled": got,
            "lab_gross": str(left["gross"]), "nautilus_gross": str(gross),
            "lab_commission": str(left["commission"]), "matched_external_fee": str(Decimal(1) if got else Decimal(0))}


def gap_stop(name, gap_prices):
    stop, bid, ask = gap_prices
    tape = [quote("99.99", "100.00", STAMP), quote(bid, ask, STAMP + 10**9)]
    fills = simulate(FixedOrder(OrderSide.BUY, None, 10, stop=stop), tape, BookType.L1_MBP)
    sell = next((x for x in fills if x[0] == "SELL"), None)
    expected = Decimal(bid)
    equal = bool(sell and sell[1] == 10 and sell[2] == expected and sell[3] > STAMP)
    return {"case": name, "status": "PASS" if equal else "FAIL", "nautilus_sell_shares": sell[1] if sell else 0,
            "expected_gap_price_normalized": str(expected), "nautilus_price_normalized": str(sell[2]) if sell else None,
            "price_delta_per_share_vs_stop": str(sell[2] - Decimal(stop)) if sell else None,
            "comparison": "next available bid after trigger; lab independent daily engine has no exchange stop order"}


def normalized_archive_gap(lab):
    vault = lab / "data-vault"
    with closing(sqlite3.connect((vault / "manifest.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("select file,sha256 from files where id='daily_TO_active/RY.TO' and status='saved'").fetchone()
    body = (vault / row[0]).read_bytes()
    if sha256(body).hexdigest() != row[1]:
        raise ValueError("Vault checksum changed")
    items = {r["date"]: r for r in json.loads(gzip.decompress(body))["data"]}
    prior = items["2020-03-11"]
    session = items["2020-03-12"]
    scaled = (Decimal(str(session["open"])) / Decimal(str(prior["close"])) * 100).quantize(CENTS)
    if not Decimal("0") < scaled < Decimal("99.50"):
        raise ValueError("Expected archived downward gap missing")
    return ("99.50", str(scaled), str(scaled + CENTS))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    cases = [
        matched_limit("single_level_full", [("100.00", 30)], "100.00", 20),
        matched_limit("three_levels_within_limit", [("100.00", 10), ("100.05", 8), ("100.10", 10)], "100.10", 24),
        matched_limit("displayed_depth_partial", [("100.00", 3), ("100.05", 2)], "100.05", 20),
        matched_limit("higher_levels_outside_limit", [("100.00", 3), ("100.05", 8)], "100.00", 20),
        matched_limit("no_fill_ask_above_limit", [("100.00", 10)], "99.90", 20),
        gap_stop("synthetic_stop_gap", ("97.00", "94.00", "94.02")),
        gap_stop("archived_RY_gap_shape_proxy", normalized_archive_gap(args.lab)),
    ]
    result = {"engine": nautilus_trader.__version__, "orders": cases,
              "pass": sum(row["status"] == "PASS" for row in cases), "cases": len(cases),
              "scope": "five paired IOC depth fixtures and two stop-gap checks; no production integration",
              "limitations": "Archived gap uses rebased daily OHLC and a one-cent illustrative spread. It is not a recorded quote or historical fill. Other tapes are synthetic."}
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "EXECUTION_AUDIT.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
