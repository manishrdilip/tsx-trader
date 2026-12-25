"""Matched permanent re-entry check for TFSA A versus F, with monthly restarts."""
from argparse import ArgumentParser
import math
from pathlib import Path
import pickle
from time import monotonic

import numpy as np
import pandas as pd

from run import (Cfg, PROTOCOL, ProfitExit, ResearchRules, VMMReference, apply_cash_events,
                 apply_mattr_alias, digest, get_json, run, set_view, write_json)
from independent_vmm import STOP_DRAW_DOWN

FEES = tuple(PROTOCOL["fees_per_side"])
FILL_MODELS = {"next_open": None, "opening_limit": (1.01, .97)}
FIRST = "2016-01-01"
LAST = "2021-12-01"
FINISH = PROTOCOL["windows"]["later"][1]
RULES = ResearchRules(max_slots=8, review_months=(1, 4, 7, 10), hold_days=182)


class Permanent(ProfitExit):
    """Leave the ordinary VMM blocks alone and make only filled profit exits permanent."""

    def __init__(self, panel, variant, rules, calm_cache):
        super().__init__(panel, variant, rules, calm_cache)
        self.profit_lots = {}

    def exit_order(self, d, symbol, lot):
        decision = super().exit_order(d, symbol, lot)
        if decision == ("profit_full", 1.):
            self.profit_lots[symbol] = lot
        return decision

    def begin_day(self, d, positions, cash, equity):
        for symbol, lot in tuple(self.profit_lots.items()):
            if positions.get(symbol) is lot:
                continue
            self.profit_lots.pop(symbol)
            self.awaiting_profit_exit.pop(symbol, None)
            if lot.get("closed_trade", {}).get("why") == "profit_full":
                self.rebuy_after[symbol] = math.inf
        super().begin_day(d, positions, cash, equity)


class DailyCache:
    """Compute close-based signals once without caching any orders or holdings."""

    def __init__(self, panel):
        base = VMMReference(panel, name="signal_cache", index_symbol="XIU.TO", rules=RULES)
        self.index = base.dates
        self.day = {d: i for i, d in enumerate(self.index)}
        self.rows = {}
        for d in self.index[self.index >= pd.Timestamp(FIRST)]:
            base._snapshot(d)
            eligible = np.flatnonzero(base._eligible & (base._ret >= base._entry_cut) & base._above)
            if len(eligible):
                eligible = eligible[np.argsort(-base._ret[eligible], kind="stable")]
            self.rows[base._i] = (
                (base._close < base._sma) | (base._ret < base._exit_cut),
                bool(base._above[base.index]), tuple(base.columns[eligible]),
            )


class FastPermanent(Permanent):
    def __init__(self, panel, variant, cache):
        super().__init__(panel, variant, RULES, {})
        self.cache = cache

    def _snapshot(self, d):
        self._i = self.cache.day[d]
        self._close = self.adj[self._i]

    def exit_now(self, d, sym, position):
        self._snapshot(d)
        j = self.col[sym]
        price = self._close[j]
        if not self._observed(price):
            return False
        peak = max(self._peaks.get(sym, price), price)
        self._peaks[sym] = peak
        if price <= peak * (1 - STOP_DRAW_DOWN):
            self._blocked.add(sym)
            return True
        if d not in self._review or (d - position["entry_date"]).days < self.rules.hold_days:
            return False
        return bool(self.cache.rows[self._i][0][j])

    def decide(self, d, held):
        positions = sorted(held)
        if len(positions) >= self.n or self._halted or (
            d not in self._review and (self._cash is None or self._cash < self.rules.spare_cash_gate)
        ):
            return positions
        i = self.cache.day[d]
        _, market, ranked = self.cache.rows[i]
        if not market:
            return positions
        return positions + [name for name in ranked
                            if name not in held and name not in self._blocked
                            and i >= self.rebuy_after.get(name, -1)]


def settings(fee, limit):
    return Cfg(fee=fee, max_pos=RULES.max_slots, settlement_sessions=1,
               record_order_log=False, opening_limits=limit)


