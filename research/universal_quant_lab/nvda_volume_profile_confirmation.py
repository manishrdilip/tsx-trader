"""Replay the frozen NVIDIA equity proxy on later archived intraday history."""
import argparse
from datetime import date, timedelta
from pathlib import Path
from time import sleep

import exchange_calendars as xc
import numpy as np
import pandas as pd

from amd_smc_screen import schedule
from available_intraday_screen import CAPITAL, PACK, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json, query
from eodhd_intraday import commit_window, day_epoch
from prior_day_fvg_cost_sweep import simulate
from run_universe import read
from volume_profile_breakout_proxy import candidates, evaluate


SYMBOL="NVDA.US"
WARM=date(2024,12,1)
FIRST="2025-01-01"
END=date(2026,11,28)
RATE=.0005
FEE=1.


def freeze(root,out):
    src=root/"results/bruni-volume-profile-proxy-v1"
    files=("volume_profile_breakout_proxy.py","amd_smc_screen.py","prior_day_fvg_cost_sweep.py",
           "available_intraday_screen.py","eodhd_intraday.py")
    hashes={p.name:digest(p) for p in [Path(__file__),*(Path(__file__).with_name(n) for n in files)]}
    pin=out/"plan.json"
    source=digest(src/"plan.json")
    if not pin.exists():
        atomic_json(pin,{"code":hashes,"source_plan_sha256":source,"created_utc":now(),"symbol":SYMBOL,
                   "rule":"no_volume_filter","currency":"USD","friction_per_side":RATE,"fee_per_fill":FEE,
                   "cash":CAPITAL,"warmup":str(WARM),"first_trade_date":FIRST,"cutoff_exclusive":str(END),
                   "evidence":"A separate later historical test of a stock picked after reviewing 2024. No claim of a live or independent paper result."})
    p=read(pin)
    if p["code"]!=hashes or p["source_plan_sha256"]!=source:
        raise ValueError("Frozen code or source plan changed")
    return src,xnys()


def xnys():
    cal=xc.get_calendar("XNYS",start=str(WARM),end=str(END))
    return pd.DataFrame([(d.date().isoformat(),cal.session_open(d).timestamp(),cal.session_close(d).timestamp())
                         for d in cal.sessions],columns=["session","opening","closing"]).set_index("session")


def acquire(root,out):
    current=WARM
    folder=out/"intraday"
    items=[]
    while current<END:
        following=min(current+timedelta(days=56),END)
        marker=folder/f"{current}_{following}.json"
        if not marker.exists():
            check(root)
            status, data=query("intraday/"+SYMBOL,interval="5m",
                               **{"from":day_epoch(current),"to":day_epoch(following)-1})
            if status!=200 or not isinstance(data,list):
                raise RuntimeError(f"NVDA intraday {current} through {following}: provider status {status}")
            commit_window(marker,SYMBOL,"5m","US",current,following,data)
            sleep(.15)
        record=read(marker)
        if record["status"]=="saved":
            p=marker.with_suffix(".parquet")
            if digest(p)!=record["sha256"]:
                raise ValueError("Later data checkpoint failed checksum")
            items.append(p)
        current=following
    return items


def complete_sessions(files,days):
    raw=pd.concat([pd.read_parquet(p) for p in files],ignore_index=True).sort_values("timestamp")
    if raw.timestamp.duplicated().any():
        raise ValueError("Overlapping later price windows")
    raw=raw.join(days,on="session")
    sec=raw.timestamp.dt.as_unit("s").astype("int64")
    b=raw.loc[(sec>=raw.opening)&(sec<raw.closing)].copy()
    aligned=((sec.loc[b.index]-b.opening)%300).eq(0)
    group=b.groupby("session")
    expected=(b.closing-b.opening)//300
    valid=group.timestamp.transform("size").eq(expected)&aligned.groupby(b.session).transform("all")
    return b.loc[valid].reset_index(drop=True)


def replay(root,out):
    source,days=freeze(root,out)
    expected=read(source/(SYMBOL+".json"))["rows"][0]
    original=next(j for j in read(source/"plan.json")["jobs"] if j["symbol"]==SYMBOL)
    check(root)
    if evaluate(root,original,schedule("5m","US"))[0]!=expected:
        raise ValueError("Did not reproduce the NVIDIA result on the original input")
    files=acquire(root,out)
    if not files:
        raise ValueError("Provider supplied no later intraday bars")
    bars=complete_sessions(files,days)
    if bars.empty:
        raise ValueError("No complete later sessions")
    candles,masks=candidates(bars,days)
    resolution=bars.timestamp.searchsorted(candles.terminal.to_numpy())+1
    valid=(resolution<len(bars))&masks[0].to_numpy()
    stops=np.full(len(bars),np.nan)
    stops[resolution[valid]]=candles.low.to_numpy()[valid]
    ends=bars.session.ne(bars.session.shift(-1)).to_numpy()
    tape=np.ascontiguousarray(bars[list(PACK)].to_numpy(dtype=float))
    cap=((bars.close*bars.volume.where(bars.volume>0)).rolling(8).min().fillna(0)*.001).shift(fill_value=0).to_numpy()
    first=int(bars.session.searchsorted(FIRST))
    no_target=np.zeros(len(bars))
    later=bars.iloc[first:]
    if later.empty:
        raise ValueError("No eligible trading sessions after the proposed start")
    months=[]
    previous=CAPITAL
    previous_trades=0
    for month,group in later.groupby(later.session.str[:7],sort=True):
        net,dd,trades,wins,_=simulate(tape,no_target,ends,cap,stops,False,first,int(group.index[-1])+1,RATE,FEE)
        cash=CAPITAL*(1+net)
        months.append({"month":month,"net_usd":cash-previous,"net_pct":cash/previous-1,
                       "ending_usd":cash,"closed_trades":trades-previous_trades})
        previous,previous_trades=cash,trades
    first_price=float(later.open.iloc[0])
    end_price=float(later.close.iloc[-1])
    shares=np.floor((CAPITAL-FEE)/(first_price*(1+RATE)))
    passive=(CAPITAL-shares*first_price*(1+RATE)-FEE+shares*end_price*(1-RATE)-FEE)/CAPITAL-1
    covered=list(dict.fromkeys(later.session))
    missing=sorted(set(days.loc[FIRST:].index)-set(covered))
    data={"status":"complete","scope":"later historical confirmation","plan_sha256":digest(out/"plan.json"),
          "original_reproduced":True,"original_result":expected,"eligible_sessions":len(covered),
          "missing_sessions":missing,"dates":[covered[0],covered[-1]],"starting_usd":CAPITAL,
          "ending_usd":previous,"net_usd":previous-CAPITAL,"net_return":net,"max_drawdown":dd,
          "closed_trades":trades,"wins_after_costs":wins,"passive_nvda_price_only_return":passive,
          "months":months,"official_evaluations":0,"source_files":len(files),
          "limits":"Frozen equity proxy. Monthly figures use the same continuously compounded account. Passive comparison excludes dividends. Data predates today's registration and does not qualify as an independent live trial."}
    atomic_json(out/"report.json",data)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    a=parser.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    with exclusive(a.out/"worker.lock"):
        try:
            replay(a.root,a.out)
        except Exception as error:
            atomic_json(a.out/"failed.json",{"error":f"{type(error).__name__}: {error}","utc":now()})
            raise
