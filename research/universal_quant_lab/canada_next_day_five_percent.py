"""Screen next-session five-percent movements over the historical Canadian universe."""
import argparse
from pathlib import Path
from time import perf_counter

import exchange_calendars as xc
import numpy as np
import pandas as pd

from available_intraday_screen import check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from run_universe import read

START,SPLIT,END="2023-01-01","2024-01-01","2024-11-27"
CAPITAL,FEE,COST=5000.,1.,.003
PROFILES=("historical_frequency","volatility","momentum","reversal","volume_breakout","high_volume_exhaustion")
SCOPES=("broad","tsx_tradeable","tsxv_tradeable")
SIDES=("up","down")
SCHEDULES=((1,3),(0,2,4))
QUANTILES=(0.,.5,.75,.9)
PAYLOAD=("open","high","low","close","dollar_turnover","next_day_volume")


def setup(root,out):
    cfg=root/"config/universe.json"
    source=root/"results/chart-precursor-full-v1/plan.json"
    file=out/"plan.json"
    if not file.exists():
        settings=read(source)
        markets={e["symbol"]:e["market"] for e in read(cfg)["daily"]}
        panel={k:{"market":markets[k],"source":v["adjusted_daily"]}
               for k,v in settings["symbols"].items()
               if markets.get(k) in {"TSX","TSXV"} and "adjusted_daily" in v}
        atomic_json(file,{"source_sha256":digest(source),"config_sha256":digest(cfg),
                         "code_sha256":digest(Path(__file__)), "panel":panel,"dates":[START,SPLIT,END],
                         "profiles":PROFILES,"scopes":SCOPES,"sides":SIDES,"schedules":SCHEDULES,
                         "threshold_quantiles_trained_on_2023":QUANTILES,
                         "costs":{"initial_cad":CAPITAL,"fee_per_side":FEE,"friction_per_side":COST,
                                  "entry_max_fraction_recent_dollar_volume":.0005},
                         "target_move":.05,"stop":.02,"same_bar_ordering":"stop first",
                         "limits":["One symbol selected per qualifying day with a cash account. Next-open entry.",
                                   "Top selection uses only preceding completed bars. A missing or zero-volume next bar yields no fill and does not count as a hit.",
                                   "Downward moves are counted without simulated short proceeds or borrow.",
                                   "These are development periods, not independent forward observations."]})
    p=read(file)
    if p["code_sha256"]!=digest(Path(__file__)):
        raise ValueError("Frozen screen differs")
    return p,digest(file)


def examine(entry,dates):
    folder=Path(entry["source"][1]).parent.parent
    files=[p for year in (2022,2023,2024) if (p:=folder/f"year={year}"/"bars.parquet").exists()]
    if not files:
        return None
    tape=pd.read_parquet(files,columns=["session","open","high","low","close","adjusted_close","volume"])
    if tape.session.duplicated().any():
        return None
    b=tape.set_index("session").reindex(dates)
    o,h,l,c,a,v=(b[name] for name in ("open","high","low","close","adjusted_close","volume"))
    turnover=(v*c).rolling(20).mean()
    change=a.pct_change(fill_method=None)
    vol=change.rolling(20).std()
    activity=(v/v.rolling(20).median().shift()).clip(.2,8).map(np.log)
    trend=(a/a.shift(5)-1).clip(-.5,.5)
    location=((c-l)/(h-l).replace(0,np.nan)-.5).fillna(0)
    cutoff=((c>=1)&v.gt(0)&turnover.ge(100000)).to_numpy()[1:-1]
    tradable=((c>=5)&v.gt(0)&turnover.ge(1000000)).to_numpy()[1:-1]
    if not cutoff.any():
        return None
    payload=np.column_stack((o.to_numpy()[2:],h.to_numpy()[2:],l.to_numpy()[2:],
                             c.to_numpy()[2:],turnover.to_numpy()[1:-1],v.to_numpy()[2:]))
    packed=[]
    for direction,extreme in ((1,h),(-1,l)):
        span=direction*(extreme/o-1)
        known=(o>0)&extreme.notna()&v.gt(0)
        historical=(span.ge(.05).where(known)).rolling(20).mean()
        lift=(direction*change).clip(-.25,.25)
        inputs=(historical,vol, direction*trend+.35*vol,
              -lift+.5*vol, lift+.08*activity+.025*direction*location,
              -lift+.08*activity+.025*direction*location)
        packed.append(np.stack([s.to_numpy()[1:-1] for s in inputs]))
    return packed,cutoff,tradable,payload


