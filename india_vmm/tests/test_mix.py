"""Unit tests for india_vmm/rules_mix.py. Run: python -m pytest india_vmm/tests"""
import os
import sys
import unittest

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import rules_mix as M  # noqa: E402


def panel(n=320):
    idx = pd.bdate_range(end="2026-11-27", periods=n)
    c, v = {}, {}
    for i in range(8):  # uptrends, strongest = UP7
        c[f"UP{i}.NS"] = 100 * (1 + 0.001 + 0.0004 * i) ** np.arange(n)
        v[f"UP{i}.NS"] = np.full(n, 2_000_000.0)  # ~Rs 20 crore+ traded
    c["DOWN.NS"] = 300 * (0.998) ** np.arange(n); v["DOWN.NS"] = np.full(n, 2_000_000.0)
    c["CHEAP.NS"] = 40 * (1.0005) ** np.arange(n); v["CHEAP.NS"] = np.full(n, 9e9)   # stays under Rs 50
    c["THIN.NS"] = 100 * (1.006) ** np.arange(n); v["THIN.NS"] = np.full(n, 100.0)   # far below Rs 5 crore
    c[M.NIFTY] = 250 * (1.0004) ** np.arange(n); v[M.NIFTY] = np.full(n, 5e6)
    c[M.GOLD] = 80 * (1.0003) ** np.arange(n); v[M.GOLD] = np.full(n, 5e6)
    return pd.DataFrame(c, index=idx), pd.DataFrame(v, index=idx)


class TestSignals(unittest.TestCase):
    def test_top5_strongest_uptrends_only(self):
        c, v = panel()
        s = M.mix_signals(c, v)
        self.assertEqual(s["top"], ["UP7.NS", "UP6.NS", "UP5.NS", "UP4.NS", "UP3.NS"])
        self.assertNotIn("DOWN.NS", s["ranked"])
        self.assertNotIn("THIN.NS", s["ranked"])
        self.assertNotIn(M.NIFTY, s["ranked"])   # ETFs are never momentum picks
        self.assertNotIn(M.GOLD, s["ranked"])

    def test_price_floor(self):
        c, v = panel()
        c["CHEAP.NS"] = 20.0
        self.assertNotIn("CHEAP.NS", M.mix_signals(c, v)["ranked"])


