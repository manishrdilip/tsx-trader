import math, os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
try:
    from india_vmm.run import held_px
except ImportError:
    from run import held_px


class HeldPx(unittest.TestCase):
    def test_today_price_wins(self):
        self.assertEqual(held_px({"A.NS": 10.0}, "A.NS", {"A.NS": 9.0}), 10.0)

    def test_nan_uses_last_good(self):
        self.assertEqual(held_px({"A.NS": math.nan}, "A.NS", {"A.NS": 1420.4}), 1420.4)

    def test_missing_uses_last_good(self):
        self.assertEqual(held_px({}, "A.NS", {"A.NS": 5.0}), 5.0)

    def test_nothing_known_is_zero(self):
        self.assertEqual(held_px({"A.NS": math.nan}, "A.NS", {}), 0.0)


if __name__ == "__main__":
    unittest.main()
