"""Traverse the seven-indicator settings grid using bounded, restartable batches."""
import argparse
from collections import Counter
from functools import lru_cache
from itertools import product
from math import gcd, prod
import os
from pathlib import Path
from time import perf_counter

import numpy as np
import pandas as pd

from amd_smc_screen import MIN_SESSIONS, load, schedule
from available_intraday_screen import PACK, SPLIT, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from run_universe import read
from seven_indicator_screen import BB, MACD, RSI, LONG_TREND, STOP, FAST_TREND, ENTRY_EXIT, ROLES, replay

DIMENSIONS = (
    tuple(product(("recovery", "trend"), (12, 20), (1.5, 2., 2.5))),
    tuple(product((8, 12), (21, 26), (5, 9))),
    tuple(product(("reclaim", "above"), range(5, 51), range(20, 81))),
    (200,), (50,), (9,), (21,),
)
EXIT_GRID = tuple(product((0., 1.5, 3., 5.), (1., 1.5, 2.), (15, 30, 60, 90)))
TOTALS = tuple(prod(len(dim) for i,dim in enumerate(DIMENSIONS) if mask & (1 << i))*len(EXIT_GRID)
               for mask in range(1,128))
assert sum(TOTALS) == (prod(1+len(x) for x in DIMENSIONS)-1)*len(EXIT_GRID)
PANEL = ("AAPL.US", "AMD.US", "NVDA.US")
MAX_BATCH = 1024


