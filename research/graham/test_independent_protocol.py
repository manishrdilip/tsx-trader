"""Offline regressions for chronology, raw pricing and finalist rules."""
import numpy as np
import pandas as pd

from independent_panel import Panel, clean_bars
from independent_run import metrics, paired_bootstrap, shortlist


def test_cleaner_flag_does_not_depend_on_recovery():
    days = pd.bdate_range("2020-01-06", periods=7)
    vals = np.array([10., 9., 50., 8., 9., 10., 10.])
    bars = pd.DataFrame({k: vals for k in ("open", "high", "low", "close", "adjusted_close")}, index=days)
    bars["volume"] = 1000
    clean0, _, jumps0 = clean_bars(bars.iloc[:3])
    clean1, _, jumps1 = clean_bars(bars)
    pd.testing.assert_frame_equal(clean0, clean1.iloc[:3])
    assert jumps0 == jumps1 == 1
    assert clean1.iloc[1].open == 9
    assert clean1.iloc[2:].open.isna().all()


def test_fundamental_release_and_blank_debt_are_preserved():
    p = Panel.__new__(Panel)
    p.splits_by_symbol = {"T.TO": []}
    p.div_history = {"T.TO": []}
    p.sector = {}
    p.dates = pd.bdate_range("2019-01-02", periods=310)
    p.raw_close = pd.DataFrame({"T.TO": 20.}, index=p.dates)
    p.adj = p.raw_close
    p.dvol20 = p.raw_close * 10000
    p.fund = p._fund([{"sym": "T.TO", "period": "2018-12-31", "filing_date": "2019-04-30",
                       "cur": "CAD", "commonStockSharesOutstanding": 100,
                       "netIncome": 40, "totalStockholderEquity": 600, "longTermDebt": None},
                      {"sym": "T.TO", "period": "2019-12-31", "filing_date": None,
                       "cur": "CAD", "commonStockSharesOutstanding": 100, "netIncome": 400}], "CAD")
    assert p.xs(pd.Timestamp("2019-04-29")).empty
    before = p.xs(pd.Timestamp("2019-04-30"))
    assert before.at["T.TO", "eps"] == .4
    assert np.isnan(before.at["T.TO", "ltd"])
    assert p.xs(pd.Timestamp("2020-01-06")).at["T.TO", "eps"] == .4


def test_shortlist_requires_both_periods_and_prefers_20_percent_drawdown():
    def score(profit, dd, trades=10):
        return dict(net_profit_cad=profit, ending_cad=5000 + profit, max_drawdown=dd, closed_trades=trades)

    train = {"VMM": score(500, .10), "train loser": score(400, .15), "risky": score(650, .30),
             "favorable": score(600, .19), "too few": score(1000, .10, 9)}
    check = {"VMM": score(600, .10), "train loser": score(900, .10), "risky": score(800, .30),
             "favorable": score(700, .19), "too few": score(1000, .10, 9)}
    assert shortlist(train, check, "VMM", {"VMM"}) == ["favorable", "risky"]


def test_identical_curves_have_zero_excess_and_first_day_loss_counts():
    dates = pd.bdate_range("2020-01-01", periods=260)
    series = pd.Series(np.linspace(4500., 5500., len(dates)), index=dates)
    empty = pd.DataFrame()
    audit = dict(turnover_gross=0., fees=0., slippage=0., unresolved=[],
                 qualifying_terminal_values=True, unpaid_dividend_receivables={}, counts={})
    score = metrics(series.to_frame("equity"), empty, audit)
    assert np.isclose(score["max_drawdown"], .10)
    paired = paired_bootstrap(series, series, 5)
    assert paired["relative_annualized_ci95"] == [0., 0.]
    assert paired["relative_annualized_bonferroni_lower"] == 0.
