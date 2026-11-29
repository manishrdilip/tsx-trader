"""Run a checkpointed development replay of AMD and four price-action rules."""
import argparse
from collections import Counter
from itertools import combinations, product
import os
from pathlib import Path
from time import perf_counter

from numba import njit
import numpy as np
import pandas as pd

from available_intraday_screen import (
    CAPITAL, END, FEE, FRICTION, PACK, SPLIT, START, calendar, check, digest,
    now, simulate,
)
from daily_campaign import exclusive
from eodhd import atomic_json
from eodhd_intraday import STORAGE
from run_universe import read


CONCEPTS = ("AMD", "fair_value_gap", "liquidity_sweep", "break_of_structure", "order_block")
COMBOS = tuple(c for d in range(1, 4) for c in combinations(range(len(CONCEPTS)), d))
SETTINGS = ((15, 15, .0125), (30, 30, .02), (60, 60, .03))
EXITS = tuple(product((1.5, 3.), (1., 1.5), (15, 30, 60)))
GRID = tuple(product(range(len(SETTINGS)), range(len(COMBOS)), range(len(EXITS))))
COLUMNS = ("net", "drawdown", "trades", "held_bars", "dual_hits", "wins")
INTERVALS = ("1m", "5m")
MIN_SESSIONS = 35
PRIORITY = ("SPY.US", "QQQ.US", "AAPL.US", "AMD.US", "NVDA.US", "MSFT.US", "TSLA.US")


def freeze(root, out):
    universe_path = root / "config/universe.json"
    selected = {row["symbol"]: "US" if row["market"] == "US" else "CC"
                for row in read(universe_path)["daily"] if row["market"] in {"US", "Crypto"}}
    jobs = []
    for symbol in dict.fromkeys((*PRIORITY, *sorted(selected))):
        market = selected.get(symbol, "US")
        for interval in INTERVALS:
            folder = root / STORAGE / f"market={market}" / f"symbol={symbol}" / f"interval={interval}"
            windows = []
            for path in sorted(folder.glob("*.json")):
                audit = read(path)
                if audit["status"] == "saved" and audit["from_utc"] < END and audit["until_utc_exclusive"] > START:
                    windows.append([path.with_suffix(".parquet").relative_to(root).as_posix(), audit["sha256"]])
            if windows:
                jobs.append({"symbol": symbol, "market": market, "interval": interval, "windows": windows})
    plan = {
        "created_utc": now(), "scope": "provisional development", "official_v2_evaluations": 0,
        "code_sha256": digest(Path(__file__)),
        "execution_code_sha256": digest(Path(__file__).with_name("available_intraday_screen.py")),
        "universe_sha256": digest(universe_path), "dates": [START, SPLIT, END], "jobs": jobs,
        "definitions": {
            "AMD": "Narrow opening range; later low sweeps below and closes back inside; subsequent close crosses above its midpoint.",
            "fair_value_gap": "Bullish three-bar gap; later low reaches gap top and close reclaims it without closing through gap bottom.",
            "liquidity_sweep": "Low below the preceding rolling low, close back above it.",
            "break_of_structure": "Close above the preceding rolling high.",
            "order_block": "On a structure break, anchor to the most recent bearish candle in the preceding four bars; enter on a subsequent zone retest and close above the zone.",
            "combinations": "All selected confirmations must have occurred within five minutes and at least one occurs on the signal bar.",
        },
        "settings_range_minutes_lookback_minutes_max_width": SETTINGS,
        "exits_target_atr_stop_atr_max_minutes": EXITS, "combinations": COMBOS,
        "costs": {"cash_per_symbol": CAPITAL, "fraction_per_side": FRICTION, "fee_per_fill": FEE,
                  "prior_eight_bar_min_dollar_turnover_fraction": .001},
        "minimum_complete_sessions_per_split": MIN_SESSIONS,
        "rank": "Mean compounded sleeve net return in the training period, within timeframe and market.",
    }
    atomic_json(out / "plan.json", plan)
    return plan


