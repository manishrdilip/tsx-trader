from pathlib import Path
import sys

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import ProfitExit
from independent_engine import Cfg, Order, _Book

SESSION = pd.Timestamp("2020-01-03")


def test_partial_sale_accounts_for_lot_and_settlement():
    book = _Book(Cfg(fee=.005, settlement_sessions=1), 0., False)
    assert book.buy(Order(SESSION, 0, 1, "TEST.TO", 0., "entry", 550), SESSION, 100., 100., 1.)
    assert book.ledger.shares["TEST.TO"] == 5
    assert book.sell(Order(SESSION, 1, 2, "TEST.TO", 0., "profit_half", fraction=.5),
                     SESSION, 2, 125., 1.)
    assert book.ledger.shares["TEST.TO"] == 3
    assert book.pending_cash == pytest.approx(248.75)
    assert book.position["TEST.TO"]["partial_completed"]
    assert book.trades[0]["pnl"] == pytest.approx(47.75)
    assert book.position["TEST.TO"]["cost"] == pytest.approx(301.50)
    book.fund(3, 0.)
    assert book.pending_cash == 0


def test_profit_threshold_uses_prior_peak_and_existing_sell_wins():
    model = ProfitExit.__new__(ProfitExit)
    model.variant = "E"
    model._snapshot = lambda day: None
    model.exit_now = lambda *args: False
    model.col = {"TEST.TO": 0}
    model._i = 0
    model.raw = pd.DataFrame([[120.]]).to_numpy()
    model.peaks_by_position = {}
    model.awaiting_profit_exit = {}
    model_lot = {"broker_average": 100., "entry_date": SESSION, "sh": 8}
    assert model.exit_order(SESSION, "TEST.TO", model_lot) is None
    model.raw[0, 0] = 100.
    assert model.exit_order(SESSION, "TEST.TO", model_lot) == ("profit_full", 1.)
    model.exit_now = lambda *args: True
    assert model.exit_order(SESSION, "TEST.TO", model_lot) == ("exit_signal", 1.)
