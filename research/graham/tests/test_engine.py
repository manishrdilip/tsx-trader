import os, sys
import numpy as np, pandas as pd
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from backtest import Cfg, run, metrics, Strategy


class FakePanel:
    def __init__(self, prices, opens=None):
        self.adj = prices; self.close = prices
        self.adj_open = opens if opens is not None else prices
        self.dvol20 = prices * 0 + 1e9


class BuyFirst(Strategy):
    def decision_days(self, dates): return {dates[0]}
    def decide(self, d, held): return ["A"]


def mk(vals, opens=None):
    idx = pd.bdate_range("2020-01-01", periods=len(vals))
    p = pd.DataFrame({"A": vals}, index=idx)
    o = pd.DataFrame({"A": opens}, index=idx) if opens is not None else None
    return FakePanel(p, o)


def test_next_open_whole_shares_and_fees():
    pnl = mk([10, 10, 10, 10], opens=[10, 20, 20, 20])
    E, T, fees = run(pnl, BuyFirst(), Cfg(max_pos=1))
    # decided on day0 close, filled at day1 OPEN=20 (not day0 price 10)
    unit = 20 * 1.0005 * 1.005
    sh = int(5000 // unit)
    assert sh == 248
    assert abs(E.equity.iloc[1] - (5000 - sh * unit + sh * 10)) < 1e-6
    assert (E.equity > 0).all()


def test_no_negative_cash_and_costs_counted():
    pnl = mk(list(np.linspace(10, 12, 30)))
    E, T, fees = run(pnl, BuyFirst(), Cfg(max_pos=1))
    assert fees > 0 and len(T) == 1          # closed at end for stats
    m, r = metrics(E, T, fees)
    assert m["start_capital"] == 5000 and m["trades"] == 1


def test_delisting_haircut():
    vals = [10.0] * 5 + [np.nan] * 15
    pnl = mk(vals)
    E, T, fees = run(pnl, BuyFirst(), Cfg(max_pos=1, delist_haircut=0.3))
    assert (T.why == "delisted").any()
    assert E.equity.iloc[-1] < 5000 * 0.75


def test_graham_formulas():
    eps, bv = 2.0, 20.0
    assert abs(np.sqrt(22.5 * eps * bv) - 30.0) < 1e-9          # Graham number
    assert abs(eps * (8.5 + 2 * 5) - 37.0) < 1e-9                 # ch.11 growth formula, g=5
    ca, tl, pref, sh = 100.0, 40.0, 0.0, 10.0
    assert (ca - tl - pref) / sh == 6.0                           # NCAV per share