class TestPlan(unittest.TestCase):
    def setUp(self):
        c, v = panel()
        self.sig = M.mix_signals(c, v)
        self.px = {s: float(x) for s, x in self.sig["close"].items()}

    def test_first_step_from_cash_buys_toward_40_40_20(self):
        orders, notes, upd = M.plan_mix(self.sig, {}, equity=1_000_000, cash=1_000_000, today="2026-11-30", state={})
        val = {o["ticker"]: o["value"] for o in orders if o["action"] == "BUY"}
        # step 1 of 4 moves 25% of the gap
        self.assertAlmostEqual(val[M.NIFTY], 0.25 * 400_000, delta=0.03 * 400_000)
        self.assertAlmostEqual(val[M.GOLD], 0.25 * 200_000, delta=0.03 * 200_000)
        self.assertEqual(upd["mix_transition"]["done_steps"], 1)
        self.assertEqual(len([o for o in orders if o["ticker"] not in M.ETFS]), 5)

    def test_no_second_step_within_a_week(self):
        _, _, upd = M.plan_mix(self.sig, {}, 1_000_000, 1_000_000, "2026-11-30", {})
        st = dict(upd)
        orders, notes, upd2 = M.plan_mix(self.sig, {}, 1_000_000, 0, "2026-12-02", st)
        self.assertNotIn("mix_transition", upd2)
        self.assertFalse(any(o["action"] == "SELL" for o in orders))

    def test_four_steps_reach_target_and_sell_old_holdings(self):
        ledger = {"OLD.NS": 1000}
        sig = dict(self.sig); close = sig["close"].copy(); close["OLD.NS"] = 500.0; sig["close"] = close
        st, left = {}, []
        for k, day in enumerate(["2026-11-30", "2026-12-07", "2026-12-14", "2026-12-21"]):
            orders, _, upd = M.plan_mix(sig, ledger, 500_000, 0, day, st)
            st.update(upd)
            for o in orders:
                if o["action"] == "SELL":
                    ledger[o["ticker"]] -= o["qty"]
            left.append(ledger["OLD.NS"])
        self.assertEqual(st["mix_transition"]["done_steps"], 4)
        self.assertEqual(left[-1], 0)                      # fully sold after step 4
        steps = [1000 - left[0]] + [left[i - 1] - left[i] for i in range(1, 4)]
        self.assertTrue(all(200 <= s <= 300 for s in steps), steps)  # about 25% each

    def test_after_switch_winners_are_not_trimmed_and_drops_sold_at_review(self):
        st = {"mix_transition": {"done_steps": 4, "last_step": "2026-10-01"}, "mix_review_month": "2026-11",
              "mix_picks": ["UP7.NS", "UP6.NS", "UP5.NS", "UP4.NS", "OLDPICK.NS"]}
        sig = dict(self.sig); close = sig["close"].copy(); close["OLDPICK.NS"] = 100.0; sig["close"] = close
        big = int(300_000 / self.px["UP7.NS"])  # UP7 has grown far above its 8% target
        ledger = {"UP7.NS": big, "OLDPICK.NS": 500}
        # same month: no review -> no sells at all
        orders, _, _ = M.plan_mix(sig, ledger, 1_000_000, 0, "2026-11-20", dict(st))
        self.assertFalse(any(o["action"] == "SELL" for o in orders))
        # new month: review -> OLDPICK (not in the new top 5) is sold, the UP7 winner is kept in full
        orders, _, upd = M.plan_mix(sig, ledger, 1_000_000, 0, "2026-12-01", dict(st))
        sells = {o["ticker"]: o["qty"] for o in orders if o["action"] == "SELL"}
        self.assertEqual(sells.get("OLDPICK.NS"), 500)
        self.assertNotIn("UP7.NS", sells)
        self.assertIn("UP3.NS", upd["mix_picks"])

    def test_blocked_sells_do_not_count_as_switch_step(self):
        ledger = {"OLD.NS": 1000}
        sig = dict(self.sig); close = sig["close"].copy(); close["OLD.NS"] = 500.0; sig["close"] = close
        st = {}
        for day in ["2026-11-30", "2026-12-07", "2026-12-14", "2026-12-21"]:
            orders, notes, upd = M.plan_mix(sig, ledger, 500_000, 0, day, st, open_syms={"OLD.NS"})
            st.update(upd)
            self.assertFalse(any(o["action"] == "SELL" for o in orders))
        self.assertEqual(st.get("mix_transition", {}).get("done_steps", 0), 0)

    def test_leftover_after_switch_sold_without_waiting_for_review(self):
        st = {"mix_transition": {"done_steps": 4, "last_step": "2026-10-01"}, "mix_review_month": "2026-11",
              "mix_picks": ["UP7.NS", "UP6.NS", "UP5.NS", "UP4.NS", "UP3.NS"]}
        sig = dict(self.sig); close = sig["close"].copy(); close["OLD.NS"] = 100.0; sig["close"] = close
        orders, _, _ = M.plan_mix(sig, {"OLD.NS": 50}, 1_000_000, 0, "2026-11-20", dict(st))
        self.assertIn(("SELL", "OLD.NS", 50), [(o["action"], o["ticker"], o["qty"]) for o in orders])

    def test_quarterly_rebalance_trims_overweight(self):
        st = {"mix_transition": {"done_steps": 4, "last_step": "2026-10-01"}, "mix_review_month": "2026-12",
              "mix_picks": ["UP7.NS", "UP6.NS", "UP5.NS", "UP4.NS", "UP3.NS"]}
        ledger = {M.NIFTY: int(700_000 / self.px[M.NIFTY])}  # 70% in NIFTYBEES
        orders, notes, upd = M.plan_mix(self.sig, ledger, 1_000_000, 300_000, "2027-01-04", dict(st))
        self.assertTrue(any(o["action"] == "SELL" and o["ticker"] == M.NIFTY for o in orders))
        self.assertEqual(upd["mix_rebal_month"], "2027-01")

    def test_protected_never_traded(self):
        orders, _, _ = M.plan_mix(self.sig, {"KEEP.NS": 100}, 1_000_000, 1_000_000, "2026-11-30", {}, protected={"KEEP.NS", M.GOLD})
        self.assertFalse(any(o["ticker"] in ("KEEP.NS", M.GOLD) for o in orders))

    def test_cash_and_caps_respected(self):
        orders, _, _ = M.plan_mix(self.sig, {}, 1_000_000, 50_000, "2026-11-30", {})
        spent = sum(o["value"] for o in orders if o["action"] == "BUY")
        self.assertLessEqual(spent, 50_000 + 1)
        for o in orders:
            cap = (M.MAX_ETF_ORDER_PCT if o["ticker"] in M.ETFS else M.MAX_STOCK_ORDER_PCT) * 1_000_000
            self.assertLessEqual(o["value"], cap + 1)

    def test_small_account_skips_unaffordable_pick_and_invests(self):
        sig = dict(self.sig); close = sig["close"].copy(); close["UP7.NS"] = 5000.0; sig["close"] = close  # 1 share > 8% slot
        orders, notes, upd = M.plan_mix(sig, {}, equity=22_000, cash=22_000, today="2026-11-30",
                                        state={"mix_transition": {"done_steps": 4, "last_step": "2026-11-01"}})
        self.assertNotIn("UP7.NS", upd["mix_picks"])
        self.assertIn("UP2.NS", upd["mix_picks"])   # next-ranked stock that fits
        self.assertTrue(any("too expensive" in n for n in notes))
        spent = sum(o["value"] for o in orders if o["action"] == "BUY")
        self.assertGreater(spent, 0.75 * 22_000)    # most of the money invested, not idle

    def test_tiny_positions_sold_in_steps_not_all_at_once(self):
        sig = dict(self.sig); close = sig["close"].copy(); close["ONE.NS"] = 900.0; sig["close"] = close
        ledger = {"ONE.NS": 3}
        orders, _, upd = M.plan_mix(sig, ledger, 50_000, 0, "2026-11-30", {})
        self.assertFalse(any(o["action"] == "SELL" and o["ticker"] == "ONE.NS" and o["qty"] == 3 for o in orders))


if __name__ == "__main__":
    unittest.main()