def stride(total):
    value = max(1, total*618033//1000000)
    while gcd(value,total) != 1:
        value += 1
    return value


STRIDES = tuple(stride(n) for n in TOTALS)


def decode(mask, offset):
    n = (offset * STRIDES[mask-1]) % TOTALS[mask-1]
    n, ex = divmod(n, len(EXIT_GRID))
    choices = []
    for i, dim in enumerate(DIMENSIONS):
        if mask & (1 << i):
            n, idx = divmod(n,len(dim))
            choices.append(dim[idx])
        else:
            choices.append(None)
    if n:
        raise ValueError("Candidate index overflow")
    return tuple(choices), EXIT_GRID[ex]


def batch(offsets, size):
    result = []
    updated = offsets.copy()
    # Advance the least-tested subsets first, so the richest masks never starve.
    while len(result) < size:
        available = [idx for idx,count in enumerate(updated) if count < TOTALS[idx]]
        if not available:
            break
        for i in sorted(available, key=lambda j: (updated[j],j))[:size-len(result)]:
            result.append((i+1,updated[i]))
            updated[i] += 1
    return result, updated


def evaluate(root, job, days, specs):
    bars = load(root,job,days)
    counts = bars.groupby(bars.session >= SPLIT).session.nunique()
    if len(counts) != 2 or counts.min() < MIN_SESSIONS:
        raise ValueError(f"Insufficient complete sessions for {job['symbol']} {job['interval']}")
    prices = np.ascontiguousarray(bars[list(PACK)].to_numpy(dtype=float))
    start = bars.session.ne(bars.session.shift()).to_numpy()
    ends = bars.session.ne(bars.session.shift(-1)).to_numpy()
    close = bars.close
    move = close.diff()
    boundary = int(bars.session.searchsorted(SPLIT))
    step = int(job["interval"][:-1])
    e = {p: close.ewm(span=p,adjust=False,min_periods=p).mean() for p in (8,9,12,21,26,50,200)}
    cross = {pair:e[pair[0]]-e[pair[1]] for pair in product((8,12),(21,26))}
    prev = close.groupby(bars.session).shift()
    atr = pd.concat((bars.high-bars.low,(bars.high-prev).abs(),(bars.low-prev).abs()),axis=1).max(axis=1).rolling(14).mean().to_numpy()
    cap = (close*bars.volume.where(bars.volume>0)).rolling(8).min().to_numpy()*.001
    ema50 = e[50].to_numpy()
    ema21_exit = (close < e[21]).to_numpy(dtype=np.uint8)*ENTRY_EXIT
    trend200 = (close > e[200]).to_numpy()
    trend9 = ((close > e[9]) & (e[9] > e[9].shift())).to_numpy()
    timing21 = (close >= e[21]).to_numpy()

    @lru_cache(maxsize=5)
    def oscillator(p):
        gain = move.clip(lower=0).ewm(alpha=1/p,adjust=False,min_periods=p).mean()
        loss = (-move.clip(upper=0)).ewm(alpha=1/p,adjust=False,min_periods=p).mean()
        value = 100*gain/(gain+loss).replace(0,np.nan)
        return value, value.shift().rolling(12).min()

    @lru_cache(maxsize=12)
    def bands(mode,p,sigma):
        mid = close.rolling(p).mean()
        width = close.rolling(p).std(ddof=0)*sigma
        if mode == "recovery":
            low = mid-width
            return ((bars.low < low) & (close > low)).rolling(12,min_periods=1).max().eq(1).to_numpy()
        ratio = width/mid
        return ((close>mid)&(close<=mid+width)&(ratio>ratio.shift())).to_numpy()

    @lru_cache(maxsize=8)
    def macd(fast,slow,signal):
        diff = cross[(fast,slow)]
        line = diff.ewm(span=signal,adjust=False,min_periods=signal).mean()
        return (diff>line).to_numpy(), (diff<line).to_numpy(dtype=np.uint8)*MACD

    scores = np.empty((len(specs),2,4))
    for j,(mask,(setting,exit_params)) in enumerate(specs):
        b,m,r,_,_,_,_ = setting
        signal = np.ones(len(bars),dtype=bool)
        reverse = ema21_exit.copy()
        if mask & BB:
            signal &= bands(*b)
        if mask & MACD:
            above, below = macd(*m)
            signal &= above
            reverse |= below
        if mask & RSI:
            mode,p,limit = r
            val,prev_min = oscillator(p)
            signal &= val.ge(limit).to_numpy()
            if mode == "reclaim":
                signal &= prev_min.lt(limit).to_numpy()
        if mask & LONG_TREND:
            signal &= trend200
        if mask & FAST_TREND:
            signal &= trend9
        if mask & ENTRY_EXIT:
            signal &= timing21
        signal &= (start | ~np.r_[False,signal[:-1]]) & ~ends
        times = np.flatnonzero(signal)
        target, stop_r, minutes = exit_params
        for side,(lo,hi) in enumerate(((0,boundary),(boundary,len(bars)))):
            scores[j,side] = replay(prices,ends,times,reverse,ema50,atr,cap,mask,target,stop_r,minutes//step,lo,hi)
    return scores


def execute(root,out,batch_limit):
    src = root/"results/seven-indicator-v1/plan.json"
    pins = out/"plan.json"
    files = [Path(__file__)] + [Path(__file__).with_name(a) for a in
               ("seven_indicator_screen.py","amd_smc_screen.py","available_intraday_screen.py")]
    hashes = {p.name:digest(p) for p in files}
    if not pins.exists():
        signed = read(src)
        jobs = [x for x in signed["jobs"] if x["symbol"] in PANEL and x["interval"] in {"1m","5m"}]
        atomic_json(pins, {"dependencies":hashes,"source_sha256":digest(src),"roles":ROLES,
                           "dimensions":DIMENSIONS,"exit_grid":EXIT_GRID,"subset_totals":TOTALS,
                           "strides":STRIDES,"jobs":jobs,"scope":"provisional fixed-panel setting sweep",
                           "dates":signed["dates"],"costs":signed["execution"],"batch_limit":batch_limit,
                           "note":"Independent settings with fixed EMA periods from the screenshot. Traversal is a bijection per mask."})
    plan = read(pins)
    if plan["dependencies"] != hashes:
        raise ValueError("Frozen implementation differs")
    fingerprint = digest(pins)
    ledger = out/"checkpoint.json"
    state = read(ledger) if ledger.exists() else {"plan_sha256":fingerprint,"offsets":[0]*127,"batches":0,
                "top100":[],"scored_with_trades":0,"completed":0,"train_net_sum":0.,"later_net_sum":0.}
    if state["plan_sha256"] != fingerprint or sum(state["offsets"]) != state["completed"]:
        raise ValueError("Invalid checkpoint")
    if not plan["jobs"]:
        raise ValueError("No frozen inputs for the fixed panel")
    calendars = {}
    limit = state["batches"] + batch_limit if batch_limit else 0
    started = perf_counter()
    def status(name,error=None):
        atomic_json(out/"progress.json", {"state":name,"pid":os.getpid(),"completed_candidates":state["completed"],
             "symbol_rule_replays":state["completed"]*len(plan["jobs"]),"grid_candidates":sum(TOTALS),
             "active_candidates":state["scored_with_trades"],"batches":state["batches"],"panel_series":len(plan["jobs"]),
             "official_evaluations":0,"seconds":perf_counter()-started,"updated_utc":now(),"error":error})
    while not limit or state["batches"] < limit:
        candidates, advanced = batch(state["offsets"],MAX_BATCH)
        if not candidates:
            status("complete")
            return
        specs = [(mask,decode(mask,offset)) for mask,offset in candidates]
        sums = np.zeros((len(specs),2,4))
        try:
            for job in plan["jobs"]:
                status("checking_resources")
                check(root)
                status("running")
                key = job["interval"]
                if key not in calendars:
                    calendars[key] = schedule(key,"US")
                sums += evaluate(root,job,calendars[key],specs)
        except Exception as error:
            status("failed",f"{type(error).__name__}: {error}")
            raise
        n = len(plan["jobs"])
        ranked = state["top100"] + [
            {"mask":mask,"offset":offset,"settings":specs[i][1],
             "training_net":float(x[0,0]/n),"training_trades":int(x[0,2]),
             "later_net":float(x[1,0]/n),"later_trades":int(x[1,2]),"later_mean_drawdown":float(x[1,1]/n)}
            for i,((mask,offset),x) in enumerate(zip(candidates,sums)) if x[0,2]>0]
        ranked.sort(key=lambda row:(-row["training_net"],row["mask"],row["offset"]))
        state.update(offsets=advanced,batches=state["batches"]+1,completed=sum(advanced),top100=ranked[:100],
                     scored_with_trades=state["scored_with_trades"]+int((sums[:,:,2].sum(axis=1)>0).sum()),
                     train_net_sum=state["train_net_sum"]+float(sums[:,0,0].sum()/n),
                     later_net_sum=state["later_net_sum"]+float(sums[:,1,0].sum()/n))
        atomic_json(ledger,state)
        verified=read(ledger)
        if verified["offsets"] != advanced or verified["plan_sha256"] != fingerprint:
            raise ValueError("Checkpoint verification failed")
        status("running")
    status("bounded_stage_complete")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("--batches",type=int,default=16)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    with exclusive(args.out/"worker.lock"):
        execute(args.root,args.out,args.batches)
