import unittest
from audit_ledger import Ledger

class LedgerTests(unittest.TestCase):
    def test_actual_shares_and_costs(self):
        l=Ledger()
        self.assertEqual(l.buy("A",26.25,5000),189)
        self.assertGreaterEqual(l.cash,0)
        self.assertAlmostEqual(l.cash,5000-189*26.25*1.005)
        self.assertAlmostEqual(l.liquidation_value({"A":26.25}),5000-2*189*26.25*.005)
    def test_missing_open(self):
        l=Ledger()
        self.assertEqual(l.buy("A",None,5000),0)
        self.assertEqual(l.cash,5000)
    def test_split(self):
        l=Ledger()
        l.buy("A",100,1000)
        before=l.equity({"A":100})
        l.split("A",2)
        self.assertAlmostEqual(l.equity({"A":50}),before)
    def test_reverse_split_fraction(self):
        l=Ledger()
        l.buy("A",100,1000)
        with self.assertRaises(ValueError): l.split("A",.5)
        l.split("A",.5,200)
        self.assertEqual(l.shares["A"],4)
    def test_dividend(self):
        l=Ledger()
        n=l.buy("A",100,1000)
        old=l.cash
        l.dividend_ex("A","div1",1)
        l.sell("A",99)
        self.assertEqual(l.receivables["div1"],n)
        cash=l.cash
        l.dividend_pay("div1")
        self.assertAlmostEqual(l.cash,cash+n)
    def test_terminal_zero(self):
        l=Ledger()
        l.buy("A",100,1000)
        cash=l.cash
        l.terminal_event("A",0,"bankruptcy confirmed")
        self.assertEqual(l.equity({}),cash)
    def test_unresolved_mark(self):
        l=Ledger()
        l.buy("A",100,1000)
        with self.assertRaises(ValueError): l.equity({})
    def test_exit_cost(self):
        l=Ledger()
        l.buy("A",100,1000)
        expected=l.liquidation_value({"A":110},.002)
        l.sell("A",110,.002)
        self.assertAlmostEqual(l.cash,expected)

if __name__=="__main__": unittest.main()
