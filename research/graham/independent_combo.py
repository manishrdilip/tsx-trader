"""Fixed, fully funded sleeves sharing the independent execution assumptions."""

from collections import Counter
from dataclasses import dataclass, replace
from math import fsum, isfinite
from typing import Callable

import numpy as np
import pandas as pd

from independent_allocation import ASSETS, AllocationCase, run_allocation
from independent_engine import Cfg, TRADE_COLUMNS, run
from independent_vmm import benchmark
from strategies.hybrids import h05_multifactor


@dataclass(frozen=True)
class Sleeve:
    name: str
    weight: float
    make_strategy: Callable


@dataclass(frozen=True)
class ComboCase:
    name: str
    sleeves: tuple[Sleeve, Sleeve]


def combo_cases(panel, xs):
    """Construct the preregistered portfolios using fresh component strategies."""
    def make_vmm():
        return benchmark(panel)

    def make_h05():
        return h05_multifactor(xs)

    def make_index():
        market = "US" if panel.mkt in ("US", "USD") else "CA"
        return AllocationCase("INDEX_buy_and_hold", ASSETS[market][0])

    yield ComboCase("COMBO_60VMM_40H05", (
        Sleeve("VMM", .60, make_vmm), Sleeve("H05", .40, make_h05),
    ))
    yield ComboCase("COMBO_80VMM_20INDEX", (
        Sleeve("VMM", .80, make_vmm), Sleeve("INDEX", .20, make_index),
    ))


def _check_equity(curve):
    parts = curve[["cash", "receivables", "unsettled_cash", "invested"]]
    if (
        not np.isfinite(parts).all(axis=None)
        or (parts.cash < -1e-7).any()
        or not np.allclose(curve.equity, parts.sum(axis=1), rtol=0., atol=1e-7)
    ):
        raise RuntimeError("Sleeve cash and marked equity failed reconciliation")


def _portfolio_audit(audits, initial_capital):
    output = {}
    for field in ("fees", "slippage", "fx_cost", "turnover_gross", "unsettled_sale_cash"):
        output[field] = fsum(audit.get(field, 0.) for audit in audits.values())
    counts = Counter()
    for audit in audits.values():
        counts.update(audit["counts"])
    output["counts"] = dict(counts)
    for field in ("orders", "unresolved", "mark_gaps"):
        output[field] = [
            {**item, "sleeve": sleeve}
            for sleeve, audit in audits.items()
            for item in audit.get(field, ())
        ]
    output["unpaid_dividend_receivables"] = {
        f"{sleeve}:{event}": value
        for sleeve, audit in audits.items()
        for event, value in audit["unpaid_dividend_receivables"].items()
    }
    output["qualifying_terminal_values"] = all(
        audit["qualifying_terminal_values"] for audit in audits.values()
    )
    first = next(iter(audits.values()))
    for field in ("currency", "listing_currency", "final_session", "settlement_sessions",
                  "execution_delay_sessions", "unresolved_recovery_scenario", "stale_mark_sessions"):
        output[field] = first[field]
        if any(audit[field] != output[field] for audit in audits.values()):
            raise RuntimeError(f"Execution assumptions differ across sleeves for {field}")
    output["initial_capital_by_sleeve"] = initial_capital
    output["per_sleeve_fees"] = {sleeve: audit["fees"] for sleeve, audit in audits.items()}
    return output


def run_combo(panel, case, cfg=None, start=None, end=None, *, actions=None, recovery=0.):
    """Run self-funding sleeves with an initial split and no later transfers."""
    cfg = cfg or Cfg()
    if cfg.contributions:
        raise ValueError("The frozen sleeve plans allocate fixed initial capital")
    if not isfinite(cfg.capital) or cfg.capital <= 0 or len(case.sleeves) != 2:
        raise ValueError("A combination requires positive starting cash and two sleeves")
    left, right = case.sleeves
    if (left.name == right.name or not 0 < left.weight < 1 or not 0 < right.weight < 1
            or abs(fsum((left.weight, right.weight)) - 1) > 1e-12):
        raise ValueError("Distinct positive sleeve weights must add to one")
    left_capital = cfg.capital * left.weight
    initial = {left.name: left_capital, right.name: cfg.capital - left_capital}
    curves, trades, audits = [], [], {}
    for sleeve in case.sleeves:
        strategy = sleeve.make_strategy()
        engine = run_allocation if isinstance(strategy, AllocationCase) else run
        sleeve_cfg = replace(cfg, capital=initial[sleeve.name],
                             max_pos=getattr(strategy, "n", cfg.max_pos))
        curve, fills, detail = engine(panel, strategy, sleeve_cfg, start, end,
                                      actions=actions, recovery=recovery)
        _check_equity(curve)
        if not np.allclose(curve.contributed, initial[sleeve.name], rtol=0., atol=1e-7):
            raise RuntimeError("A fixed sleeve's funded capital changed")
        curves.append(curve)
        if not fills.empty:
            trades.append(fills.assign(sleeve=sleeve.name))
        audits[sleeve.name] = detail

    if not curves[0].index.equals(curves[1].index) or not curves[0].columns.equals(curves[1].columns):
        raise RuntimeError("Sleeve curves use mismatched sessions or field definitions")
    total_curve = curves[0] + curves[1]
    _check_equity(total_curve)
    if not np.allclose(total_curve.contributed, cfg.capital, rtol=0., atol=1e-7):
        raise RuntimeError("Total contributed capital differs from the fixed starting balance")
    total_trades = (
        pd.concat(trades, ignore_index=True).sort_values(["exit", "sleeve"], kind="stable").reset_index(drop=True)
        if trades else pd.DataFrame(columns=(*TRADE_COLUMNS, "sleeve"))
    )
    return total_curve, total_trades, _portfolio_audit(audits, initial)
