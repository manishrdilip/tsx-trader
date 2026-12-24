"""Recompute fixed VMM comparisons from archived daily account records."""
from argparse import ArgumentParser
from hashlib import file_digest
from pathlib import Path
import json
import math

import numpy as np
import pandas as pd

PROTOCOL = json.loads(Path(__file__).with_name("PROTOCOL.json").read_text())
CAPITAL = 5000.0


def load(directory, window, cost, name):
    stem = f"{window}__{cost}__{name}"
    path = directory / (stem + ".parquet")
    metadata = json.loads((directory / (stem + ".json")).read_text(encoding="utf-8-sig"))
    ledger = pd.read_parquet(path)
    if not ledger.index.is_unique or not ledger.index.is_monotonic_increasing:
        raise ValueError(f"Invalid calendar for {stem}")
    equity = ledger.equity.to_numpy(dtype=float)
    if (not np.isfinite(equity).all() or np.any(equity <= 0)
            or not np.allclose(ledger.contributed, CAPITAL) or not math.isclose(equity[0], CAPITAL)):
        raise ValueError(f"Unmatched capital path for {stem}")
    components = ledger[["cash", "invested", "receivables", "unsettled_cash"]].to_numpy(dtype=float)
    difference = np.max(np.abs(equity - components.sum(axis=1)))
    if (not np.isfinite(components).all() or difference > 1e-7
            or metadata["window"] != window or not math.isclose(metadata["fee"], float(cost))
            or not math.isclose(metadata["ending_cad"], equity[-1], abs_tol=1e-7)):
        raise ValueError(f"Ledger does not reconcile for {stem}")
    with path.open("rb") as file:
        digest = file_digest(file, "sha256").hexdigest()
    return ledger.index, equity, metadata["unresolved"], float(difference), digest


def resample(difference, block, settings):
    size = len(difference)
    blocks = math.ceil(size / block)
    rng = np.random.default_rng(settings["seed"])
    starts = rng.integers(size, size=(settings["replicates"], blocks))
    cumulative = np.concatenate(([0.0], np.cumsum(np.tile(difference, 2))))
    lengths = np.minimum(block, size - np.arange(blocks) * block)
    return (cumulative[starts + lengths] - cumulative[starts]).sum(axis=1) / size


def metrics(equity):
    return {"end_cad": float(equity[-1]),
            "geometric_net_per_session": float(np.expm1(np.diff(np.log(equity)).mean())),
            "max_drawdown": float(np.max(1 - equity / np.maximum.accumulate(equity)))}


def main():
    args = ArgumentParser(description=__doc__)
    args.add_argument("--lab", type=Path, required=True)
    args.add_argument("--out", type=Path, required=True)
    opt = args.parse_args()
    source = opt.lab / "results/vmm-volatility-validation-v1/confirm"
    settings = PROTOCOL["bootstrap"]
    objective = PROTOCOL["objective"]
    rows = []
    references = []
    hashes = {}
    for window in PROTOCOL["windows"]:
        for cost in PROTOCOL["cost_per_side"]:
            dates, base, missing, error, digest = load(source, window, cost, PROTOCOL["reference"])
            reference = metrics(base)
            references.append({"window": window, "cost_per_side": cost, "unresolved": missing, **reference})
            hashes[f"{window}/{cost}/reference"] = digest
            for name in PROTOCOL["cases"]:
                other_dates, equity, open_items, other_error, digest = load(source, window, cost, name)
                if not other_dates.equals(dates):
                    raise ValueError(f"Mismatched session dates for {window} {cost} {name}")
                hashes[f"{window}/{cost}/{name}"] = digest
                stats = metrics(equity)
                delta = np.diff(np.log(equity)) - np.diff(np.log(base))
                boot = resample(delta, settings["primary_block"], settings)
                longer = resample(delta, settings["sensitivity_block"], settings)
                lower = float(np.expm1(np.quantile(boot, settings["alpha"] / settings["comparisons"])))
                extra = float(np.expm1(np.quantile(longer, settings["alpha"] / settings["comparisons"])))
                top = np.sort(delta[delta > 0])[-5:].sum()
                stress = float(np.expm1((delta.sum() - top) / len(delta)))
                rows.append({"window": window, "cost_per_side": cost, "case": name,
                             "paired_daily_observations": len(delta), "candidate": stats,
                             "cad_difference": stats["end_cad"] - reference["end_cad"],
                             "drawdown_reduction": reference["max_drawdown"] - stats["max_drawdown"],
                             "incremental_geometric_daily": float(np.expm1(delta.mean())),
                             "adjusted_lower_daily_21s": lower, "adjusted_lower_daily_63s": extra,
                             "relative_daily_without_top_five": stress,
                             "candidate_unresolved": open_items, "reference_unresolved": missing,
                             "max_balance_error_cad": max(error, other_error),
                             "meets_return_and_drawdown": stats["geometric_net_per_session"] >= objective["minimum_geometric_net_per_session"]
                             and stats["max_drawdown"] <= objective["preferred_maximum_drawdown"]})
    if len(rows) != settings["comparisons"]:
        raise ValueError("The number of comparisons differs from the registered protocol")
    s = {"ledger_files": len(hashes), "paired_comparisons": len(rows),
         "higher_return": sum(r["cad_difference"] > 0 for r in rows),
         "less_drawdown": sum(r["drawdown_reduction"] > 0 for r in rows),
         "higher_return_and_less_drawdown": sum(r["cad_difference"] > 0 and r["drawdown_reduction"] > 0 for r in rows),
         "positive_lower_21s": sum(r["adjusted_lower_daily_21s"] > 0 for r in rows),
         "positive_lower_21_and_63s": sum(r["adjusted_lower_daily_21s"] > 0 and r["adjusted_lower_daily_63s"] > 0 for r in rows),
         "positive_after_top_five_removed": sum(r["relative_daily_without_top_five"] > 0 for r in rows),
         "target_and_preferred_drawdown": sum(r["meets_return_and_drawdown"] for r in rows),
         "comparisons_with_unresolved_accounting": sum(bool(r["candidate_unresolved"] or r["reference_unresolved"]) for r in rows)}
    opt.out.mkdir(parents=True, exist_ok=True)
    output = {"summary": s, "scope": "Development comparison of simulated archives, not live VMM or a holdout.",
              "comparisons": rows, "references": references, "private_input_hashes": hashes}
    (opt.out / "EVIDENCE.json").write_text(json.dumps(output, indent=2, allow_nan=False) + "\n", encoding="utf8")
    print(json.dumps(s))


if __name__ == "__main__":
    main()
