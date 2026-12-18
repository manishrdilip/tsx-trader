"""The Shawcor/Mattr transition preserves one continuous portfolio holding."""
from types import SimpleNamespace

import numpy as np
import pandas as pd

from canada_successor_alias import EFFECTIVE, PRIOR, SUCCESSOR, apply_mattr_alias
from independent_engine import Actions, Dividend


def test_alias_preserves_holding_units_and_removes_duplicate_returns():
    days = pd.bdate_range("2023-05-08", "2023-07-03")
    values = np.linspace(10., 15., len(days))
    raw = pd.DataFrame({PRIOR: values, SUCCESSOR: values}, index=days)
    raw.loc["2023-06-12":, PRIOR] = np.nan
    adj = raw * pd.Series({PRIOR: 1., SUCCESSOR: .8})
    panel = SimpleNamespace(
        mkt="CA", raw_open=raw.copy(), raw_close=raw.copy(), adj=adj,
        dvol20=raw * 10_000, stock_symbols=(PRIOR, SUCCESSOR),
        actions=Actions(dividends=(Dividend("2023-06-15", SUCCESSOR, "div1", .2, "2023-06-22"),)),
        div_history={}, splits_by_symbol={},
        split_scale=lambda sym, day: 1.,
        fund=pd.DataFrame(columns=["sym", "period", "filing_date", "commonStockSharesOutstanding", "eps0"]),
    )
    evidence = apply_mattr_alias(panel)
    assert evidence["matched_raw_close_sessions"] >= 5
    assert panel.stock_symbols == (PRIOR,)
    assert panel.raw_close[PRIOR].notna().all()
    assert panel.adj[SUCCESSOR].isna().all()
    np.testing.assert_allclose(panel.adj[PRIOR], values)
    assert panel.actions.dividends[0].sym == PRIOR
