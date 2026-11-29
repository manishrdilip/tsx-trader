"""Run the full frozen price-and-volume screen without the V2 fundamentals gate."""
import argparse
from collections import Counter
from itertools import product
import os
from pathlib import Path
from time import perf_counter

import exchange_calendars as xc
import numpy as np
import pandas as pd

from available_intraday_screen import (
    CAPITAL, CANDIDATES, END, EXITS, FAMILIES, FEE, FRICTION, PACK, SPLIT, START,
    check, digest, now, signal_arrays, simulate,
)
from daily_campaign import exclusive
from eodhd import atomic_json
from eodhd_intraday import STORAGE
from run_universe import read


VOLUME_RULES = (0, 4, 8)
LABELS = FAMILIES + tuple(FAMILIES[i] + "_volume_confirmed" for i in VOLUME_RULES)
GRID = CANDIDATES + list(product(range(len(FAMILIES), len(LABELS)), EXITS))


def plan(root, out):
    marker = read(root/"phase1_done.json")
    coverage_path = root/"data_coverage.json"
    universe_path = root/"config/universe.json"
    if (digest(coverage_path) != marker["counts"]["coverage_sha256"]
            or digest(universe_path) != marker["inputs_sha256"]["config/universe.json"]):
        raise ValueError("The completed acquisition plan or coverage evidence has changed")
    universe = read(universe_path)
    market_map = {"US":"US", "Crypto":"CC"}
    selected = {entry["symbol"]:market_map[entry["market"]] for entry in universe["daily"]
                if entry["market"] in market_map}
    if len(selected)!=marker["counts"]["intraday_target"]:
        raise ValueError("Acquisition and screen universe sizes differ")
    cohort={}
    for symbol,market in sorted(selected.items()):
        folder=root/STORAGE/f"market={market}"/f"symbol={symbol}"/"interval=5m"
        inputs=[]
        for file in sorted(folder.glob("*.json")):
            record=read(file)
            if record["status"]=="saved" and record["from_utc"]<END and record["until_utc_exclusive"]>START:
                inputs.append([file.with_suffix(".parquet").relative_to(root).as_posix(),record["sha256"]])
        cohort[symbol]={"market":market,"windows":inputs}
    frozen={"mode":"provisional_development","official_v2":False,"created_utc":now(),
            "code_sha256":digest(Path(__file__)),
            "baseline_code_sha256":digest(Path(__file__).with_name("available_intraday_screen.py")),
            "universe_sha256":digest(universe_path),"coverage_sha256":digest(coverage_path),
            "dates":[START,SPLIT,END],"cohort":cohort,"labels":LABELS,"grid":GRID,
            "execution":{"sleeve_usd":CAPITAL,"fee_per_fill":FEE,"friction_per_side":FRICTION,
                         "liquidity_cap":0.001,"signal_fill":"next bar open",
                         "volume_confirmation":"Complete eight prior bars and current positive volume at least 1.5x prior median.",
                         "minimum_complete_sessions_per_split":35,
                         "crypto_session":"00:00 to 24:00 UTC, flat by final 5-minute bar open."}}
    atomic_json(out/"plan.json",frozen)
    return frozen


