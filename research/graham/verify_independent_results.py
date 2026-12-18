"""Verify enacted research checkpoints and print only aggregate JSON counts."""

import argparse
from collections import Counter
import hashlib
import json
from math import isclose, isfinite
from pathlib import Path
import re

import numpy as np
import pandas as pd


REQUIRED_FILES = frozenset({"equity.parquet", "trades.parquet", "execution.json"})
PARTS = ("cash", "receivables", "unsettled_cash", "invested")
TOLERANCE = 1e-7
DIGEST = re.compile(r"[0-9a-fA-F]{64}\Z")
PUBLIC_LABELS = frozenset({"CA", "US", "train", "check", "final", "cost", "delay_and_settlement", "recovery"})
NON_MARKET_EXITS = frozenset({
    "documented_terminal", "unresolved_terminal_scenario", "cash_in_lieu", "unpriced_split_fraction",
})


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def close(left, right):
    return isclose(float(left), float(right), rel_tol=0., abs_tol=TOLERANCE)


def dates(values):
    return pd.to_datetime(values, errors="coerce", format="mixed")


def whole_positive(value):
    return (
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and isfinite(value) and value > 0 and value == int(value)
    )


def inspect_curve(curve, score, detail, errors, alerts):
    if len(curve) < 2 or not isinstance(curve.index, pd.DatetimeIndex):
        errors["invalid_equity_sessions"] += 1
        return
    if curve.index.hasnans or curve.index.has_duplicates or not curve.index.is_monotonic_increasing:
        errors["invalid_equity_sessions"] += 1
        return
    required = ("equity", "contributed", *PARTS)
    if any(column not in curve for column in required):
        errors["missing_equity_columns"] += 1
        return
    numeric = curve[list(required)].to_numpy(dtype=float, copy=False)
    if not np.isfinite(numeric).all():
        errors["nonfinite_equity_ledger"] += 1
        return
    equity = curve.equity
    if (curve.cash < -TOLERANCE).any():
        errors["negative_cash"] += 1
    if (curve[["invested", "receivables", "unsettled_cash", "equity"]] < -TOLERANCE).any(axis=None):
        errors["negative_exposure_or_equity"] += 1
    if (curve.invested - equity > TOLERANCE).any():
        errors["leveraged_invested_value"] += 1
    if not np.allclose(equity, curve[list(PARTS)].sum(axis=1), rtol=0., atol=TOLERANCE):
        errors["daily_ledger_does_not_reconcile"] += 1
    if not close(equity.iloc[-1], score["ending_cad"]):
        errors["ending_score_does_not_reconcile"] += 1
    if not close(equity.iloc[-1] - score["starting_cad"], score["net_profit_cad"]):
        errors["net_score_does_not_reconcile"] += 1
    if len(curve) != score["sessions"]:
        errors["checkpoint_session_count_mismatch"] += 1
    if curve.index[0].date().isoformat() != score["first_session"] or (
        curve.index[-1].date().isoformat() != score["last_session"]
        or score["last_session"] != detail["final_session"]
    ):
        errors["checkpoint_session_dates_mismatch"] += 1
    if not close(detail["unsettled_sale_cash"], curve.unsettled_cash.iloc[-1]):
        errors["unsettled_cash_does_not_reconcile"] += 1
    if not close(sum(detail["unpaid_dividend_receivables"].values()), curve.receivables.iloc[-1]):
        errors["dividends_do_not_reconcile"] += 1
    if (equity <= 0).any():
        alerts["zero_equity_runs"] += 1
    high = equity.clip(lower=score["starting_cad"]).cummax()
    if (equity / high <= .2).any():
        alerts["drawdown_over_80_percent_runs"] += 1
    before = equity.shift(fill_value=score["starting_cad"]).where(lambda s: s > 0)
    jumps = (equity / before - 1).abs() > .5
    alerts["equity_moves_over_50_percent_sessions"] += int(jumps.sum())
    if jumps.any():
        alerts["equity_moves_over_50_percent_runs"] += 1


