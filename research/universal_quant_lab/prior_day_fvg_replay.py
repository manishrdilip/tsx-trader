"""Replay a prior-session sweep, 15-minute break and bullish gap retest."""
import argparse
from itertools import product
from pathlib import Path

from numba import njit
import numpy as np
import pandas as pd

from amd_smc_screen import MIN_SESSIONS, load, schedule
from available_intraday_screen import CAPITAL, FEE, FRICTION, PACK, SPLIT, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from run_universe import read


PANEL=("SPY.US","QQQ.US","AAPL.US","AMD.US","NVDA.US","MSFT.US","TSLA.US","JPM.US")
GRID=tuple(product((4,8),("sweep","gap"),("2R","prior_high")))


@njit
def sequence(price,ends,prev_low,lookback):
    signals=np.full((len(price),2),np.nan)
    start=0
    sweep=-1
    broken=-1
    sweep_bottom=0.
    level=0.
    lower=upper=np.nan
    for i in range(len(price)):
        if i==0 or ends[i-1]:
            start=i
            sweep=broken=-1
            lower=upper=np.nan
        age=i-start
        if age<lookback or not np.isfinite(prev_low[i]):
            continue
        _,h,l,c=price[i]
        if sweep<0 and l<prev_low[i] and c>prev_low[i]:
            sweep=i
            sweep_bottom=l
            level=np.max(price[i-lookback:i,1])
            continue
        if sweep<0:
            continue
        if l<sweep_bottom:
            sweep=broken=-1
            lower=upper=np.nan
            continue
        if broken<0:
            if c<=level:
                continue
            broken=i
        if np.isfinite(upper):
            if c<lower:
                lower=upper=np.nan
            elif l<=upper and c>upper:
                signals[i,0]=sweep_bottom
                signals[i,1]=lower
                sweep=broken=-1
                lower=upper=np.nan
                continue
        if not np.isfinite(upper) and l>price[i-2,1]:
            lower=price[i-2,1]
            upper=l
    return signals


@njit
def replay(tape, mask, session_end, cap, low_buffer, stops, cap_target, first,last):
    cash=peak=CAPITAL
    dd=0.
    shares=0.
    risk_target=floor=0.
    trades=wins=0
    saved=CAPITAL
    for i in range(first,last):
        o,h,l,c=tape[i]
        if shares==0 and i>first and not session_end[i-1] and not session_end[i]:
            floor=stops[i]-low_buffer
            risk=o-floor
            if np.isfinite(risk) and risk>0:
                risk_target=cap_target[i] if mask else o+2*risk
                if risk_target>o:
                    risk_per_share=o*(1+FRICTION)-floor*(1-FRICTION)
                    size=np.floor(min((cash-FEE)/(o*(1+FRICTION)),cap[i]/(o*(1+FRICTION)),
                                      (.01*cash-2*FEE)/risk_per_share))
                    if size>=1:
                        saved=cash
                        shares=size
                        cash-=shares*o*(1+FRICTION)+FEE
        execution=0.
        if shares>0:
            if i==last-1 or session_end[i] or o<=floor:
                execution=o
            elif l<=floor:
                execution=max(.01,floor)
            elif h>=risk_target:
                execution=risk_target
            if execution>0:
                cash+=shares*execution*(1-FRICTION)-FEE
                shares=0.
                trades+=1
                wins+=int(cash>saved)
        net=cash if shares==0 else cash+shares*c*(1-FRICTION)-FEE
        peak=max(peak,net)
        dd=max(dd,1-net/peak)
    return cash/CAPITAL-1,dd,trades,wins