def time_index(market):
    cal=xc.get_calendar("XNYS" if market=="US" else "24/7",start=START,end=END)
    resolution=5*60
    return pd.DataFrame(
        [(s.date().isoformat(),cal.session_open(s).timestamp(),cal.session_close(s).timestamp())
         for s in cal.sessions],columns=["session","opening","closing"]
    ).assign(expected=lambda rows:(rows.closing-rows.opening)//resolution).set_index("session")


def load_bars(root, windows, schedule):
    frames=[]
    for name,checksum in windows:
        path=root/name
        if digest(path)!=checksum:
            raise ValueError(f"Acquired Parquet checksum mismatch for {name}")
        frames.append(pd.read_parquet(path,columns=["session","timestamp",*PACK,"volume"]))
    if not frames:
        return None
    raw=pd.concat(frames,ignore_index=True).sort_values("timestamp")
    if raw.timestamp.duplicated().any():
        raise ValueError("Overlapping intraday windows")
    bars=raw[(raw.session>=START)&(raw.session<END)].join(schedule,on="session")
    epoch=bars.timestamp.dt.as_unit("s").astype("int64")
    regular=(epoch>=bars.opening)&(epoch<bars.closing)
    bars=bars.loc[regular].copy()
    aligned=((epoch.loc[regular]-bars.opening)%300==0)
    totals=bars.groupby("session").timestamp.transform("size")
    all_aligned=aligned.groupby(bars.session).transform("all")
    return bars.loc[totals.eq(bars.expected)&all_aligned].reset_index(drop=True)


def screen(root, source, schedules):
    bars=load_bars(root,source["windows"],schedules[source["market"]])
    if bars is None or bars.empty:
        return {"outcome":"excluded","reason":"No complete 5-minute sessions within the development fence"}
    counts=bars.groupby(bars.session>=SPLIT).session.nunique()
    if len(counts)!=2 or counts.min()<35:
        return {"outcome":"excluded","reason":"Fewer than 35 complete sessions per split",
                "train_sessions":int(counts.get(False,0)),"validation_sessions":int(counts.get(True,0))}
    signal,atr,cap=signal_arrays(bars)
    volume=bars.volume.where(bars.volume>0)
    prior=volume.groupby(bars.session).shift()
    typical=prior.groupby(bars.session).transform(lambda x:x.rolling(8).median())
    confirmed=volume.ge(typical*1.5).to_numpy()
    signal=np.column_stack((signal,signal[:,VOLUME_RULES]&confirmed[:,None]))
    prices=np.ascontiguousarray(bars[list(PACK)].to_numpy())
    endings=bars.session.ne(bars.session.shift(-1)).to_numpy()
    boundary=int(bars.session.searchsorted(SPLIT))
    scores=[list(simulate(prices,endings,signal[:,idx],atr,cap,*exit_,first,last))
            for idx,exit_ in GRID for first,last in ((0,boundary),(boundary,len(bars)))]
    return {"outcome":"scored","scores":scores,"train_sessions":int(counts[False]),
            "validation_sessions":int(counts[True])}


def summarize(cohort, results):
    result={}
    for name in ("US","CC","combined"):
        rows=[item["scores"] for sym,item in results.items()
              if item["outcome"]=="scored" and (name=="combined" or cohort[sym]["market"]==name)]
        if not rows:
            result[name]={"eligible":0,"replays":0,"candidates":[]}
            continue
        values=np.asarray(rows).reshape(len(rows),len(GRID),2,6)
        ranked=[]
        for i,(rule,exit_) in enumerate(GRID):
            row={"rule":LABELS[rule],"exit_atr_target_stop_max_hold":exit_}
            for j,phase in enumerate(("train","validation")):
                x=values[:,i,j,:]
                trades=int(x[:,2].sum())
                row[phase]={"net_return":float(x[:,0].mean()),"median_drawdown":float(np.median(x[:,1])),
                            "win_rate":float(x[:,5].sum()/trades) if trades else None,"trades":trades,
                            "profitable_symbols":int((x[:,0]>0).sum()),
                            "mean_hold_minutes":float(x[:,3].sum()*5/trades) if trades else None}
            ranked.append(row)
        ranked.sort(key=lambda x:(-x["train"]["net_return"],x["rule"],x["exit_atr_target_stop_max_hold"]))
        result[name]={"eligible":len(rows),"replays":len(rows)*len(GRID),"candidates":ranked}
    return result


def run(root,out):
    started=perf_counter()
    pin=out/"plan.json"
    frozen=read(pin) if pin.exists() else plan(root,out)
    if (frozen["code_sha256"]!=digest(Path(__file__)) or
            frozen["baseline_code_sha256"]!=digest(Path(__file__).with_name("available_intraday_screen.py"))):
        raise ValueError("Screen code does not match the frozen plan")
    fingerprint=digest(pin)
    cache=out/"checkpoints"
    cache.mkdir(exist_ok=True)
    outcomes={}
    for file in cache.glob("*.json"):
        row=read(file)
        if row["plan_sha256"]!=fingerprint or row["symbol"] not in frozen["cohort"]:
            raise ValueError("Unexpected checkpoint")
        outcomes[row["symbol"]]=row

    def publish(state,current=None,error=None):
        states=Counter(row["outcome"] for row in outcomes.values())
        atomic_json(out/"progress.json",
                    {"state":state,"phase":"provisional full-cohort 5m screen","pid":os.getpid(),
                     "checked":len(outcomes),"target":len(frozen["cohort"]),
                     "scored":states["scored"],"excluded":states["excluded"],"current":current,
                     "completed_symbol_candidate_replays":states["scored"]*len(GRID),
                     "official_v2_evaluations":0,"updated_utc":now(),"error":error})
    schedules={market:time_index(market) for market in ("US","CC")}
    publish("running")
    for symbol,source in frozen["cohort"].items():
        if symbol in outcomes:
            continue
        publish("running",symbol)
        try:
            check(root)
            result=screen(root,source,schedules)
        except Exception as error:
            publish("failed",symbol,f"{type(error).__name__}: {error}")
            raise
        row={**result,"plan_sha256":fingerprint,"symbol":symbol}
        atomic_json(cache/f"{symbol}.json",row)
        outcomes[symbol]=row
    report={"state":"complete","scope":"provisional_development","official_v2_evaluations":0,
            "checked":len(outcomes),"candidate_count":len(GRID),"plan_sha256":fingerprint,
            "markets":summarize(frozen["cohort"],outcomes),
            "excluded":{sym:item["reason"] for sym,item in outcomes.items() if item["outcome"]=="excluded"},
            "elapsed_seconds":perf_counter()-started,
            "limitations":["Historical development splits. No independent forward evidence.",
                           "Averaged equal USD sleeves with no competition for capital.",
                           "Crypto uses synthetic UTC day boundaries. Identical modeled costs to equities for comparison.",
                           "No benchmark or multiple-testing pass claim."] }
    atomic_json(out/"report.json",report)
    publish("complete")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    with exclusive(args.out/"worker.lock"):
        run(args.root,args.out)