def inspect_trades(trades, score, equity, errors):
    if len(trades) != score["closed_trades"]:
        errors["closed_trade_count_mismatch"] += 1
    if trades.empty:
        return
    required = {"entry", "exit", "buy_signal", "sell_signal", "shares", "why", "entry_fee", "exit_fee"}
    if not required.issubset(trades.columns):
        errors["missing_trade_columns"] += 1
        return
    entry, exit = dates(trades.entry), dates(trades.exit)
    start, last = equity.index[0], equity.index[-1]
    bad = entry.isna() | exit.isna() | (exit < entry) | (entry < start) | (exit > last)
    errors["invalid_trade_lifetimes"] += int(bad.sum())
    non_market = trades.why.isin(NON_MARKET_EXITS)
    shares = pd.to_numeric(trades.shares, errors="coerce")
    bad = shares.isna() | ~np.isfinite(shares) | (shares < 0) | (shares != np.floor(shares))
    bad |= ~non_market & (shares <= 0)
    errors["invalid_trade_share_quantities"] += int(bad.sum())
    # A weighted-average ETF trade can cover buys from several signal dates.
    # Its execution log carries the actual accepted order time for each fill.
    signals = dates(trades.buy_signal)
    errors["future_trade_entry_signals"] += int((signals.notna() & (signals >= entry)).sum())
    signals = dates(trades.sell_signal)
    errors["future_trade_exit_signals"] += int((~non_market & (signals.isna() | (signals >= exit))).sum())
    fees = trades[["entry_fee", "exit_fee"]].to_numpy(dtype=float, copy=False)
    if not np.isfinite(fees).all() or (fees < -TOLERANCE).any():
        errors["invalid_trade_fees"] += 1


def inspect_orders(detail, score, curve, errors, alerts, stats):
    counts = detail["counts"]
    filled = [item for item in detail["orders"] if item.get("status") == "filled"]
    expected = counts.get("buy_filled", 0) + counts.get("sell_filled", 0)
    if len(filled) != expected:
        errors["fill_log_count_mismatch"] += 1
    stats["fills_checked"] += len(filled)
    sessions = set(curve.index)
    entered = set()
    inventory = Counter()
    match_quantities = not counts.get("splits_applied", 0)
    stats["exact_share_inventory_runs"] += int(match_quantities)
    for order in filled:
        side = order.get("side")
        qty = order.get("quantity")
        price = order.get("price")
        signal, fill = dates(order.get("signal")), dates(order.get("date"))
        if side not in ("buy", "sell") or not whole_positive(qty):
            errors["invalid_fill_side_or_quantity"] += 1
        if not isinstance(price, (int, float)) or not isfinite(price) or price <= 0:
            errors["invalid_fill_price"] += 1
        if pd.isna(signal) or pd.isna(fill) or signal >= fill or fill not in sessions:
            errors["fill_without_earlier_signal"] += 1
        key = order.get("sleeve"), order.get("sym")
        if side == "buy":
            entered.add(key)
        elif side == "sell" and key not in entered:
            errors["sale_without_prior_purchase"] += 1
        if match_quantities and whole_positive(qty) and side in ("buy", "sell"):
            inventory[key] += qty if side == "buy" else -qty
            if inventory[key] < 0:
                errors["long_only_inventory_overdraw"] += 1
    for field, score_key in (("fees", "fee_cad"), ("slippage", "slippage_cad"), ("fx_cost", "fx_cost_cad")):
        if not close(detail.get(field, 0.), score.get(score_key, 0.)):
            errors["execution_cost_score_mismatch"] += 1
    unresolved = detail["unresolved"]
    if len(unresolved) != score["unresolved_event_count"]:
        errors["unresolved_score_count_mismatch"] += 1
    if bool(detail["qualifying_terminal_values"]) != score["qualifying_terminal_values"]:
        errors["terminal_score_status_mismatch"] += 1
    if unresolved:
        alerts["runs_with_unresolved_events"] += 1
        alerts["unresolved_events"] += len(unresolved)


def inspect_run(folder, score, errors, alerts, stats):
    hashes = score["private_artifact_sha256"]
    if not isinstance(hashes, dict) or set(hashes) != REQUIRED_FILES:
        errors["checkpoint_artifact_list_mismatch"] += 1
        return
    invalid = False
    for name in sorted(REQUIRED_FILES):
        target = folder / name
        expected = hashes[name]
        if not isinstance(expected, str) or DIGEST.fullmatch(expected) is None:
            errors["invalid_checkpoint_artifact_hash"] += 1
            invalid = True
        elif not target.is_file():
            errors["missing_artifact"] += 1
            invalid = True
        elif target.resolve().parent != folder.resolve() or sha256(target) != expected.lower():
            errors["artifact_hash_mismatch"] += 1
            invalid = True
        else:
            stats["artifact_hashes_verified"] += 1
    if invalid:
        return
    equity = pd.read_parquet(folder / "equity.parquet")
    trades = pd.read_parquet(folder / "trades.parquet")
    detail = read_json(folder / "execution.json")
    inspect_curve(equity, score, detail, errors, alerts)
    # Skip date-dependent checks only when the equity artifact has no usable dates.
    if len(equity) and isinstance(equity.index, pd.DatetimeIndex):
        inspect_trades(trades, score, equity, errors)
        inspect_orders(detail, score, equity, errors, alerts, stats)
    stats["replays_read"] += 1


