"""Run the frozen independent Graham matrix against locally prepared panels."""
import argparse
from copy import copy
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import pickle
import time
import traceback

import numpy as np
import pandas as pd

from independent_engine import Cfg, run
from independent_panel import CrossSections
from independent_strategies import stock_cases
from independent_vmm import MODEL_SCOPE, SOURCE_BLOBS, SOURCE_COMMIT

SPLITS = {
    "train": ("2001-01-01", "2012-12-31"),
    "check": ("2013-01-01", "2018-12-31"),
    "final": ("2019-01-01", "2026-11-30"),
}
MAX_FINALISTS = 5
STRESS = {
    "cost": ({"fee": .01}, 0.),
    "delay_and_settlement": ({"execution_delay_sessions": 1, "settlement_sessions": 1}, 0.),
    "recovery": ({}, .50),
}


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, indent=2, sort_keys=True, default=str, allow_nan=False), encoding="utf-8")
    temp.replace(path)


def get_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def freeze_code():
    root = Path(__file__).parent
    names = [*root.glob("independent_*.py"), *root.glob("strategies/*.py"),
             root / "audit_ledger.py", root / "backtest.py", root / "INDEPENDENT_PROTOCOL.md"]
    return {f.relative_to(root).as_posix(): digest(f) for f in sorted(names)
            if f.is_file() and f.name != "independent_report.py"}


def set_view(panel, until):
    """Do not hand training or validation strategies arrays past their end date."""
    p = copy(panel)
    end = pd.Timestamp(until)
    p.dates = panel.dates[panel.dates <= end]
    for attr in ("adj", "raw_close", "raw_open", "dvol20", "fx_open", "fx_close"):
        if hasattr(panel, attr):
            setattr(p, attr, getattr(panel, attr).loc[:end])
    p.close = p.raw_close
    p.fund = panel.fund[panel.fund.filing_date <= end]
    p.div_history = {s: [(d, v) for d, v in rows if d <= end]
                     for s, rows in panel.div_history.items()}
    p.__dict__.pop("_independent_execution_arrays", None)
    return p


def metrics(equity, trades, detail, start_cash=5000.):
    e = equity.equity
    if len(e) < 2 or not np.isfinite(e).all() or (e < 0).any():
        raise ValueError("A valid episode needs at least two finite nonnegative balance observations")
    years = max((e.index[-1] - e.index[0]).days / 365.2425, 1 / 365.2425)
    dd = e / e.clip(lower=start_cash).cummax() - 1
    weeks = e.resample("W-FRI").last().dropna()
    weekly = weeks.diff()
    weekly.iloc[0] = weeks.iloc[0] - start_cash
    profits = trades.pnl.dropna().astype(float) if "pnl" in trades else pd.Series(dtype=float)
    top = profits[profits > 0].nlargest(int(np.ceil(.05 * len(profits))))
    return {
        "first_session": str(e.index[0].date()), "last_session": str(e.index[-1].date()),
        "sessions": len(e), "starting_cad": start_cash, "ending_cad": float(e.iloc[-1]),
        "net_profit_cad": float(e.iloc[-1] - start_cash), "cagr": float((e.iloc[-1] / start_cash) ** (1 / years) - 1),
        "max_drawdown": float(-dd.min()), "turnover_annual": float(detail["turnover_gross"] / max(e.mean(), 1.) / years),
        "closed_trades": len(trades), "average_holding_calendar_days": float(trades.days.mean()) if len(trades) else None,
        "fee_cad": detail["fees"], "slippage_cad": detail["slippage"], "fx_cost_cad": detail.get("fx_cost", 0.),
        "weekly_net_cad_mean": float(weekly.mean()), "weekly_net_cad_median": float(weekly.median()),
        "weekly_net_cad_p05": float(weekly.quantile(.05)), "weekly_net_cad_p95": float(weekly.quantile(.95)),
        "weeks_at_least_cad150": int((weekly >= 150).sum()), "weekly_observations": len(weekly),
        "after_largest_5pct_wins_removed_cad": float(e.iloc[-1] - top.sum()),
        "unresolved_event_count": len(detail["unresolved"]),
        "qualifying_terminal_values": bool(detail["qualifying_terminal_values"]),
        "has_corporate_receivables_at_end": bool(detail["unpaid_dividend_receivables"]),
        "counts": detail["counts"],
    }