def schedule(interval, market):
    if market == "US":
        return pd.DataFrame([(day, opening.timestamp(), closing.timestamp(), len(expected))
                             for day, (opening, closing, expected) in calendar(interval).items()],
                            columns=["session", "opening", "closing", "expected"]).set_index("session")
    idx = pd.date_range(START, END, inclusive="left", tz="UTC")
    seconds = idx.as_unit("s").asi8
    return pd.DataFrame({"opening": seconds, "closing": seconds + 86400,
                         "expected": 1440 // int(interval[:-1])}, index=idx.strftime("%Y-%m-%d"))


def load(root, job, days):
    columns = ["timestamp", "session", *PACK, "volume"]
    parts = []
    for name, checksum in job["windows"]:
        p = root / name
        if digest(p) != checksum:
            raise RuntimeError(f"Changed data input: {name}")
        parts.append(pd.read_parquet(p, columns=columns))
    bars = pd.concat(parts, ignore_index=True).sort_values("timestamp")
    bars = bars[(bars.session >= START) & (bars.session < END)].join(days, on="session")
    if bars.timestamp.duplicated().any():
        raise ValueError("Overlapping data windows")
    seconds = bars.timestamp.dt.as_unit("s").astype("int64")
    bars = bars[(seconds >= bars.opening) & (seconds < bars.closing)].copy()
    step = int(job["interval"][:-1]) * 60
    offsets = (seconds.loc[bars.index] - bars.opening) / step
    valid = offsets.mod(1).eq(0)
    valid &= bars[list(PACK)].gt(0).all(axis=1)
    valid &= bars.high.ge(bars[["open", "close", "low"]].max(axis=1))
    valid &= bars.low.le(bars[["open", "close"]].min(axis=1))
    counts = bars.groupby("session").timestamp.transform("size")
    return bars.loc[(counts == bars.expected) & valid.groupby(bars.session).transform("all")]


@njit
def features(prices, volumes, endings, opening, lookback, width, expiry):
    flags = np.zeros((len(prices), 5), np.bool_)
    atr = np.zeros(len(prices))
    cap = np.zeros(len(prices))
    start = 0
    range_high, range_low, sweep_at = 0., np.inf, -1
    gap_top, gap_bottom, gap_at = 0., 0., -1
    block_top, block_bottom, block_at = 0., 0., -1
    amd_used = False
    true_range = np.zeros(len(prices))
    for i in range(len(prices)):
        if i == 0 or endings[i-1]:
            start = i
            range_high, range_low, sweep_at = 0., np.inf, -1
            gap_at, block_at, amd_used = -1, -1, False
        o, h, l, c = prices[i]
        age = i-start
        prev_c = prices[i-1,3] if age else o
        true_range[i] = max(h-l, abs(h-prev_c), abs(l-prev_c))
        if age >= 7:
            total = 0.
            min_turnover = np.inf
            for k in range(i-7, i+1):
                total += true_range[k]
                v = volumes[k]
                min_turnover = min(min_turnover, v * prices[k,3] if np.isfinite(v) and v > 0 else 0.)
            atr[i] = total/8
            cap[i] = min_turnover*.001
        if age < opening:
            range_high, range_low = max(range_high, h), min(range_low, l)
        elif not amd_used and range_high-range_low <= prices[start,0]*width:
            mid = (range_high+range_low)*.5
            if sweep_at >= 0 and prev_c <= mid and c > mid:
                flags[i,0] = True
                amd_used = True
            elif l < range_low and range_low <= c < mid:
                sweep_at = i
        if gap_at >= 0:
            if c < gap_bottom or i-gap_at > expiry:
                gap_at = -1
            elif l <= gap_top and c > gap_top:
                flags[i,1] = True
                gap_at = -1
        if age >= 2 and l > prices[i-2,1]:
            gap_bottom, gap_top, gap_at = prices[i-2,1], l, i
        if block_at >= 0:
            if c < block_bottom or i-block_at > expiry:
                block_at = -1
            elif l <= block_top and c > block_top:
                flags[i,4] = True
                block_at = -1
        if age >= lookback:
            low, high = np.inf, 0.
            for k in range(i-lookback, i):
                low = min(low, prices[k,2])
                high = max(high, prices[k,1])
            flags[i,2] = l < low and c > low
            flags[i,3] = c > high
            if flags[i,3]:
                for k in range(i-1,max(start-1,i-5),-1):
                    if prices[k,3] < prices[k,0]:
                        block_top, block_bottom, block_at = prices[k,1], prices[k,2], i
                        break
    return flags, atr, cap


@njit
def confirmations(flags, endings, recent):
    active = np.zeros(len(flags), np.uint8)
    changed = np.zeros(len(flags), np.uint8)
    seen = np.full(5, -10000)
    for i in range(len(flags)):
        if i == 0 or endings[i-1]:
            seen[:] = -10000
        for k in range(5):
            if flags[i,k]:
                seen[k] = i
                changed[i] |= 1 << k
            if i-seen[k] <= recent:
                active[i] |= 1 << k
    return active, changed


def evaluate(root, job, days):
    bars = load(root, job, days)
    counts = bars.groupby(bars.session >= SPLIT).session.nunique()
    if len(counts) != 2 or counts.min() < MIN_SESSIONS:
        return None
    step = int(job["interval"][:-1])
    prices = np.ascontiguousarray(bars[list(PACK)].to_numpy(dtype=float))
    volumes = bars.volume.to_numpy(dtype=float)
    endings = bars.session.ne(bars.session.shift(-1)).to_numpy()
    boundary = int(bars.session.searchsorted(SPLIT))
    rows = []
    for opening, lookback, width in SETTINGS:
        flags, atr, cap = features(prices, volumes, endings, opening//step, lookback//step, width, 30//step)
        active, changed = confirmations(flags, endings, 5//step)
        for combo in COMBOS:
            mask = sum(1 << k for k in combo)
            signal = ((active & mask) == mask) & ((changed & mask) != 0)
            if not signal.any():
                rows.extend([(0., 0., 0, 0, 0, 0)] * (2 * len(EXITS)))
                continue
            for target, stop, hold in EXITS:
                for first, last in ((0, boundary), (boundary, len(bars))):
                    rows.append(simulate(prices, endings, signal, atr, cap, target, stop, hold//step, first, last))
    return pd.DataFrame(rows, columns=COLUMNS)


def run(root, out):
    start = perf_counter()
    plan_path = out / "plan.json"
    p = read(plan_path) if plan_path.exists() else freeze(root, out)
    if (p["code_sha256"] != digest(Path(__file__)) or
            p["execution_code_sha256"] != digest(Path(__file__).with_name("available_intraday_screen.py"))):
        raise ValueError("Code differs from frozen plan")
    pin = digest(plan_path)
    cache = out / "checkpoints"
    cache.mkdir(exist_ok=True)
    totals = {}
    stats = Counter()
    traded_stats = Counter()
    calendars = {}
    checked = 0

    def snapshot(state, job=None, error=None):
        elapsed = perf_counter()-start
        atomic_json(out / "progress.json", {"state": state, "pid": os.getpid(), "current": job,
                    "updated_utc": now(), "checked": checked, "target": len(p["jobs"]),
                    "eligible_series": sum(stats.values()), "completed_symbol_rule_pairs": len(GRID)*sum(stats.values()),
                    "pairs_with_trades": sum(traded_stats.values()), "official_v2_evaluations": 0,
                    "session_elapsed_seconds": elapsed, "error": error})

    def report():
        groups = {}
        for group, values in totals.items():
            n = stats[group]
            data = values.reshape(len(GRID), 2, len(COLUMNS)+1)
            rows = []
            for i, (setting, combo, exit_) in enumerate(GRID):
                row = {"rule": [CONCEPTS[k] for k in COMBOS[combo]],
                       "settings": SETTINGS[setting], "exit": EXITS[exit_]}
                for phase, x in zip(("training", "validation"), data[i]):
                    row[phase] = {"mean_net": float(x[0]/n), "mean_max_drawdown": float(x[1]/n),
                                  "closed_trades": int(x[2]), "profitable_sleeves": int(x[-1])}
                rows.append(row)
            rows.sort(key=lambda row: (-row["training"]["mean_net"], -row["training"]["closed_trades"]))
            traded = [row for row in rows if row["training"]["closed_trades"] > 0]
            groups["/".join(group)] = {"symbols": n, "positive_validation": sum(row["validation"]["mean_net"] > 0 for row in rows),
                                       "training_ranked_with_trades": traded[:100],
                                       "best_validation_by_family": {
                                           name: max((row for row in rows if row["rule"] == [name]), key=lambda row: row["validation"]["mean_net"])
                                           for name in CONCEPTS}}
        atomic_json(out / "report.json", {"plan_sha256": pin, "scope": p["scope"], "checked": checked,
                    "target": len(p["jobs"]), "official_v2_evaluations": 0,
                    "completed_symbol_rule_pairs": len(GRID)*sum(stats.values()),
                    "pairs_with_trades": sum(traded_stats.values()), "rules_per_series": len(GRID),
                    "groups": groups,
                    "limitations": ["Long only. One fixed-capital sleeve per market symbol; capital is not shared across symbols.",
                                    "Historical development splits. No independent forward or benchmark gate.",
                                    "Zero-trade pairs are evaluated and counted; active pairs are reported separately.",
                                    "Bars do not establish institutional intent. These are deterministic chart-rule interpretations."]})

    snapshot("running")
    for item in p["jobs"]:
        symbol, interval, market = (item[k] for k in ("symbol", "interval", "market"))
        label = f"{symbol}/{interval}"
        group = (market, interval)
        dst = cache / f"{symbol}-{interval}.parquet"
        meta = dst.with_suffix(".json")
        try:
            if meta.exists():
                prior = read(meta)
                if prior["plan_sha256"] != pin:
                    raise ValueError(f"Checkpoint plan differs: {label}")
                if prior["sha256"] is not None and digest(dst) != prior["sha256"]:
                    raise ValueError(f"Checkpoint content differs: {label}")
                scores = pd.read_parquet(dst) if prior["sha256"] is not None else None
            else:
                snapshot("checking_resources", label)
                check(root)
                snapshot("running", label)
                if group not in calendars:
                    calendars[group] = schedule(interval, market)
                scores = evaluate(root, item, calendars[group])
                checksum = None
                if scores is not None:
                    temporary = dst.with_suffix(".tmp")
                    scores.to_parquet(temporary, compression="zstd", index=False)
                    temporary.replace(dst)
                    checksum = digest(dst)
                atomic_json(meta, {"plan_sha256": pin, "sha256": checksum})
            if scores is not None:
                v = scores[COLUMNS[0]].to_numpy()
                values = np.column_stack((scores.to_numpy(), v > 0))
                if group not in totals:
                    totals[group] = np.zeros_like(values)
                totals[group] += values
                stats[group] += 1
                traded_stats[group] += int((scores.trades.to_numpy().reshape(-1,2).sum(axis=1)>0).sum())
            checked += 1
            if checked % 5 == 0:
                report()
        except Exception as error:
            snapshot("failed", label, f"{type(error).__name__}: {error}")
            raise
    report()
    snapshot("complete")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with exclusive(args.out / "worker.lock"):
        run(args.root, args.out)