def _paths(root):
    return sorted(set(
        path for mask in ("CHECKPOINT.json", "*/CHECKPOINT.json", "*/*/CHECKPOINT.json")
        for path in root.glob(mask) if path.is_file()
    ))


def verify(root):
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("Replay output directory does not exist")
    stats, errors, alerts = Counter(), Counter(), Counter()
    windows = []
    for checkpoint in _paths(root):
        window_stats, window_errors, window_alerts = Counter(), Counter(), Counter()
        if not checkpoint.resolve().is_relative_to(root):
            errors["checkpoint_path_escape"] += 1
            continue
        try:
            check = read_json(checkpoint)
            entries = check["results"]
            failed = check.get("failed", {})
            if not isinstance(entries, dict) or not isinstance(failed, dict):
                raise TypeError("Invalid checkpoint replay state")
            window_stats["enacted_replays"] = len(entries)
            window_stats["checkpoint_failed_replays"] = len(failed)
            if set(entries) & set(failed):
                window_errors["checkpoint_state_overlap"] += 1
            manifest_path = checkpoint.parent.parent / "RUN_MANIFEST.json"
            if manifest_path.exists():
                expected = read_json(manifest_path)["identity"]
                identity = check["identity"]
                if "stress" in identity:
                    expected = {**expected, "stress": checkpoint.parent.name}
                if expected != identity:
                    window_errors["checkpoint_identity_mismatch"] += 1
            for name, score in entries.items():
                folder = checkpoint.parent / name
                if Path(name).name != name or folder.resolve().parent != checkpoint.parent.resolve():
                    window_errors["artifact_directory_escape"] += 1
                    continue
                issues = sum(window_errors.values())
                try:
                    inspect_run(folder, score, window_errors, window_alerts, window_stats)
                except (KeyError, TypeError, ValueError, OSError, OverflowError, RuntimeError):
                    window_errors["unreadable_or_malformed_replays"] += 1
                if sum(window_errors.values()) == issues:
                    window_stats["replays_verified"] += 1
        except (KeyError, TypeError, ValueError, OSError):
            window_errors["unreadable_or_malformed_checkpoints"] += 1
        stats.update(window_stats)
        errors.update(window_errors)
        alerts.update(window_alerts)
        # Use only recognized stage/market labels in the aggregate report.
        stage = checkpoint.parent.name
        market = checkpoint.parent.parent.name
        window = {"stage": stage if stage in PUBLIC_LABELS else "other",
                  "market": market if market in {"CA", "US"} else "unspecified",
                  **window_stats,
                  "errors": {k: v for k, v in sorted(window_errors.items()) if v},
                  "alerts": {k: v for k, v in sorted(window_alerts.items()) if v}}
        windows.append(window)
    return {
        "status": "FAIL" if sum(errors.values()) else "PASS" if stats["enacted_replays"] else "INCONCLUSIVE",
        "scope": "completed checkpoint entries present at read time",
        "windows_with_checkpoints": len(windows),
        "completed_market_summaries_present": sum(
            int((root / path / "SUMMARY.json").is_file()) for path in ("CA", "US")
        ),
        **{key: stats[key] for key in ("enacted_replays", "checkpoint_failed_replays", "replays_read",
                                       "replays_verified", "artifact_hashes_verified", "fills_checked",
                                       "exact_share_inventory_runs")},
        "errors": {k: v for k, v in sorted(errors.items()) if v},
        "alerts": {k: v for k, v in sorted(alerts.items()) if v},
        "windows": windows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="root, market, or single-window replay output directory")
    args = parser.parse_args()
    if not args.output.is_dir():
        parser.error("replay output directory does not exist")
    report = verify(args.output)
    print(json.dumps(report, indent=2, allow_nan=False))
    return int(report["status"] == "FAIL")


if __name__ == "__main__":
    raise SystemExit(main())
