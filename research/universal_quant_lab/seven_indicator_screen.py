"""Replay every subset of the screenshot's seven indicator roles."""
import argparse
from collections import Counter
from itertools import product
import os
from pathlib import Path
from time import perf_counter

from numba import njit
import numpy as np
import pandas as pd

from amd_smc_screen import MIN_SESSIONS, load, schedule
from available_intraday_screen import CAPITAL, FEE, FRICTION, PACK, SPLIT, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from run_universe import read


ROLES = ("Bollinger Bands", "MACD", "RSI", "EMA200", "EMA50 stop", "EMA9", "EMA21")
BITS = (BB, MACD, RSI, LONG_TREND, STOP, FAST_TREND, ENTRY_EXIT) = tuple(1 << i for i in range(7))
PROFILES = (("recovery", 20, 2., 14, 12, 26, 9), ("trend", 20, 2., 14, 12, 26, 9),
            ("recovery", 12, 1.5, 7, 8, 21, 5), ("trend", 12, 1.5, 7, 8, 21, 5))
EXITS = ((1.5, 1., 15), (3., 1.5, 30), (5., 2., 60), (0., 2., 90))
MASKS = tuple(range(1, 128))
GRID = tuple(product(range(len(PROFILES)), MASKS, range(len(EXITS))))
assert {mask for _, mask, _ in GRID} == set(range(1, 128))
FIELDS = ("net", "drawdown", "closed_trades", "held_bars")


def features(bars, profile):
    mode, length, sigma, rsi_n, fast, slow, smooth = profile
    c, h, l = (bars[k] for k in ("close", "high", "low"))
    e = {n: c.ewm(span=n, min_periods=n, adjust=False).mean() for n in {9, 21, 50, 200, fast, slow}}
    macd = e[fast] - e[slow]
    line = macd.ewm(span=smooth, min_periods=smooth, adjust=False).mean()
    move = c.diff()
    up = move.clip(lower=0).ewm(alpha=1/rsi_n, min_periods=rsi_n, adjust=False).mean()
    down = (-move.clip(upper=0)).ewm(alpha=1/rsi_n, min_periods=rsi_n, adjust=False).mean()
    rsi = 100*up/(up+down).replace(0, np.nan)
    middle = c.rolling(length).mean()
    spread = sigma*c.rolling(length).std(ddof=0)
    lower, upper = middle-spread, middle+spread
    if mode == "recovery":
        bb = ((l < lower) & (c > lower)).rolling(12, min_periods=1).max().eq(1)
        rsi_ok = rsi.ge(30) & rsi.lt(70) & rsi.shift().rolling(12).min().lt(30)
        e21 = c.ge(e[21]) & (c.shift() <= e[21].shift()).rolling(12).max().eq(1)
    else:
        normalized = spread/middle
        bb = c.gt(middle) & c.le(upper) & normalized.gt(normalized.shift())
        rsi_ok = rsi.between(50, 70)
        e21 = c.ge(e[21]) & e[21].gt(e[21].shift())
    active = np.zeros(len(bars), np.uint8)
    for bit, condition in ((BB, bb), (MACD, macd.gt(line)), (RSI, rsi_ok),
                           (LONG_TREND, c.gt(e[200])), (FAST_TREND, c.gt(e[9]) & e[9].gt(e[9].shift())),
                           (ENTRY_EXIT, e21)):
        active |= condition.to_numpy(dtype=np.uint8)*bit
    prev = c.groupby(bars.session).shift()
    tr = pd.concat((h-l, (h-prev).abs(), (l-prev).abs()), axis=1).max(axis=1)
    atr = tr.rolling(14, min_periods=14).mean()
    cap = (c * bars.volume.where(bars.volume > 0)).rolling(8, min_periods=8).min()*.001
    reverse = ((c < e[21]).to_numpy(dtype=np.uint8)*ENTRY_EXIT
               | (macd < line).to_numpy(dtype=np.uint8)*MACD)
    return active, reverse, e[50].to_numpy(), atr.to_numpy(), cap.to_numpy()


