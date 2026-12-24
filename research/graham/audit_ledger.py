"""Independent audit ledger: actual share quantities, explicit corporate actions.
No network, no brokerage, no implied delisting recovery. All amounts in listing currency.
Input opens/closes must be as-traded, NOT split- or dividend-adjusted.
"""
from dataclasses import dataclass, field
from math import isfinite, floor

@dataclass
class Ledger:
    cash: float = 5000.0
    fee: float = .005
    shares: dict = field(default_factory=dict)
    receivables: dict = field(default_factory=dict)
    fees: float = 0.0
    events: list = field(default_factory=list)

    @staticmethod
    def valid(px):
        return px is not None and isfinite(px) and px > 0

    def buy(self, sym, px, budget, slip=0.0):
        if not self.valid(px) or not 0 <= slip < 1:
            return 0
        unit = px * (1 + slip) * (1 + self.fee)
        n = floor(min(budget, self.cash) / unit)
        if n <= 0:
            return 0
        gross = n * px * (1 + slip)
        fee = gross * self.fee
        self.cash -= gross + fee
        self.fees += fee
        self.shares[sym] = self.shares.get(sym, 0) + n
        self.events.append(("buy", sym, n, px, fee))
        return n

    def sell(self, sym, px, slip=0.0, *, units=None):
        if not self.valid(px) or not 0 <= slip < 1:
            return False
        held = self.shares.get(sym, 0)
        n = held if units is None else units
        if not n:
            return False
        if (units is not None and type(n) is not int) or n < 0 or n > held:
            raise ValueError("invalid sale quantity")
        if n == held:
            self.shares.pop(sym)
        else:
            self.shares[sym] = held - n
        gross = n * px * (1 - slip)
        fee = gross * self.fee
        self.cash += gross - fee
        self.fees += fee
        self.events.append(("sell", sym, n, px, fee))
        return True

    def split(self, sym, ratio, cash_in_lieu=None):
        if not self.valid(ratio):
            raise ValueError("invalid split ratio")
        if sym not in self.shares:
            return
        exact = self.shares[sym] * ratio
        n = floor(exact + 1e-9)
        frac = max(0., exact - n)
        if frac > 1e-8 and not self.valid(cash_in_lieu):
            raise ValueError("fractional split requires documented cash-in-lieu price")
        if frac > 1e-8:
            self.cash += frac * cash_in_lieu
        if n:
            self.shares[sym] = n
        else:
            self.shares.pop(sym)
        self.events.append(("split", sym, ratio))

    def dividend_ex(self, sym, event_id, per_share):
        if event_id in self.receivables or not self.valid(per_share):
            raise ValueError("duplicate or invalid dividend")
        self.receivables[event_id] = self.shares.get(sym, 0) * per_share

    def dividend_pay(self, event_id):
        self.cash += self.receivables.pop(event_id)

    def terminal_event(self, sym, cash_per_share, reason):
        if not isfinite(cash_per_share) or cash_per_share < 0 or not reason:
            raise ValueError("documented terminal outcome required")
        n = self.shares.pop(sym, 0)
        self.cash += n * cash_per_share
        self.events.append(("terminal", sym, n, cash_per_share, reason))

    def equity(self, marks):
        if any(not self.valid(marks.get(s)) for s in self.shares):
            raise ValueError("unresolved position valuation")
        return self.cash + sum(self.receivables.values()) + sum(n * marks[s] for s,n in self.shares.items())

    def liquidation_value(self, marks, slip=0.0):
        if not 0 <= slip < 1:
            raise ValueError("invalid slippage")
        self.equity(marks)
        return self.cash + sum(self.receivables.values()) + sum(n * marks[s] * (1-slip) * (1-self.fee) for s,n in self.shares.items())