def paired_bootstrap(candidate, benchmark, finalists, n=2000):
    a, b = candidate.align(benchmark, join="inner")
    if len(a) < 252 or (a <= 0).any() or (b <= 0).any():
        return {"verdict": "INCONCLUSIVE", "observations": len(a)}
    ratio = np.log(a.to_numpy(dtype=float) / b.to_numpy(dtype=float))
    changes = np.diff(ratio, prepend=0.)
    rng = np.random.default_rng(20261217)
    block = 21
    count = int(np.ceil(len(changes) / block))
    starts = rng.integers(0, len(changes), size=(n, count))
    path = ((starts[:, :, None] + np.arange(block)) % len(changes)).reshape(n, -1)[:, :len(changes)]
    diffs = np.expm1(changes[path].mean(axis=1) * 252)
    return {
        "observations": len(a), "replications": n, "block_sessions": block,
        "relative_annualized_point_estimate": float(np.expm1(changes.mean() * 252)),
        "relative_annualized_ci95": [float(v) for v in np.quantile(diffs, [.025, .975])],
        "relative_annualized_bonferroni_lower": float(np.quantile(diffs, .05 / max(1, finalists))),
        "bootstrap_fraction_nonpositive": float((diffs <= 0).mean()),
    }


def shortlist(train, check, reference, excluded):
    candidates = [
        name for name, m in check.items()
        if name in train and name not in excluded and not name.startswith(("RANDOM_", "G12_"))
        and all(book[name]["closed_trades"] >= 10 and book[name]["net_profit_cad"] > 0
                and book[name]["ending_cad"] > book[reference]["ending_cad"] for book in (train, check))
    ]
    return sorted(candidates, key=lambda k: (check[k]["max_drawdown"] > .20,
                  -check[k]["ending_cad"], check[k]["max_drawdown"], k))[:MAX_FINALISTS]


def _case_books(p, xs):
    from independent_allocation import allocation_cases, run_allocation
    from independent_combo import combo_cases, run_combo
    pairs = [(case, run) for case in stock_cases(p, xs)]
    pairs.extend((case, run_allocation) for case in allocation_cases(p))
    pairs.extend((case, run_combo) for case in combo_cases(p, xs))
    cases = {case.name: (case, replay) for case, replay in pairs}
    if len(cases) != len(pairs):
        raise ValueError("Duplicate strategy name")
    return cases


def _persist_frames(out, eq, ts, detail):
    for name, frame in (("equity", eq), ("trades", ts)):
        dst = out / f"{name}.parquet"
        temp = dst.with_suffix(".tmp")
        frame.to_parquet(temp, compression="zstd")
        temp.replace(dst)
    write_json(out / "execution.json", detail)