@njit
def replay(prices, ends, opportunities, reverse, ema_stop, atr, cap, mask, target_r, stop_r, hold, first, last):
    cash = peak = CAPITAL
    drawdown = 0.
    trades = duration = 0
    cursor = np.searchsorted(opportunities, first)
    i = first
    while cursor < len(opportunities):
        signal = opportunities[cursor]
        i = signal+1
        if i >= last or i <= first:
            break
        entry = prices[i,0]
        budget = min(cash-FEE, cap[signal])
        if (ends[signal] or ends[i] or not np.isfinite(budget) or budget < 100
                or not np.isfinite(atr[signal]) or atr[signal] <= 0):
            cursor += 1
            continue
        quantity = np.floor(budget/(entry*(1+FRICTION)))
        initial_stop = entry-stop_r*atr[signal]
        average = ema_stop[signal]
        if quantity <= 0 or (mask & 16 and (not np.isfinite(average) or entry <= average)):
            cursor += 1
            continue
        cash -= quantity*entry*(1+FRICTION)+FEE
        target = entry+target_r*atr[signal] if target_r else np.inf
        filled = i
        while i < last:
            o,h,l,c = prices[i]
            floor = initial_stop
            if mask & 16:
                floor = max(floor,ema_stop[i-1])
            due = ends[i] or i == last-1 or i-filled >= hold or (reverse[i-1] & mask) != 0
            if due or o <= floor:
                execution = o
            elif l <= floor:
                execution = max(.01, floor)
            elif h >= target:
                execution = target
            else:
                execution = 0.
            mark = execution if execution else c
            equity = cash+quantity*mark*(1-FRICTION)-FEE
            peak = max(peak,equity)
            drawdown = max(drawdown,1-equity/peak)
            if execution:
                cash = equity
                duration += i-filled+1
                trades += 1
                break
            i += 1
        while cursor < len(opportunities) and opportunities[cursor] < i:
            cursor += 1
    return cash/CAPITAL-1, drawdown, trades, duration


