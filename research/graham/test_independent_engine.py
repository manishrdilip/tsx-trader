"""Exercise the integrated historical execution against hand-auditable fixtures."""

from types import SimpleNamespace
import unittest

import numpy as np
import pandas as pd

from independent_engine import Actions, Cfg, Dividend, Split, Terminal, run


def make_panel(opens, closes, symbols=("A",), usd=False):
    dates = pd.bdate_range("2020-01-01", periods=len(opens))
    opening = pd.DataFrame(np.asarray(opens).reshape(len(dates), len(symbols)),
                           index=dates, columns=symbols, dtype=float)
    closing = pd.DataFrame(np.asarray(closes).reshape(opening.shape),
                           index=dates, columns=symbols, dtype=float)
    dollar_volume = pd.DataFrame(20_000_000., index=dates, columns=symbols)
    return SimpleNamespace(raw_open=opening, raw_close=closing, adj=closing.copy(),
                           dvol20=dollar_volume, mkt="US" if usd else "CA")


class FixtureStrategy:
    def __init__(self, plans):
        self.plans = plans

    def decision_days(self, dates):
        return self.plans

    def decide(self, day, held):
        return self.plans[day]


def config(**alt):
    return Cfg(**{"max_pos": 1, "liquidity_slippage": False, "record_order_log": True, **alt})


