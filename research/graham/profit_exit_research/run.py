"""Preregistered, offline profit-exit comparisons against VMM research references."""
from argparse import ArgumentParser
from pathlib import Path
import pickle
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
from canada_successor_alias import apply_mattr_alias
from independent_engine import Cfg, run
from independent_run import digest, get_json, set_view, write_json
from independent_vmm import ResearchRules, VMMReference
from replay_verified_canada import apply_cash_events

PROTOCOL = get_json(ROOT / "PROTOCOL.json")


class CachedReference(VMMReference):
    def __init__(self, panel, name, rules, calm_cache):
        super().__init__(panel, name=name, index_symbol="XIU.TO", rules=rules)
        self.calm_cache = calm_cache

    def _calm(self, ranked):
        key = self._i, ranked.tobytes()
        if key not in self.calm_cache:
            self.calm_cache[key] = super()._calm(ranked)
        return self.calm_cache[key]


class ProfitExit(CachedReference):
    def __init__(self, panel, name, rules, calm_cache):
        super().__init__(panel, name, rules, calm_cache)
        self.variant = name
        self.peaks_by_position = {}
        self.awaiting_profit_exit = {}
        self.rebuy_after = {}

    def begin_day(self, d, positions, cash, equity):
        super().begin_day(d, positions, cash, equity)
        session = self.dates.get_loc(d)
        for symbol, entry in tuple(self.awaiting_profit_exit.items()):
            if symbol not in positions or positions[symbol]["entry_date"] != entry:
                self.awaiting_profit_exit.pop(symbol)
                self.rebuy_after[symbol] = session + 5

    def decide(self, d, held):
        i = self.dates.get_loc(d)
        return [symbol for symbol in super().decide(d, held)
                if symbol in held or i >= self.rebuy_after.get(symbol, -1)]

    def exit_order(self, d, symbol, lot):
        self._snapshot(d)
        px = self.raw[self._i, self.col[symbol]]
        basis = lot["broker_average"]
        key = (symbol, lot["entry_date"])
        current = px / basis if np.isfinite(px) and px > 0 and np.isfinite(basis) and basis > 0 else None
        peak = max(current, self.peaks_by_position.get(key, current)) if current is not None else None
        if peak is not None:
            self.peaks_by_position[key] = peak
        if self.exit_now(d, symbol, lot):
            return "exit_signal", 1.
        if current is None:
            return None
        rule = self.variant
        if (rule == "B" and current >= 1.20) or (rule == "C" and current >= 1.30):
            if lot["sh"] >= 2 and not lot.get("partial_completed"):
                return "profit_half", .5
        full = ((rule == "D" and peak >= 1.15 and current <= peak * .88)
                or (rule == "E" and peak >= 1.20 and current <= 1.)
                or (rule == "F" and current >= 1.25))
        if full:
            self.awaiting_profit_exit[symbol] = lot["entry_date"]
            return "profit_full", 1.
        return None


def summarize(case, curve, fills, audit):
    equity = curve.equity
    years = (curve.index[-1] - curve.index[0]).days / 365.25
    cagr = (equity.iloc[-1] / PROTOCOL["starting_cad"]) ** (1 / years) - 1
    dd = (1 - equity / equity.cummax()).max()
    positions = fills.groupby(["sym", "entry"], sort=False).pnl.sum() if len(fills) else pd.Series(dtype=float)
    winners = positions[positions > 0]
    losers = positions[positions < 0]
    return {"CAGR": float(cagr), "max_drawdown": float(dd), "return_drawdown": float(cagr / dd) if dd else None,
            "win_rate": float(len(winners) / len(positions)) if len(positions) else None,
            "average_win_CAD": float(winners.mean()) if len(winners) else None,
            "average_loss_CAD": float(losers.mean()) if len(losers) else None,
            "trades_per_year": len(positions) / years, "closed_positions": len(positions),
            "winners_became_losses": sum(case.peaks_by_position.get(k, 0) >= 1.20 for k in losers.index),
            "partial_fills": int((fills.why == "profit_half").sum()),
            "full_profit_exits": int((fills.why == "profit_full").sum()),
            "terminal_issues": len(audit["unresolved"]), "ending_CAD": float(equity.iloc[-1]),
            "fees_CAD": audit["fees"], "slippage_CAD": audit["slippage"]}


