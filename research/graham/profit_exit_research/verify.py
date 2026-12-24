"""Verify the full run and apply descriptive paired-return checks to the later slice."""
from argparse import ArgumentParser
from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from independent_run import get_json, write_json


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    options = parser.parse_args()
    directory = options.root
    study = get_json(directory / "AGGREGATE.json")
    comparisons = {}
    sales = 0
    runs = 0
    for account, windows in study["panels"].items():
        for window, costs in windows.items():
            first = study["protocol"]["windows"][window][0]
            for cost, variants in costs.items():
                base = None
                for rule, stats in sorted(variants.items()):
                    tag = f"LOCAL_{account}_{first}_{cost}_{rule}"
                    equity = pd.read_parquet(directory / f"{tag}_equity.parquet").equity
                    trades = pd.read_parquet(directory / f"{tag}_exit_legs.parquet")
                    for signal, fill in (("buy_signal", "entry"), ("sell_signal", "exit")):
                        known = trades[signal].notna()
                        if not (trades.loc[known, signal] < trades.loc[known, fill]).all():
                            raise ValueError(f"Noncausal fill for {tag}: {signal}")
                    if trades[trades.why == "profit_half"].duplicated(["sym", "entry"]).any():
                        raise ValueError(f"Repeated partial exit for {tag}")
                    if not np.isclose(equity.iloc[-1], stats["ending_CAD"]):
                        raise ValueError(f"Report disagrees with equity for {tag}")
                    runs += 1
                    sales += len(trades)
                    if rule == "A":
                        base = equity
                        continue
                    if window != "later":
                        continue
                    if not equity.index.equals(base.index):
                        raise ValueError(f"Unmatched follow-up calendar for {tag}")
                    delta = np.diff(np.log(equity.to_numpy())) - np.diff(np.log(base.to_numpy()))
                    n = len(delta)
                    k = 21
                    lengths = np.minimum(k, n - np.arange((n + k - 1) // k) * k)
                    starts = np.random.default_rng(20261224).integers(n, size=(12000, len(lengths)))
                    prefix = np.r_[0., np.cumsum(np.tile(delta, 2))]
                    average = (prefix[starts + lengths] - prefix[starts]).sum(axis=1) / n
                    comparisons[f"{account}/{cost}/{rule}"] = {
                        "paired_annualized_return": float(np.expm1(delta.mean() * 252)),
                        "lower_95_annualized_return": float(np.expm1(np.quantile(average, .05) * 252)),
                        "lower_family_adjusted_annualized_return": float(np.expm1(np.quantile(average, .05 / 20) * 252)),
                    }
    if runs != 48 or len(comparisons) != 20:
        raise ValueError("Missing preregistered comparisons")
    evidence = {"runs": runs, "closed_fill_legs_checked": sales, "comparisons": comparisons,
                "notes": "Paired circular blocks of 21 trading sessions. Incremental return uncertainty is descriptive for these previously inspected periods."}
    write_json(directory / "VERIFICATION.json", evidence)
    print(f"Verified {runs} runs and {sales} closed fill legs")


if __name__ == "__main__":
    main()
