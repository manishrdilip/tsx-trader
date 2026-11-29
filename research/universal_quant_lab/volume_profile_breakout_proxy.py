"""Test a long-only equity proxy of Bruni's public value-area setup."""
import argparse
from itertools import product
from pathlib import Path

import numpy as np
import pandas as pd

from amd_smc_screen import load, schedule
from available_intraday_screen import PACK, SPLIT, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from prior_day_fvg_cost_sweep import simulate
from run_universe import read


PANEL = {"AAPL.US","AMD.US","NVDA.US","MSFT.US","TSLA.US","JPM.US"}
MODES=("no_volume_filter","either_low_or_falling","low_and_falling")
COSTS=(.0005,.003)


def profile(trades):
    lo, hi=trades.low.min(),trades.high.max()
    volume=trades.volume.to_numpy(dtype=float)
    if not hi>lo or not np.isfinite(volume).all() or (volume<=0).any():
        return (np.nan,np.nan,np.nan)
    edges=np.linspace(lo,hi,25)
    midpoint=(trades.high+trades.low+trades.close)/3
    hist,_=np.histogram(midpoint,bins=edges,weights=volume)
    peak=int(hist.argmax())
    low=high=peak
    captured=hist[peak]
    while captured<.70*hist.sum():
        left=hist[low-1] if low>0 else -1
        right=hist[high+1] if high<23 else -1
        if left>=right:
            low-=1
            captured+=left
        else:
            high+=1
            captured+=right
    return float(edges[low]),float(edges[high+1]),float((edges[peak]+edges[peak+1])/2)


def candidates(bars,days):
    prior=pd.DataFrame({d:profile(g) for d,g in bars.groupby("session")}).T.reindex(days.index)
    prior.columns=["val","vah","poc"]
    group=bars.groupby("session")
    bars=bars.assign(bucket=group.cumcount()//3)
    b=bars.groupby(["session","bucket"]).agg(
        open=("open","first"),high=("high","max"),low=("low","min"),close=("close","last"),
        volume=("volume",lambda v:v.sum(min_count=3) if v.gt(0).all() else np.nan),
        terminal=("timestamp","last"))
    section=b.groupby(level=0)
    session=b.index.get_level_values(0)
    prior_hi=prior.vah.shift().reindex(session).to_numpy()
    prior_lo=prior.val.shift().reindex(session).to_numpy()
    rising_poc=prior.poc.shift().gt(prior.poc.shift(2)).reindex(session).to_numpy()
    in_value=(b.low<=prior_hi)&(b.high>=prior_lo)
    touched=in_value.groupby(level=0).cummax().groupby(level=0).shift(fill_value=False)
    reached=(b.close>prior_hi)&(b.close>section.high.shift())&(b.close>b.open)
    base=touched & reached & rising_poc & b.volume.notna()
    low_effort=b.volume<b.volume.ewm(span=20,min_periods=20,adjust=False).mean().shift()
    falling=b.volume<section.volume.shift()
    return b,(base,base&(low_effort|falling),base&low_effort&falling)


def evaluate(root,job,days):
    bars=load(root,job,days).reset_index(drop=True)
    b,masks=candidates(bars,days)
    resolution=bars.timestamp.searchsorted(b.terminal.to_numpy())+1
    ends=bars.session.ne(bars.session.shift(-1)).to_numpy()
    tape=np.ascontiguousarray(bars[list(PACK)].to_numpy(dtype=float))
    cap=((bars.close*bars.volume.where(bars.volume>0)).rolling(8).min().fillna(0)*.001).shift(fill_value=0).to_numpy()
    boundary=int(bars.session.searchsorted(SPLIT))
    target=np.zeros(len(tape))
    rows=[]
    for cond,mask in zip(MODES,masks):
        valid=(resolution<len(tape))&mask.to_numpy()
        stop_prices=np.full(len(tape),np.nan)
        stop_prices[resolution[valid]]=b.low.to_numpy()[valid]
        for rate in COSTS:
            record={"entry_variant":cond,"cost_bps_per_side":rate*10000}
            for phase,x,y in (("train",0,boundary),("later",boundary,len(tape))):
                net,dd,trades,wins,_=simulate(tape,target,ends,cap,stop_prices,False,x,y,rate,1.)
                record[phase]={"net":net,"max_drawdown":dd,"trades":trades,"wins":wins}
            rows.append(record)
    return rows


def run(root,out):
    source=root/"results/prior-day-fvg-cohort-v1/plan.json"
    src=read(source)
    pin=out/"plan.json"
    paths=[Path(__file__),*(Path(__file__).with_name(n) for n in
           ("amd_smc_screen.py","prior_day_fvg_cost_sweep.py","available_intraday_screen.py"))]
    hashes={p.name:digest(p) for p in paths}
    if not pin.exists():
        atomic_json(pin,{"created_utc":now(),"code":hashes,"source_sha256":digest(source),
                "scope":"U.S. equity proxy; not a replication of Bruni's contest trades",
                "jobs":[j for j in src["jobs"] if j["symbol"] in PANEL],"dates":src["dates"],
                "entry":"Approximate prior-session 70% value area and point of control with 24 bins of 5m volume at typical price. Prior point of control above that of two sessions ago. Wait for re-entry into previous range then a bullish 15m close above prior value-area high and previous 15m candle high. Fill next 5m open.",
                "exit":"Stop below trigger low; target twice initial price risk; flat by final 5m open. 1% modeled risk budget and $5,000 sleeves.",
                "volume_variants":MODES,"cost_rates":COSTS,"fee":1,
                "limits":"No futures, FX, calibrated news filter, continuation entries, or dynamic sizing. No independent forward data."})
    plan=read(pin)
    if plan["code"]!=hashes:
        raise ValueError("Frozen replay code differs")
    data=[]
    fingerprint=digest(pin)
    days=schedule("5m","US")
    for job in plan["jobs"]:
        check(root)
        f=out/(job["symbol"]+".json")
        if not f.exists():
            atomic_json(f,{"symbol":job["symbol"],"plan_sha256":fingerprint,"rows":evaluate(root,job,days)})
        d=read(f)
        if d["plan_sha256"]!=fingerprint:
            raise ValueError("Checkpoint scope differs")
        data.append(d)
    summary=[]
    for (mode,cost),rows in zip(product(MODES,COSTS),zip(*(d["rows"] for d in data))):
        entry={"mode":mode,"cost_bps_per_side":cost*10000}
        for phase in ("train","later"):
            entry[phase]={"mean_net":float(np.mean([x[phase]["net"] for x in rows])),
                          "mean_drawdown":float(np.mean([x[phase]["max_drawdown"] for x in rows])),
                          "trades":sum(x[phase]["trades"] for x in rows),
                          "profitable_symbols":sum(x[phase]["net"]>0 for x in rows)}
        summary.append(entry)
    atomic_json(out/"report.json",{"state":"complete","plan_sha256":fingerprint,"scope":plan["scope"],
                "symbols":[d["symbol"] for d in data],"replays":len(summary)*len(data),"summary":summary,
                "dates":plan["dates"],"official_evaluations":0})


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    with exclusive(a.out/"worker.lock"):
        run(a.root,a.out)