def report(out,plan,days,tops,payload,selected,n_checked,final,elapsed):
    samples=[]
    dates=np.asarray(days)
    train=dates<SPLIT
    later=~train
    weekday=np.asarray(pd.to_datetime(days).weekday)
    o,h,l,c,capacity,volume=np.moveaxis(payload,-1,0)
    valid=np.isfinite(payload).all(axis=-1)&(o>0)&(l>0)&(h>=l)&(volume>0)
    up=(h>=o*1.05)&(l>o*.98)
    down=(l<=o*.95)&(h<o*1.02)
    outcomes=(up,down)
    for scope in range(len(SCOPES)):
        for side in range(len(SIDES)):
            for rule in range(len(PROFILES)):
                key=(scope,side,rule)
                source=tops[key]
                for q in QUANTILES:
                    sample=source[train&np.isfinite(source)]
                    if len(sample)==0:
                        continue
                    limit=np.quantile(sample,q) if q else -np.inf
                    for sched in SCHEDULES:
                        enabled=np.isin(weekday,sched)&np.isfinite(source)&(source>=limit)
                        row={"scope":SCOPES[scope],"direction":SIDES[side],"profile":PROFILES[rule],
                             "threshold_train_quantile":q,"weekdays_mon0":sched}
                        for phase,period in (("training",train),("later",later)):
                            selected_days=enabled&period
                            usable=selected_days&valid[key]
                            win=int((outcomes[side][key]&usable).sum())
                            row[phase]={"alerts":int(selected_days.sum()),"with_bars":int(usable.sum()),
                                        "five_percent_before_adverse":win,
                                        "hit_rate":win/int(selected_days.sum()) if selected_days.any() else None}
                            if side==0:
                                cash=peak=CAPITAL
                                dd=0.
                                fills=0
                                for j in np.flatnonzero(usable):
                                    entry=o[key+(j,)]
                                    qty=np.floor(min(cash-FEE,.0005*capacity[key+(j,)])/(entry*(1+COST)))
                                    if qty<1:
                                        continue
                                    stopped=l[key+(j,)]<=entry*.98
                                    hit=h[key+(j,)]>=entry*1.05
                                    exit_price=entry*.98 if stopped else entry*1.05 if hit else c[key+(j,)]
                                    cash+=qty*(exit_price*(1-COST)-entry*(1+COST))-2*FEE
                                    peak=max(peak,cash)
                                    dd=max(dd,1-cash/peak)
                                    fills+=1
                                row[phase].update(net_cad=float(cash-CAPITAL),ending_cad=float(cash),
                                                  closed_trades=fills,closing_equity_max_drawdown=float(dd))
                        samples.append(row)
    signals=[r for r in samples if r["training"]["with_bars"]>=30]
    fitted={}
    for side in SIDES:
        valid_rules=[r for r in signals if r["direction"]==side]
        if valid_rules:
            fitted[side]=max(valid_rules,key=lambda r:r["training"].get("net_cad",r["training"]["hit_rate"]))
    count_90=sum((x["later"]["hit_rate"] or 0)>=.9 and x["later"]["with_bars"]>=30 for x in signals)
    summary={"state":"complete" if final else "running","sessions":len(days),"checked_symbols":n_checked,
             "symbols_with_usable_features":selected,"target_symbols":len(plan["panel"]),"rules_scored":len(samples),
             "trained_leaders":fitted,"rules_with_later_90pct_over_30_or_more_signals":count_90,
             "scope":"development research","fee_per_fill":FEE,"fraction_per_side":COST,
             "official_evaluations":0,"elapsed_seconds":elapsed,"dates":plan["dates"],"updated_utc":now()}
    atomic_json(out/"progress.json",summary)
    if final:
        atomic_json(out/"report.json",{**summary,"all_rules":samples,"limits":plan["limits"]})


def run(root,out):
    start=perf_counter()
    plan,checksum=setup(root,out)
    cal=xc.get_calendar("XTSE",start="2022-11-01",end="2024-11-26")
    dates=cal.sessions.strftime("%Y-%m-%d")
    days=list(dates[2:])
    shape=(len(SCOPES),len(SIDES),len(PROFILES),len(days))
    tops=np.full(shape,-np.inf)
    payload=np.full((*shape,len(PAYLOAD)),np.nan)
    chosen=np.full(shape,-1,np.int32)
    n_checked=selected=0
    checkpoint=out/"checkpoint.npz"
    if checkpoint.exists():
        with np.load(checkpoint,allow_pickle=False) as p:
            if str(p["checksum"])!=checksum or p["tops"].shape!=shape:
                raise ValueError("Checkpoint differs from frozen population")
            tops,payload,chosen=p["tops"],p["payload"],p["chosen"]
            n_checked,selected=int(p["n_checked"]),int(p["selected"])
    for idx,(symbol,entry) in enumerate(list(sorted(plan["panel"].items()))[n_checked:],n_checked):
        if idx%50==0:
            check(root)
        calculated=examine(entry,dates)
        if calculated is not None:
            packed,broad,liquid,results=calculated
            scope=1 if entry["market"]=="TSX" else 2
            for j,eligible in ((0,broad),(scope,liquid)):
                for side,values in enumerate(packed):
                    for k,score in enumerate(values):
                        key=(j,side,k)
                        better=eligible&np.isfinite(score)&(score>tops[key])
                        tops[key][better]=score[better]
                        payload[key][better]=results[better]
                        chosen[key][better]=idx
            selected+=1
        n_checked=idx+1
        final=n_checked==len(plan["panel"])
        if n_checked%100==0 or final:
            tmp=out/"checkpoint.tmp"
            with tmp.open("wb") as handle:
                np.savez_compressed(handle,tops=tops,payload=payload,chosen=chosen,
                                    n_checked=n_checked,selected=selected,checksum=checksum)
            tmp.replace(checkpoint)
            used=[i for i,d in enumerate(days) if START<=d<END]
            report(out,plan,[days[i] for i in used],tops[...,used],payload[...,used,:],
                   selected,n_checked,final,perf_counter()-start)
    if not (out/"report.json").exists():
        used=[i for i,d in enumerate(days) if START<=d<END]
        report(out,plan,[days[i] for i in used],tops[...,used],payload[...,used,:],
               selected,n_checked,True,perf_counter()-start)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    a=parser.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    with exclusive(a.out/"worker.lock"):
        try:
            run(a.root,a.out)
        except Exception as error:
            atomic_json(a.out/"failed.json",{"error":f"{type(error).__name__}: {error}","utc":now()})
            raise
