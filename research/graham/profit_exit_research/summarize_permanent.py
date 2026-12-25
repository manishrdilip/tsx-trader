"""Export the permanent re-entry comparison, requiring exactly 72 starts per scenario."""
from argparse import ArgumentParser
from pathlib import Path
from statistics import median

import pandas as pd

from monthly_permanent import FEES, FILL_MODELS, FIRST, LAST, FINISH, get_json, write_json


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("checkpoints", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--compact-ready", type=Path)
    args = ap.parse_args()
    months = pd.date_range(FIRST, LAST, freq="MS").strftime("%Y-%m-%d").tolist()
    rows = []
    inputs = set()
    for month in months:
        stored = get_json(args.checkpoints / f"{month}.json")
        inputs.add(stored["input_sha256"])
        for result in stored["rows"]:
            if result["start_month"] != month or result["end_date"] != FINISH:
                raise ValueError(f"Invalid comparison dates for {month}")
            a, f = result["A"], result["F"]
            rows.append({name: value for name, value in result.items() if name not in ("A", "F")} |
                        {f"{arm}_{name}": value for arm, metrics in (("A", a), ("F", f))
                         for name, value in metrics.items()})
    if len(inputs) != 1:
        raise ValueError("Mixed price archives")
    checks = 0
    for shard in range(2):
        evidence = get_json(args.checkpoints / f"PARITY_{shard}.json")
        if evidence["input_sha256"] not in inputs:
            raise ValueError("Mismatched archive in parity checks")
        checks += sum(evidence["checks"].values())
    if checks != 12:
        raise ValueError("Incomplete parity checks")
    compact_checks = 0
    if args.compact_ready:
        evidence = get_json(args.compact_ready)
        if evidence["input_sha256"] not in inputs or evidence["exact_checks"] != 4:
            raise ValueError("Unverified shared panel")
        compact_checks = evidence["exact_checks"]
    table = pd.DataFrame(rows)
    groups = []
    for mode in FILL_MODELS:
        for fee in FEES:
            match = table[(table.fill_model == mode) & (table.fee == fee)]
            if match.start_month.tolist() != months:
                raise ValueError(f"Incomplete or duplicate monthly starts for {mode}/{fee}")
            key = match[match.start_month == "2018-01-01"].iloc[0]
            groups.append({"fill_model": mode, "fee": fee, "starts": len(match),
                           "F_higher_CAGR": int((match.F_CAGR > match.A_CAGR).sum()),
                           "F_no_worse_drawdown": int((match.F_max_drawdown <= match.A_max_drawdown).sum()),
                           "F_higher_ratio": int((match.F_ratio > match.A_ratio).sum()),
                           "F_passes_ratio_and_drawdown": int(match.passes_ratio_drawdown.sum()),
                           "median_CAGR_A": median(match.A_CAGR), "median_CAGR_F": median(match.F_CAGR),
                           "median_CAD_gap_F_minus_A": median(match.F_end_CAD - match.A_end_CAD),
                           "jan_2018": {c: float(key[c]) for c in ("A_CAGR", "F_CAGR", "A_max_drawdown",
                                      "F_max_drawdown", "A_ratio", "F_ratio", "A_end_CAD", "F_end_CAD")}})
    args.out.mkdir(parents=True, exist_ok=True)
    table.to_csv(args.out / "MONTHLY_PERMANENT.csv", index=False)
    by_month = table.groupby("start_month").passes_ratio_drawdown.all()
    write_json(args.out / "MONTHLY_PERMANENT_SUMMARY.json",
               {"start_dates": [FIRST, LAST], "common_end": FINISH, "starting_CAD": 5000,
                "portfolio_replays": len(table) * 2, "matched_pairs": len(table),
                "signal_cache_parity_checks": checks, "archive_sha256": inputs.pop(),
                "shared_array_parity_checks": compact_checks,
                "months_F_passes_all_four": by_month[by_month].index.tolist(),
                "scope": "Frozen TFSA research profiles, no ETF cash parking. The 72 common-end windows overlap.",
                "groups": groups})
    for r in groups:
        print(r)


if __name__ == "__main__":
    main()