class ReplayTests(unittest.TestCase):
    def test_opening_limits_skip_gap_and_expire_the_unfilled_order(self):
        p = make_panel([100, 104, 100, 101, 95, 100, 100], [100, 100, 100, 100, 100, 100, 100])
        d = p.raw_open.index
        _, trades, audit = run(p, FixtureStrategy({d[0]: ["A"], d[2]: ["A"], d[3]: []}),
                               config(opening_limits=(1.01, .97)))
        self.assertEqual(audit["counts"]["opening_buy_limit_not_filled"], 1)
        self.assertEqual(audit["counts"]["opening_sell_limit_not_filled"], 1)
        self.assertEqual(trades.iloc[0].entry, d[3])
        self.assertEqual(trades.iloc[0].why, "final_open")

    def test_missing_open_does_not_fill_at_close_and_final_open_pays_fee(self):
        p = make_panel([10, np.nan, 30, 40], [10, 200, 29, 1000])
        d = p.raw_open.index
        e, t, audit = run(p, FixtureStrategy({d[0]: ["A"]}), config())
        qty = 165
        self.assertEqual(t.iloc[0].entry, d[2])
        self.assertEqual(t.iloc[0].exit, d[3])
        self.assertEqual(t.iloc[0].entry_px, 30.)
        self.assertEqual(t.iloc[0].exit_px, 40.)
        self.assertEqual(t.iloc[0].shares, qty)
        self.assertAlmostEqual(audit["fees"], qty*(30.+40.)*.005)
        self.assertAlmostEqual(e.equity.iloc[-1], 5000 + t.pnl.sum())
        self.assertEqual(e.equity.iloc[1], 5000.)
        self.assertEqual(audit["counts"]["buy_no_valid_open"], 1)

    def test_split_dividend_and_fee_at_different_sessions(self):
        p = make_panel([100, 100, 50, 55, 52, 60], [100, 100, 48, 55, 52, 61])
        d = p.raw_open.index
        actions = Actions(splits=(Split(d[2], "A", 2.),), dividends=(Dividend(d[2], "A", "d1", 2., d[4]),))
        e, t, audit = run(p, FixtureStrategy({d[0]: ["A"],d[2]: []}), config(), actions=actions)
        self.assertEqual(t.iloc[0].shares, 98)
        self.assertEqual(t.iloc[0].entry_px, 100.)
        self.assertEqual(t.iloc[0].dividends, 196.)
        self.assertAlmostEqual(e.at[d[2], "equity"], e.at[d[1], "equity"])
        self.assertEqual(e.at[d[3], "receivables"], 196.)
        self.assertEqual(e.at[d[4], "receivables"], 0.)
        self.assertAlmostEqual(e.at[d[4], "cash"] - e.at[d[3], "cash"], 196.)
        self.assertAlmostEqual(e.equity.iloc[-1], 5000 + t.pnl.sum())
        self.assertEqual(audit["counts"]["splits_applied"], 1)

    def test_reverse_split_fraction_without_support_is_audited(self):
        p = make_panel([100] * 5, [100] * 5)
        d = p.raw_open.index
        actions = Actions(splits=(Split(d[2], "A", .5),))
        _, t, a = run(p, FixtureStrategy({d[0]: ["A"]}), config(), actions=actions)
        self.assertEqual(t.iloc[0].shares, 24)
        self.assertEqual(a["unresolved"][0]["fractional_shares"], .5)

    def test_unpriced_terminal_scenarios_do_not_fabricate_fill(self):
        p = make_panel([20., 20., np.nan, np.nan], [20., 20., np.nan, 300.])
        d = p.raw_open.index
        e, t, a = run(p, FixtureStrategy({d[0]: ["A"]}), config(), recovery=.25)
        self.assertTrue(t.empty)
        self.assertEqual(a["unresolved"][0]["reason"], "no_final_open")
        self.assertAlmostEqual(e.equity.iloc[-1], 15.2 + 248 * 20 * .25)
        actions = Actions(terminals=(Terminal(d[2], "A", None, "dated cessation, settlement unpriced"),))
        e, t, a = run(p, FixtureStrategy({d[0]: ["A"]}), config(), actions=actions)
        self.assertIsNone(t.iloc[0].exit_px)
        self.assertEqual(t.iloc[0].why, "unresolved_terminal_scenario")
        self.assertAlmostEqual(e.equity.iloc[-1], 15.2)

    def test_zero_stale_mark_keeps_slot_and_reopening_recovers_mark(self):
        p = make_panel([10., 10., np.nan, np.nan, 10., 10.], [10., 10., np.nan, np.nan, 10., 10.])
        d = p.raw_open.index
        e, t, a = run(p, FixtureStrategy({d[0]: ["A"]}), config(stale_mark_sessions=2))
        self.assertEqual(e.at[d[3], "invested"], 0.)
        self.assertEqual(e.at[d[4], "invested"], t.iloc[0].shares*10.)
        self.assertEqual(a["counts"]["stale_mark_scenario_events"], 1)
        self.assertEqual(a["mark_gaps"][0]["date"], d[3].date().isoformat())

    def test_delay_and_funding_use_two_different_timing_rules(self):
        p = make_panel([[10., 20.]] * 7, [[10., 20.]] * 7, symbols=("A", "B"))
        d = p.raw_open.index
        e, t, a = run(
            p, FixtureStrategy({d[0]: ["A"], d[2]: ["B"]}),
            config(execution_delay_sessions=1, settlement_sessions=1),
        )
        self.assertEqual(list(t.sym), ["A", "B"])
        self.assertEqual(t.iloc[0].entry, d[2])
        self.assertEqual(t.iloc[0].exit, d[4])
        self.assertEqual(t.iloc[1].entry, d[5])
        self.assertGreater(e.at[d[4], "unsettled_cash"], 0.)
        self.assertAlmostEqual(e.at[d[5], "unsettled_cash"], 0.)
        self.assertEqual(a["execution_delay_sessions"], 1)

    def test_cad_translation_of_usd_trade_and_dividend_after_sale(self):
        p = make_panel([50, 50, 55, 55, 55], [50, 52, 56, 53, 55], usd=True)
        d = p.raw_open.index
        p.fx_open = pd.Series([1.10, 1.20, 1.30, 1.40, 1.50], index=d)
        p.fx_close = pd.Series([1.20, 1.25, 1.40, 1.40, 1.50], index=d)
        actions = Actions(dividends=(Dividend(d[2], "A", "USD.claim", 2., d[4]),))
        e, t, a = run(p, FixtureStrategy({d[0]: ["A"], d[2]: []}), config(), actions=actions)
        qty = 82
        self.assertEqual(t.iloc[0].shares, qty)
        self.assertEqual(t.iloc[0].entry_px, 50.)
        self.assertAlmostEqual(t.iloc[0].entry_fee, qty*50*1.2*.005)
        self.assertAlmostEqual(t.iloc[0].exit_fee, qty*55*1.4*.005)
        self.assertAlmostEqual(t.iloc[0].dividends, qty*2*1.5)
        self.assertAlmostEqual(e.at[d[2], "receivables"], qty*2*1.4)
        self.assertAlmostEqual(e.equity.iloc[-1], 5000 + t.pnl.sum())
        self.assertEqual(a["listing_currency"], "USD")

    def test_future_values_cannot_change_earlier_fills(self):
        historical = make_panel([10., 10., 12., 14., 16.], [10., 10., 13., 15., 17.])
        perturbed = make_panel([10., 10., 12., 1000., 2000.], [10., 10., 13., 1000., 2000.])
        dates = historical.raw_open.index
        old, _, ao = run(historical, FixtureStrategy({dates[0]: ["A"]}), config())
        new, _, an = run(perturbed, FixtureStrategy({dates[0]: ["A"]}), config())
        pd.testing.assert_frame_equal(old.iloc[:3], new.iloc[:3])
        self.assertEqual(ao["orders"][0], an["orders"][0])


if __name__ == "__main__":
    unittest.main()