def simulate(panel, directory, split, identity, changes=None, recovery=0., selections=None):
    lo, hi = SPLITS[split]
    p = set_view(panel, hi)
    feature_folder = directory.parent / f"private_features_{panel.mkt}"
    xs = CrossSections(p, feature_folder)
    cases = _case_books(p, xs)
    byname = list(cases) if selections is None else selections
    directory.mkdir(parents=True, exist_ok=True)
    index = directory / "CHECKPOINT.json"
    result = get_json(index) if index.exists() else {"identity": identity, "results": {}, "failed": {}}
    if result["identity"] != identity:
        raise ValueError(f"Checkpoint identity mismatch at {directory.name}. Choose a fresh results folder.")
    done = result["results"]
    for name in byname:
        if name in done:
            path = directory / name
            for basename, expected in done[name]["private_artifact_sha256"].items():
                if digest(path / basename) != expected:
                    raise ValueError(f"Checkpoint artifact fails verification for {name}")
            continue
        one_start = time.perf_counter()
        strat, replay = cases[name]
        config = Cfg(max_pos=getattr(strat, "n", 20), record_order_log=True, **(changes or {}))
        out = directory / name
        out.mkdir(exist_ok=True)
        try:
            eq, ts, detail = replay(p, strat, config, lo, hi, actions=p.actions, recovery=recovery)
            out_stats = metrics(eq, ts, detail)
            _persist_frames(out, eq, ts, detail)
            out_stats["private_artifact_sha256"] = {f.name: digest(f) for f in out.iterdir()
                                                      if f.name in {"equity.parquet", "trades.parquet", "execution.json"}}
            out_stats["config"] = asdict(config)
            out_stats["runtime_seconds"] = round(time.perf_counter() - one_start, 3)
            done[name] = out_stats
            result["failed"].pop(name, None)
            print(f"{panel.mkt} {directory.name} {name}: C${out_stats['ending_cad']:,.2f} "
                  f"drawdown {out_stats['max_drawdown']:.2%}, {out_stats['closed_trades']} trades "
                  f"({out_stats['runtime_seconds']} seconds)", flush=True)
        except Exception:
            result["failed"][name] = traceback.format_exc()
            print(f"{panel.mkt} {directory.name} {name}: ERROR", flush=True)
            print(result["failed"][name], flush=True)
        write_json(index, result)
    return done, result["failed"], byname