def evaluate(root,job):
    days=schedule("5m","US")
    bars=load(root,job,days).reset_index(drop=True)
    counts=bars.groupby(bars.session>=SPLIT).session.nunique()
    if len(counts)!=2 or counts.min()<MIN_SESSIONS:
        return None
    groups=bars.groupby("session")
    daily=groups.agg(low=("low","min"),high=("high","max")).reindex(days.index).shift()
    previous=bars.join(daily.rename(columns={"high":"prior_high","low":"prior_low"}),on="session")
    bars["bucket"]=groups.cumcount()//3
    b=bars.groupby(["session","bucket"],sort=True).agg(
                open=("open","first"),high=("high","max"),low=("low","min"),close=("close","last"),
                last=("timestamp","last"))
    sessions=b.index.get_level_values(0)
    lows=daily.low.reindex(sessions).to_numpy()
    ends=np.r_[sessions[1:]!=sessions[:-1],True]
    ninety=bars.session.ne(bars.session.shift(-1)).to_numpy()
    tape=np.ascontiguousarray(bars[list(PACK)].to_numpy(dtype=float))
    cap=((bars.close*bars.volume.where(bars.volume>0)).rolling(8).min().fillna(0)*.001).shift(fill_value=0).to_numpy()
    limit=previous.prior_high.to_numpy()
    resolution=b["last"].to_numpy()
    loc=bars.timestamp.searchsorted(resolution)+1
    out=[]
    for lookback in (4,8):
        signals=sequence(b[list(PACK)].to_numpy(dtype=float),ends,lows,lookback)
        for col,which in enumerate(("sweep","gap")):
            armed=np.full(len(tape),np.nan)
            feasible=(loc<len(tape))&~ends&np.isfinite(signals[:,col])
            armed[loc[feasible]]=signals[feasible,col]
            boundary=int(bars.session.searchsorted(SPLIT))
            for target in ("2R","prior_high"):
                row={"lookback_15m_bars":lookback,"stop":which,"target":target,
                     "signal_count":int(feasible.sum())}
                for name,a,z in (("training",0,boundary),("later",boundary,len(tape))):
                    net,dd,trades,wins=replay(tape,target=="prior_high",ninety,cap,.01,armed,limit,a,z)
                    row[name]={"net":net,"drawdown":dd,"trades":trades,"wins":wins}
                out.append(row)
    return out


def run(root,out):
    src=root/"results/amd-smc-v2/plan.json"
    path=out/"plan.json"
    dependency=Path(__file__).with_name("amd_smc_screen.py")
    if not path.exists():
        jobs=[j for j in read(src)["jobs"] if j["symbol"] in PANEL and j["market"]=="US" and j["interval"]=="5m"]
        atomic_json(path,{"source_sha256":digest(src),"code_sha256":digest(Path(__file__)),
                          "loader_sha256":digest(dependency),"jobs":jobs,"grid":GRID,
                          "definitions":["Treat the 1D candle in the screenshot as the previous complete regular session.",
                                         "Require sweep and reclaim of its low, later 15m close over a pre-sweep high, then first bullish gap retest after the break.",
                                         "Enter at the next 5m open; stop 1 cent below the sweep low or gap; 2R or prior high; flat by session end.",
                                         "Risk up to 1% of cash per trade at the stop before gap risk. Fixed 30bps plus $1 per side."]})
    p=read(path)
    if p["code_sha256"]!=digest(Path(__file__)) or p["loader_sha256"]!=digest(dependency):
        raise ValueError("Frozen code changed")
    pin=digest(path)
    results=[]
    for j in p["jobs"]:
        check(root)
        file=out/(j["symbol"]+".json")
        if not file.exists():
            atomic_json(file,{"symbol":j["symbol"],"plan_sha256":pin,"rows":evaluate(root,j)})
        one=read(file)
        if one["plan_sha256"]!=pin:
            raise ValueError("Checkpoint scope differs")
        if one["rows"] is not None:
            results.append(one)
    summary=[]
    for variants in zip(*(x["rows"] for x in results)):
        lead=variants[0]
        row={k:lead[k] for k in ("lookback_15m_bars","stop","target")}
        for phase in ("training","later"):
            row[phase]={"mean_net":float(np.mean([x[phase]["net"] for x in variants])),
                        "mean_drawdown":float(np.mean([x[phase]["drawdown"] for x in variants])),
                        "trades":sum(x[phase]["trades"] for x in variants),
                        "profitable_symbols":sum(x[phase]["net"]>0 for x in variants)}
        summary.append(row)
    summary.sort(key=lambda x:-x["training"]["mean_net"])
    atomic_json(out/"report.json",{"state":"complete","scope":"provisional historical development",
                "summary":summary,"tested_symbols":[x["symbol"] for x in results],"plan_sha256":pin,
                "symbol_rule_replays":len(results)*len(GRID),"official_evaluations":0,"utc":now()})


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    with exclusive(a.out/"worker.lock"):
        run(a.root,a.out)
