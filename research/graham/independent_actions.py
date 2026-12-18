"""Check vendor corporate actions against contemporaneous executable price units."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isclose, isfinite

import numpy as np
import pandas as pd

from independent_engine import Actions, Review


@dataclass
class ActionValidation:
    counts: dict
    exceptions: list


def validate_corporate_actions(panel):
    """Freeze action quality at the observed prior close and action session open.

    A quoted payout beyond 80% of the prior share price is a review item.
    Liquidating or unusually large distributions are possible and need issuer
    evidence before their amount enters the ledger. Unknown dividends create no
    spendable cash. A split inconsistent with the opening print quarantines
    prices from its effective session. Neither rule consults future sessions.
    """
    dates = panel.dates
    cols = {s: i for i, s in enumerate(panel.raw_close.columns)}
    close = panel.raw_close.to_numpy(copy=False)
    opening = panel.raw_open.to_numpy(copy=False)
    counts = Counter()
    records, reviews = [], []
    split_on = defaultdict(float)
    dividends_on = defaultdict(list)
    splits = []
    quarantines = {}
    first_quote = np.argmax(np.isfinite(close), axis=0)

    def prior(j, i):
        rows = close[max(0, i - 20):i, j]
        valid = np.flatnonzero(np.isfinite(rows) & (rows > 0))
        return float(rows[valid[-1]]) if valid.size else None

    def exception(sym, day, kind, **private):
        counts[kind] += 1
        records.append({"symbol": sym, "effective": str(day.date()), "reason": kind, **private})
        reviews.append(Review(day, sym, kind))

    for event in panel.actions.splits:
        day = pd.Timestamp(event.date)
        i = dates.searchsorted(day)
        if i >= len(dates) or event.sym not in cols:
            continue
        j = cols[event.sym]
        p = prior(j, i)
        q = opening[i, j]
        key = (i, event.sym)
        ratio = event.ratio
        if key in split_on:
            exception(event.sym, dates[i], "duplicate_split_session", split_factor=ratio)
            quarantines[event.sym] = min(i, quarantines.get(event.sym, i))
            continue
        split_on[key] = ratio
        if p is None or not np.isfinite(q) or q <= 0:
            exception(event.sym, dates[i], "split_unconfirmed_by_open", split_factor=ratio)
            if first_quote[j] < i:
                quarantines[event.sym] = min(i, quarantines.get(event.sym, i))
            continue
        elif not .40 <= q * ratio / p <= 2.5:
            exception(event.sym, dates[i], "split_inconsistent_with_open", split_factor=ratio,
                      previous_raw_close=p, opening=float(q))
            quarantines[event.sym] = min(i, quarantines.get(event.sym, i))
            continue
        else:
            counts["split_open_crosscheck_pass"] += 1
        splits.append(event)

    for event in panel.actions.dividends:
        day = pd.Timestamp(event.ex_date)
        i = dates.searchsorted(day)
        if i < len(dates) and event.sym in cols:
            dividends_on[(i, event.sym)].append(event)
    dividends = []
    excluded_cash = set()
    for (i, sym), events in sorted(dividends_on.items()):
        if i >= quarantines.get(sym, len(dates)):
            counts["dividends_with_quarantined_share_units"] += len(events)
            excluded_cash.update((sym, pd.Timestamp(e.ex_date), e.per_share) for e in events)
            continue
        last_close = prior(cols[sym], i)
        last_equiv = last_close / split_on.get((i, sym), 1.) if last_close else None
        seen, distinct = set(), []
        for event in events:
            key = event.per_share, event.pay_date
            if key in seen:
                counts["duplicate_dividend_record_ignored"] += 1
            else:
                seen.add(key)
                distinct.append(event)
        total = sum(e.per_share for e in distinct)
        sentinel = any(isclose(e.per_share, 99999.99999, rel_tol=0, abs_tol=.00002) for e in distinct)
        if sentinel:
            counts["vendor_dividend_sentinel_rows"] += sum(
                isclose(e.per_share, 99999.99999, rel_tol=0, abs_tol=.00002) for e in distinct
            )
        if sentinel or last_equiv is None or not isfinite(total) or total > .80 * last_equiv:
            exception(sym, dates[i], "dividend_amount_unverified",
                      amount_per_share=total, prior_share_price=last_equiv)
            excluded_cash.update((sym, pd.Timestamp(e.ex_date), e.per_share) for e in distinct)
            continue
        counts["dividend_price_crosscheck_pass"] += len(distinct)
        dividends.extend(distinct)
    for sym, i in quarantines.items():
        j = cols[sym]
        for frame in (panel.raw_close, panel.raw_open, panel.adj, panel.dvol20):
            frame.iloc[i:, j] = np.nan
    panel.div_history = {
        sym: sorted({(d, v) for d, v in rows if (sym, d, v) not in excluded_cash})
        for sym, rows in panel.div_history.items()
    }
    panel.actions = Actions(tuple(splits), tuple(dividends), panel.actions.terminals, tuple(reviews))
    counts["split_price_quarantined_symbols"] = len(quarantines)
    counts["validated_panel_event_count"] = len(dividends) + len(splits)
    return ActionValidation(dict(counts), records)