def analyze(market, destination):
    from importlib.metadata import version

    elapsed = time.perf_counter()
    data = get_json(destination / f"inputs_{market}.json")
    panel_path = destination / f"panel_{market}.pkl"
    if digest(panel_path) != data["private_panel_sha256"]:
        raise ValueError("Prepared panel checksum mismatch")
    with panel_path.open("rb") as f:
        panel = pickle.load(f)  # This path contains this tool's own local cache only.
    sector_path = destination / f"sectors_{market}.json"
    if sector_path.exists():
        panel.sector.update(get_json(sector_path))
    directory = destination / market
    directory.mkdir(exist_ok=True)
    identity = {"inputs": data["private_panel_sha256"], "code": freeze_code(),
                "sector_supplement": digest(sector_path) if sector_path.exists() else None,
                "periods": {k: list(v) for k, v in SPLITS.items()},
                "versions": {p: version(p) for p in ("numpy", "pandas", "pyarrow")}}
    manifest = directory / "RUN_MANIFEST.json"
    if manifest.exists() and get_json(manifest)["identity"] != identity:
        raise ValueError("This run was frozen with a different input or code revision")
    write_json(manifest, {"identity": identity, "data": data, "pid": os.getpid(),
                          "vmm_source": SOURCE_COMMIT, "source_blobs": SOURCE_BLOBS})
    train, errors_train, names = simulate(panel, directory / "train", "train", identity)
    check, errors_check, _ = simulate(panel, directory / "check", "check", identity)
    reference = next(k for k in names if k.endswith("_REFERENCE_APPROX"))
    passive = next(k for k in names if k.startswith("INDEX_buy_and_hold"))
    controls = [reference, passive, "CASH"]
    if not all(k in train and k in check for k in controls):
        raise RuntimeError("A matched strategy or benchmark run failed")
    excluded = {*controls, "VMM_ARCHIVED_GRAHAM_RULES"}
    frozen = directory / "FROZEN_FINALISTS.json"
    spec = {"identity": identity, "controls": controls, "finalists": shortlist(train, check, reference, excluded)}
    if frozen.exists() and get_json(frozen) != spec:
        raise ValueError("The recorded final shortlist differs from the computed one")
    if not frozen.exists():
        write_json(frozen, spec)
    picks = spec["finalists"]
    final, errors_final, _ = simulate(panel, directory / "final", "final", identity,
                                     selections=controls + picks)
    stresses, stress_errors = {}, {}
    if picks:
        for label, (changes, recovery) in STRESS.items():
            stresses[label], stress_errors[label], _ = simulate(
                panel, directory / label, "final", {**identity, "stress": label}, changes,
                recovery, selections=[reference] + picks)
    if not all(k in final for k in controls):
        raise RuntimeError("The final comparison lacks a matched benchmark")
    ref = final[reference]
    ref_eq = pd.read_parquet(directory / "final" / reference / "equity.parquet").equity
    assessments = {}
    for name in picks:
        if name not in final:
            assessments[name] = {"verdict": "INCONCLUSIVE", "reason": "Replay failed"}
            continue
        m = final[name]
        curve = pd.read_parquet(directory / "final" / name / "equity.parquet").equity
        boot = paired_bootstrap(curve, ref_eq, len(picks))
        gates = {
            "positive_net_excess": "PASS" if m["ending_cad"] > ref["ending_cad"] else "FAIL",
            "bootstrap": (
                "PASS" if boot.get("relative_annualized_bonferroni_lower", -1) > 0 else boot.get("verdict", "FAIL")
            ),
            "largest_wins_removed": ("PASS" if m["after_largest_5pct_wins_removed_cad"] >
                                     ref["after_largest_5pct_wins_removed_cad"] else "FAIL"),
            "documented_terminal": ("PASS" if m["qualifying_terminal_values"] and ref["qualifying_terminal_values"]
                                     else "INCONCLUSIVE"),
            "preferred_drawdown": "PASS" if m["max_drawdown"] <= .20 else "FAIL",
            "production_vmm_match": "INCONCLUSIVE",
            "genuinely_unseen_forward_period": "INCONCLUSIVE",
        }
        if name.startswith(("G", "H", "VMM_QUALITY", "VMM_GRAHAM", "VMM_VALUE")) or "QUALITY" in name or "VALUE" in name:
            gates["original_fundamental_vintages"] = "INCONCLUSIVE"
        for label, results in stresses.items():
            if name not in results or reference not in results:
                gates[label] = "INCONCLUSIVE"
            else:
                gates[label] = "PASS" if results[name]["ending_cad"] > results[reference]["ending_cad"] else "FAIL"
        required = [v for k, v in gates.items() if k != "preferred_drawdown"]
        assessments[name] = {"gates": gates, "bootstrap": boot, "verdict": "FAIL" if "FAIL" in required
                             else "INCONCLUSIVE" if "INCONCLUSIVE" in required else "PASS"}
    results = {
        "input_audit": data, "reference": reference, "controls": controls, "scope_of_reference": list(MODEL_SCOPE),
        "matrix": {"configured_in_each_of_train_and_check": len(names), "completed_train": len(train),
                   "completed_check": len(check), "completed_final": len(final), "frozen_finalists": picks,
                   "successful_stress_replays": sum(map(len, stresses.values()))},
        "train": train, "check": check, "final": final, "stress": stresses, "validation": assessments,
        "unsupported": {"G09": "No complete dated deal universe, hedges and contractual payouts."},
        "errors": {"train": errors_train, "check": errors_check, "final": errors_final, "stress": stress_errors},
        "promoted": [name for name, value in assessments.items() if value["verdict"] == "PASS"],
        "runtime_seconds": round(time.perf_counter() - elapsed, 2),
    }
    write_json(directory / "SUMMARY.json", results)
    print(json.dumps({"market": market, "matrix": results["matrix"], "promoted": results["promoted"]}), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--market", choices=["CA", "US"], required=True)
    args = cli.parse_args()
    analyze(args.market, args.output)


if __name__ == "__main__":
    main()
