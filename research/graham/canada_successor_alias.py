"""Merge the officially continuous Shawcor/Mattr listing in the replay only."""
from dataclasses import replace

import numpy as np
import pandas as pd

from independent_engine import Actions


PRIOR = "SCL.TO"
SUCCESSOR = "MATR.TO"
EFFECTIVE = pd.Timestamp("2023-06-07")
ISSUER_NOTICE = "https://www.mattr.com/wp-content/uploads/2024/04/1100-MDA-Mattr.pdf#page=11"
EXCHANGE_NOTICE = "https://www.m-x.ca/f_circulaires_en/079-23_en.pdf#page=1"


def _alias_actions(rows, field):
    for event in rows:
        day = pd.Timestamp(getattr(event, field))
        if event.sym == PRIOR and day >= EFFECTIVE:
            continue
        if event.sym == SUCCESSOR:
            if day < EFFECTIVE:
                continue
            yield replace(event, sym=PRIOR)
        else:
            yield event


def apply_mattr_alias(panel):
    """Confirm archived overlap before using MATR as the same underlying holding."""
    if panel.mkt != "CA" or not {PRIOR, SUCCESSOR}.issubset(panel.raw_close.columns):
        raise ValueError("The archived Canadian panel must contain SCL and MATR")
    cols = [PRIOR, SUCCESSOR]
    overlap = panel.raw_close.loc[EFFECTIVE - pd.Timedelta(days=45):EFFECTIVE, cols].dropna()
    if len(overlap) < 5 or not np.allclose(overlap[PRIOR], overlap[SUCCESSOR], atol=.001, rtol=.0001):
        raise ValueError("The archive does not corroborate the Shawcor/Mattr continuity")
    close_units = panel.adj.loc[:EFFECTIVE - pd.Timedelta(days=1), cols].dropna().tail(5)
    if len(close_units) < 5:
        raise ValueError("Cannot bridge the predecessor signal scale")
    ratios = close_units[PRIOR] / close_units[SUCCESSOR]
    factor = float(ratios.iloc[-1])
    if not np.isfinite(factor) or factor <= 0 or not np.allclose(ratios, factor, rtol=.01):
        raise ValueError("Adjusted signal price units cannot be bridged safely")
    for column in ("raw_open", "raw_close", "adj", "dvol20"):
        data = getattr(panel, column)
        data.loc[EFFECTIVE:, PRIOR] = data.loc[EFFECTIVE:, SUCCESSOR] * (factor if column == "adj" else 1.)
        data.loc[:, SUCCESSOR] = np.nan
    panel.close = panel.raw_close
    panel.stock_symbols = tuple(s for s in panel.stock_symbols if s != SUCCESSOR)
    a = panel.actions
    panel.actions = Actions(tuple(_alias_actions(a.splits, "date")),
                            tuple(_alias_actions(a.dividends, "ex_date")),
                            tuple(_alias_actions(a.terminals, "date")),
                            tuple(_alias_actions(a.reviews, "date")))
    for by_date in (panel.div_history, panel.splits_by_symbol):
        before = [entry for entry in by_date.get(PRIOR, ()) if entry[0] < EFFECTIVE]
        after = [entry for entry in by_date.pop(SUCCESSOR, ()) if entry[0] >= EFFECTIVE]
        by_date[PRIOR] = sorted(before + after)
    fundamentals = panel.fund
    before = fundamentals.sym.ne(SUCCESSOR)
    discard = fundamentals.sym.eq(PRIOR) & fundamentals.filing_date.ge(EFFECTIVE)
    after = fundamentals.sym.eq(SUCCESSOR) & fundamentals.filing_date.ge(EFFECTIVE)
    successor = fundamentals[after].assign(sym=PRIOR)
    panel.fund = pd.concat([fundamentals[before & ~discard], successor], ignore_index=True)
    panel.fund = panel.fund.sort_values(["sym", "period", "filing_date"], kind="stable")
    mapped = panel.fund.sym.eq(PRIOR)
    f = panel.fund.loc[mapped]
    scales = np.array([panel.split_scale(PRIOR, d) for d in f.period])
    panel.fund.loc[mapped, "period_scale"] = scales
    panel.fund.loc[mapped, "shares_unit"] = f.commonStockSharesOutstanding / scales
    panel.fund.loc[mapped, "eps_unit"] = f.eps0 * scales
    panel.__dict__.pop("_independent_execution_arrays", None)
    panel.__dict__.pop("_independent_action_schedule", None)
    return {"effective": str(EFFECTIVE.date()), "prior": PRIOR, "successor": SUCCESSOR,
            "matched_raw_close_sessions": len(overlap), "issuer_notice": ISSUER_NOTICE,
            "exchange_notice": EXCHANGE_NOTICE}
