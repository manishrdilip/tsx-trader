"""Check that fixed-cash sleeves reconcile to independent whole-share runs."""

from dataclasses import replace
import unittest

import pandas as pd

from independent_allocation import AllocationCase, run_allocation
from independent_combo import ComboCase, Sleeve, run_combo
from independent_engine import Cfg, run
from test_independent_engine import FixtureStrategy, make_panel


class ComboTests(unittest.TestCase):
    def test_combined_curve_and_fees_equal_independent_sleeves(self):
        p = make_panel([[9., 650.], [10., 650.], [11., 720.], [13., 700.], [14., 690.]],
                       [[9., 650.], [9., 660.], [12., 730.], [13., 680.], [14., 691.]],
                       symbols=("A", "XIU.TO"))
        dates = p.raw_open.index

        def first_strategy():
            return FixtureStrategy({dates[0]: ["A"]})

        def second_strategy():
            return AllocationCase("index", "XIU.TO")

        pair = ComboCase("sample", (Sleeve("stock", .80, first_strategy),
                                    Sleeve("index", .20, second_strategy)))
        cfg = Cfg(max_pos=1, liquidity_slippage=False, record_order_log=True)
        e, t, audit = run_combo(p, pair, cfg)
        left, tr_left, a_left = run(p, first_strategy(), replace(cfg, capital=4000.))
        right, tr_right, a_right = run_allocation(p, second_strategy(), replace(cfg, capital=1000.))
        pd.testing.assert_frame_equal(e, left+right)
        self.assertAlmostEqual(audit["fees"], a_left["fees"] + a_right["fees"])
        self.assertAlmostEqual(e.equity.iloc[-1], 5000. + t.pnl.sum())
        self.assertEqual(audit["initial_capital_by_sleeve"], {"stock": 4000., "index": 1000.})
        self.assertEqual(set(t.sleeve), {"stock", "index"})
        self.assertEqual(t.loc[t.sleeve.eq("index"), "shares"].tolist(), tr_right.shares.tolist())
        self.assertEqual(t.loc[t.sleeve.eq("stock"), "shares"].tolist(), tr_left.shares.tolist())
        self.assertEqual(t.loc[t.sleeve.eq("index"), "shares"].tolist(), [1])

    def test_low_budget_sleeve_cannot_borrow_other_cash(self):
        p = make_panel([[10., 1200.]] * 5, [[10., 1200.]] * 5, symbols=("A", "XIU.TO"))

        def idle():
            return FixtureStrategy({})

        def index():
            return AllocationCase("index", "XIU.TO")

        pair = ComboCase("cash_cap", (Sleeve("stock", .80, idle), Sleeve("index", .20, index)))
        eq, trades, audit = run_combo(p, pair, Cfg(max_pos=1, liquidity_slippage=False))
        self.assertTrue(trades.empty)
        self.assertEqual(eq.equity.iloc[-1], 5000.)
        self.assertEqual(audit["fees"], 0.)


if __name__ == "__main__":
    unittest.main()
