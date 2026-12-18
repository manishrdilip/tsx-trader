"""Offline regression for cash and share-count validation."""
from types import SimpleNamespace

import pandas as pd

from independent_actions import validate_corporate_actions
from independent_engine import Actions, Dividend, Split


def panel(opens, closes, split, dividends):
    days = pd.bdate_range("2024-01-02", periods=len(opens))
    o = pd.DataFrame({"A.TO": opens}, index=days, dtype=float)
    c = pd.DataFrame({"A.TO": closes}, index=days, dtype=float)
    actions = Actions(
        (Split(days[2], "A.TO", split),) if split else (),
        tuple(Dividend(days[i], "A.TO", f"d{i}", per, days[-1]) for i, per in dividends),
    )
    return SimpleNamespace(dates=days, raw_open=o, raw_close=c, adj=c.copy(),
                           dvol20=c.copy(), actions=actions,
                           div_history={"A.TO": [(days[i], per) for i, per in dividends]})


def test_vendor_sentinel_does_not_become_cash_or_dividend_yield():
    p = panel([10., 10., 10., 10.], [10., 10., 10., 10.], None,
              [(1, 99999.99999), (2, .25)])
    evidence = validate_corporate_actions(p)
    assert [d.per_share for d in p.actions.dividends] == [.25]
    assert evidence.counts["vendor_dividend_sentinel_rows"] == 1
    assert p.actions.reviews[0].reason == "dividend_amount_unverified"
    assert p.div_history["A.TO"] == [(p.dates[2], .25)]


def test_split_quarantines_first_unverified_session_and_subsequent_cash():
    p = panel([10., 10., 10., 10.], [10., 10., 10., 10.], .025, [(3, .2)])
    evidence = validate_corporate_actions(p)
    assert not p.actions.splits
    assert not p.actions.dividends
    assert p.raw_open.iloc[:2].notna().all().all()
    assert p.raw_open.iloc[2:].isna().all().all()
    assert evidence.counts["split_inconsistent_with_open"] == 1


def test_corroborated_split_preserves_actual_share_action():
    p = panel([10., 10., 5., 5.], [10., 10., 5., 5.], 2., [(2, .1)])
    evidence = validate_corporate_actions(p)
    assert len(p.actions.splits) == len(p.actions.dividends) == 1
    assert evidence.counts["split_open_crosscheck_pass"] == 1