def score(curve, trades, audit):
    equity = curve.equity
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    cagr = (equity.iloc[-1] / PROTOCOL["starting_cad"]) ** (1 / years) - 1
    drawdown = (1 - equity / equity.cummax()).max()
    return {"end_CAD": float(equity.iloc[-1]), "CAGR": float(cagr), "max_drawdown": float(drawdown),
            "ratio": float(cagr / drawdown) if drawdown else None,
            "closed_positions": len(trades), "profit_exits": int(trades.why.eq("profit_full").sum()),
            "unresolved": len(audit["unresolved"])}


def exact_check(panel, cache, start, cases):
    for fee, mode, rule in cases:
        cfg = settings(fee, FILL_MODELS[mode])
        a, t, _ = run(panel, Permanent(panel, rule, RULES, {}), cfg, start, FINISH, actions=panel.actions)
        b, u, _ = run(panel, FastPermanent(panel, rule, cache), cfg, start, FINISH, actions=panel.actions)
        pd.testing.assert_frame_equal(a, b, check_exact=True)
        pd.testing.assert_frame_equal(t, u, check_exact=True)


def compare(panel, cache, start):
    rows = []
    for mode, opening_limit in FILL_MODELS.items():
        for fee in FEES:
            cfg = settings(fee, opening_limit)
            sims = {}
            for variant in ("A", "F"):
                strategy = FastPermanent(panel, variant, cache)
                curve, trades, audit = run(panel, strategy, cfg, start, FINISH, actions=panel.actions)
                sims[variant] = score(curve, trades, audit)
            a, f = sims["A"], sims["F"]
            rows.append({"start_month": start, "first_session": str(curve.index[0].date()), "end_date": FINISH,
                         "fee": fee, "fill_model": mode, **sims,
                         "passes_ratio_drawdown": a["ratio"] is not None and f["ratio"] is not None
                         and f["ratio"] > a["ratio"] and f["max_drawdown"] <= a["max_drawdown"]})
    return rows


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("--archive", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--shard", type=int, choices=(0, 1), required=True)
    args = ap.parse_args()
    output = args.out
    output.mkdir(parents=True, exist_ok=True)
    path = args.archive / "panel_CA.pkl"
    key = digest(path)
    expected = get_json(args.archive / "inputs_CA.json")["private_panel_sha256"]
    if key != expected:
        raise ValueError("The PR #85 panel hash changed")
    with path.open("rb") as source:
        panel = pickle.load(source)
    apply_mattr_alias(panel)
    apply_cash_events(panel)
    panel = set_view(panel, FINISH)
    cache = DailyCache(panel)
    parity = [
        ("2016-01-01", [(.003, "next_open", "A"), (.005, "opening_limit", "F")]),
        ("2018-01-01", [(fee, mode, rule) for fee in FEES for mode in FILL_MODELS for rule in ("A", "F")]),
        ("2021-12-01", [(.005, "next_open", "F"), (.003, "opening_limit", "A")]),
    ]
    parity_indexes = (0, 2) if args.shard == 0 else (1,)
    for i in parity_indexes:
        exact_check(panel, cache, *parity[i])
        print("Exact equity and trade parity", parity[i][0], len(parity[i][1]), flush=True)
    write_json(output / f"PARITY_{args.shard}.json", {"input_sha256": key,
               "checks": {parity[i][0]: len(parity[i][1]) for i in parity_indexes}})
    dates = pd.date_range(FIRST, LAST, freq="MS").strftime("%Y-%m-%d").tolist()
    if len(dates) != 72:
        raise ValueError("Expected exactly 72 monthly starts")
    for start in dates[args.shard::2]:
        target = output / f"{start}.json"
        if target.exists():
            old = get_json(target)
            if old["input_sha256"] != key or len(old["rows"]) != 4:
                raise ValueError(f"Invalid checkpoint {target.name}")
            continue
        since = monotonic()
        rows = compare(panel, cache, start)
        write_json(target, {"input_sha256": key, "rows": rows})
        print(start, f"{monotonic() - since:.1f}s", flush=True)


if __name__ == "__main__":
    main()
