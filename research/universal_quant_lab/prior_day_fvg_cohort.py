"""Run the frozen screenshot setup across the audited U.S. five-minute cohort."""
import argparse
import os
from pathlib import Path

import numpy as np

from available_intraday_screen import END, SPLIT, START, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from prior_day_fvg_replay import GRID, PANEL, evaluate
from run_universe import read


def summarize(rows):
    summary = []
    for index, (lookback, stop, target) in enumerate(GRID):
        variants = [r[index] for r in rows]
        if not variants:
            break
        row = {"lookback_15m_bars": lookback, "stop": stop, "target": target}
        for phase in ("training", "later"):
            records = [r[phase] for r in variants]
            nets = [r["net"] for r in records]
            row[phase] = {"mean_net": float(np.mean(nets)),
                          "mean_drawdown": float(np.mean([r["drawdown"] for r in records])),
                          "trades": sum(r["trades"] for r in records),
                          "wins": sum(r["wins"] for r in records),
                          "symbols_with_trades": sum(r["trades"] > 0 for r in records),
                          "profitable_symbols": sum(n > 0 for n in nets)}
        summary.append(row)
    return sorted(summary, key=lambda r: -r["training"]["mean_net"])


def run(root, out):
    source = root/"results/amd-smc-v2/plan.json"
    first_run = root/"results/prior-day-fvg-replay-v2/plan.json"
    files = ("prior_day_fvg_replay.py", "amd_smc_screen.py", "available_intraday_screen.py")
    code = {p.name: digest(p) for p in [Path(__file__), *(Path(__file__).with_name(n) for n in files)]}
    pin = out/"plan.json"
    if not pin.exists():
        base = read(first_run)
        if base["code_sha256"] != code["prior_day_fvg_replay.py"]:
            raise ValueError("Original screenshot rule code differs from the pilot")
        jobs = [j for j in read(source)["jobs"] if j["market"] == "US" and j["interval"] == "5m"]
        jobs.sort(key=lambda j: (j["symbol"] not in PANEL, j["symbol"]))
        atomic_json(pin, {"source_sha256": digest(source), "pilot_sha256": digest(first_run),
                         "code": code, "jobs": jobs, "grid": GRID, "definitions": base["definitions"],
                         "dates": [START, SPLIT, END],
                         "scope": "provisional prior-session FVG development replay"})
    validated = read(pin)
    if validated["code"] != code:
        raise ValueError("The frozen cohort implementation changed")
    scope_hash = digest(pin)
    checkpoints = out/"checkpoints"
    checkpoints.mkdir(exist_ok=True)
    scored, excluded = {}, {}
    verified = 0

    def publish(state, symbol=None, error=None):
        status = {"state": state, "pid": os.getpid(), "symbol": symbol, "updated_utc": now(),
                  "checked": len(scored)+len(excluded), "target": len(validated["jobs"]),
                  "eligible_symbols": len(scored), "excluded_symbols": len(excluded),
                  "symbol_rule_replays": len(scored)*len(GRID), "pilot_symbols_reproduced": verified,
                  "official_evaluations": 0, "error": error}
        atomic_json(out/"progress.json", status)
        if state == "complete" or status["checked"] % 10 == 0:
            atomic_json(out/"report.json", {**status, "plan_sha256": scope_hash,
                        "scope": validated["scope"], "dates": validated["dates"],
                        "summary": summarize(scored.values()), "excluded": excluded,
                        "limits": ["Equal-weight summary of separate $5,000 accounts.",
                                   "Historical development period. No independent holdout and no promotion."]})

    for job in validated["jobs"]:
        symbol = job["symbol"]
        file = checkpoints/(symbol+".json")
        try:
            if not file.exists():
                check(root)
                result = evaluate(root, job)
                atomic_json(file, {"symbol": symbol, "plan_sha256": scope_hash, "rows": result})
            record = read(file)
            if record["plan_sha256"] != scope_hash or record["symbol"] != symbol:
                raise ValueError("Unexpected checkpoint identity")
            rows = record["rows"]
            replicate = first_run.parent/(symbol+".json")
            if replicate.exists():
                if read(replicate)["rows"] != rows:
                    raise ValueError(f"Could not reproduce the original {symbol} results")
                verified += 1
            if rows is None:
                excluded[symbol] = "Fewer than 35 eligible sessions in either split."
            else:
                scored[symbol] = rows
            publish("running", symbol)
        except Exception as exc:
            publish("failed", symbol, f"{type(exc).__name__}: {exc}")
            raise
    publish("complete")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("out", type=Path)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    with exclusive(a.out/"worker.lock"):
        run(a.root, a.out)