def test_window(panel, seq, account, cost, dates, output, results, calm_cache, checkpoint, opening_limits=None):
    lo, hi = dates
    window = set_view(panel, hi)
    settings = PROTOCOL["accounts"][account]
    rules = ResearchRules(**(settings | {"review_months": tuple(settings["review_months"])}))
    cfg = Cfg(fee=cost, max_pos=rules.max_slots, settlement_sessions=1, record_order_log=True,
              opening_limits=opening_limits)
    for letter in seq:
        tag = f"{account}_{lo}_{cost}_{letter}"
        paths = [output / f"LOCAL_{tag}_{name}.parquet" for name in ("equity", "exit_legs")]
        if letter in results:
            if not all(path.is_file() for path in paths):
                raise ValueError(f"Archived artifacts missing for {tag}")
            continue
        model = ProfitExit(window, letter, rules, calm_cache)
        curve, fills, detail = run(window, model, cfg, lo, hi, actions=window.actions)
        if letter == "A":
            control = CachedReference(window, "untouched_reference", rules, calm_cache)
            original, _, _ = run(window, control, cfg, lo, hi, actions=window.actions)
            pd.testing.assert_frame_equal(original, curve)
        metrics = summarize(model, curve, fills, detail)
        if opening_limits is not None:
            metrics["unfilled_opening_sell_limits"] = detail["counts"].get("opening_sell_limit_not_filled", 0)
            metrics["unfilled_opening_buy_limits"] = detail["counts"].get("opening_buy_limit_not_filled", 0)
        curve.to_parquet(paths[0])
        fills.to_parquet(paths[1])
        results[letter] = metrics
        checkpoint()
        print(account, lo, cost, letter, f'{metrics["CAGR"]:.4%}', f'{metrics["max_drawdown"]:.4%}', flush=True)


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--opening-limits", action="store_true",
                    help="Later-period 0.50% sensitivity at the pinned live +/- opening limits")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    path = args.archive / "panel_CA.pkl"
    source = digest(path)
    if get_json(args.archive / "inputs_CA.json")["private_panel_sha256"] != source:
        raise ValueError("Canadian panel hash changed")
    with path.open("rb") as file:
        panel = pickle.load(file)
    apply_mattr_alias(panel)
    apply_cash_events(panel)
    opening_limits = (1.01, .97) if args.opening_limits else None
    output_file = args.out / "AGGREGATE.json"
    mode = "day_limits_at_open" if opening_limits else "next_valid_open"
    info = get_json(output_file) if output_file.is_file() else {
        "protocol": PROTOCOL, "input_sha256": source, "panels": {}, "mode": mode}
    if info["protocol"] != PROTOCOL or info["input_sha256"] != source or info.get("mode", "next_valid_open") != mode:
        raise ValueError("Checkpoint does not match the frozen study")
    calm_cache = {}
    for account in PROTOCOL["accounts"]:
        for window, dates in PROTOCOL["windows"].items():
            if opening_limits and window != "later":
                continue
            for cost in ([.005] if opening_limits else PROTOCOL["fees_per_side"]):
                dest = info["panels"].setdefault(account, {}).setdefault(window, {}).setdefault(str(cost), {})
                test_window(panel, PROTOCOL["rules"], account, cost, dates, args.out, dest, calm_cache,
                            lambda: write_json(output_file, info), opening_limits=opening_limits)
    gates = {}
    for account, periods in info["panels"].items():
        gates[account] = {}
        for letter in tuple(PROTOCOL["rules"])[1:]:
            verdicts = {}
            for fee, metrics in periods["later"].items():
                baseline = metrics["A"]
                challenger = metrics[letter]
                verdicts[fee] = (challenger["max_drawdown"] <= baseline["max_drawdown"]
                                 and challenger["return_drawdown"] is not None and baseline["return_drawdown"] is not None
                                 and challenger["return_drawdown"] > baseline["return_drawdown"])
            gates[account][letter] = {"by_cost": verdicts, "passes_matched_proxy": all(verdicts.values())}
    info["later_slice_gate"] = gates
    write_json(output_file, info)


if __name__ == "__main__":
    main()