def evaluate(root, job, days):
    bars = load(root, job, days)
    counts = bars.groupby(bars.session >= SPLIT).session.nunique()
    if len(counts) != 2 or counts.min() < MIN_SESSIONS:
        return None
    prices = np.ascontiguousarray(bars[list(PACK)].to_numpy(dtype=float))
    start = bars.session.ne(bars.session.shift()).to_numpy()
    ends = bars.session.ne(bars.session.shift(-1)).to_numpy()
    boundary = int(bars.session.searchsorted(SPLIT))
    step = int(job["interval"][:-1])
    rows = []
    for profile in PROFILES:
        active, reverse, ema_stop, atr, cap = features(bars, profile)
        for mask in MASKS:
            filters = mask & ~STOP
            selection = (active & filters) == filters
            reached = selection & (start | ~np.r_[False, selection[:-1]])
            times = np.flatnonzero(reached & ~ends)
            for target, stop, minutes in EXITS:
                for lo, hi in ((0, boundary), (boundary, len(bars))):
                    rows.append(replay(prices, ends, times, reverse, ema_stop, atr, cap,
                                       mask, target, stop, minutes//step, lo, hi))
    return np.asarray(rows)


def run(root, out):
    src = root/"results/amd-smc-v2/plan.json"
    pin = out/"plan.json"
    cache = out/"checkpoints"
    cache.mkdir(exist_ok=True)
    dependency = Path(__file__).with_name("amd_smc_screen.py")
    if not pin.exists():
        source = read(src)
        atomic_json(pin, {"created_utc": now(), "code_sha256": digest(Path(__file__)),
                          "loader_sha256": digest(dependency), "source_sha256": digest(src),
                          "dates": source["dates"], "execution": source["costs"], "jobs": source["jobs"],
                          "scope": "provisional long-only historical replay",
                          "roles": ROLES, "masks": MASKS, "profiles": PROFILES,
                          "exit_target_atr_stop_atr_max_minutes": EXITS,
                          "exit_details": "When included, EMA50 is a dynamic stop using the previous bar's value, EMA21 closes below the average and bearish MACD crossover state exit at next open. ATR stop takes precedence over intrabar target. Flat by session end.",
                          "entry_details": "Enter at next bar open when a selected subset first qualifies or is already qualified at session open. EMA50 only is one scheduled entry per session, contingent on entry above EMA50.",
                          "indicator_history": "Trend state carries across available complete sessions. Daily session open resets the signal transition and stops overnight positions.",
                          "limits": "Separate USD 5000 sleeves. Fixed modeled costs, no forward or multiple-testing pass."})
    plan = read(pin)
    if plan["code_sha256"] != digest(Path(__file__)) or plan["loader_sha256"] != digest(dependency):
        raise ValueError("Frozen backtest code changed")
    fingerprint = digest(pin)
    stats = Counter()
    traded = Counter()
    total = {}
    calendars = {}
    checked = 0
    started = perf_counter()

    def progress(state, current=None, error=None):
        atomic_json(out/"progress.json", {"state": state, "pid": os.getpid(), "current": current,
                    "checked": checked, "target": len(plan["jobs"]), "eligible_series": sum(stats.values()),
                    "completed_pairs": sum(stats.values())*len(GRID), "pairs_with_trades": sum(traded.values()),
                    "official_evaluations": 0, "elapsed_seconds": perf_counter()-started, "utc": now(), "error": error})

    def report(state):
        groups = {}
        for key, values in total.items():
            n = stats[key]
            values = values.reshape(len(GRID), 2, len(FIELDS))
            def record(i):
                profile, mask, ex = GRID[i]
                row = {"mask": mask, "roles": [name for name, bit in zip(ROLES, BITS) if mask & bit],
                       "profile": PROFILES[profile], "exit": EXITS[ex]}
                for name, x in zip(("train", "validation"), values[i]):
                    row[name] = {"net_return": float(x[0]/n), "mean_drawdown": float(x[1]/n),
                                 "trades": int(x[2])}
                return row
            order = np.argsort(-values[:,0,0], kind="stable")
            all_seven = [record(int(i)) for i in order if GRID[i][1] == 127]
            ranked = [record(int(i)) for i in order if values[i,0,2] > 0][:100]
            groups[key] = {"series": n, "masks_per_series": len(MASKS), "all_seven_training_ranked": all_seven,
                           "training_ranked": ranked, "positive_validation": int((values[:,1,0]>0).sum())}
        atomic_json(out/"report.json", {"state": state, "checked": checked, "target": len(plan["jobs"]),
                    "plan_sha256": fingerprint, "scope": plan["scope"], "official_evaluations": 0,
                    "subsets_per_series": len(MASKS), "rules_per_series": len(GRID),
                    "completed_pairs": sum(stats.values())*len(GRID), "pairs_with_trades": sum(traded.values()),
                    "groups": groups})

    progress("running")
    for job in plan["jobs"]:
        label = f"{job['symbol']}-{job['interval']}"
        file = cache/f"{label}.npz"
        key = f"{job['market']}/{job['interval']}"
        progress("checking_resources", label)
        try:
            if file.exists():
                with np.load(file, allow_pickle=False) as saved:
                    if str(saved["plan_hash"]) != fingerprint:
                        raise ValueError("Wrong checkpoint plan")
                    scores = saved["scores"]
            else:
                check(root)
                progress("running", label)
                if key not in calendars:
                    calendars[key] = schedule(job["interval"], job["market"])
                scores = evaluate(root, job, calendars[key])
                scores = np.empty((0,len(FIELDS))) if scores is None else scores
                temp = file.with_suffix(".tmp")
                with temp.open("wb") as handle:
                    np.savez_compressed(handle, scores=scores, plan_hash=fingerprint)
                temp.replace(file)
            if scores.size:
                if scores.shape != (2*len(GRID),len(FIELDS)):
                    raise ValueError("Wrong checkpoint shape")
                if key not in total:
                    total[key] = np.zeros_like(scores)
                total[key] += scores
                stats[key] += 1
                traded[key] += int((scores[:,2].reshape(-1,2).sum(axis=1)>0).sum())
            checked += 1
            if checked % 10 == 0:
                report("interim")
        except Exception as error:
            progress("failed", label, f"{type(error).__name__}: {error}")
            raise
    report("complete")
    progress("complete")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with exclusive(args.out/"worker.lock"):
        run(args.root, args.out)
