"""Scan causal precursors to large moves and score canonical AND rules."""
import argparse
from collections import Counter
from itertools import combinations
import json
import os
from pathlib import Path
from time import perf_counter

import duckdb
import numpy as np
import pandas as pd
from numba import njit

from available_intraday_screen import CAPITAL, FEE, FRICTION, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from run_universe import read


START, SPLIT, END = "2016-01-01", "2022-01-01", "2024-11-27"
HORIZONS = {"1m":20, "5m":12, "1h":3, "1d":10, "1w":4, "1mo":3}
INTRADAY_SECONDS = {"1m":60,"5m":300,"1h":3600}
FIELDS = ["session","timestamp","open","high","low","close","volume"]
RULES = tuple(combo for depth in (1,2,3) for combo in combinations(range(40),depth))
INDEX = np.full((40,41,41),-1,dtype=np.int32)
for i,mask in enumerate(RULES):
    INDEX[(*mask, *(40,)*(3-len(mask)))]=i


def features(b):
    o,h,l,c,v = (b[key] for key in ("open","high","low","close","volume"))
    lag=c.shift()
    tr=pd.concat((h-l,(h-lag).abs(),(l-lag).abs()),axis=1).max(axis=1)
    atr=tr.rolling(14).mean()
    ema={n:c.ewm(span=n,adjust=False,min_periods=n).mean() for n in (5,8,13,21,50)}
    d=c.diff()
    def rsi(n):
        up=d.clip(lower=0).rolling(n).mean()
        down=(-d.clip(upper=0)).rolling(n).mean()
        return 100*up/(up+down).replace(0,np.nan)
    r5,r14=rsi(5),rsi(14)
    p5,p20=h.shift().rolling(5).max(),h.shift().rolling(20).max()
    q5,q20=l.shift().rolling(5).min(),l.shift().rolling(20).min()
    v=v.where(v.gt(0))
    if "volume_features_eligible" in b:
        v=v.where(b.volume_features_eligible)
    prior_volume=v.shift().rolling(12).median()
    vol_factor=v/prior_volume
    std=c.rolling(20).std()
    mid=c.rolling(20).mean()
    z=(c-mid)/std.replace(0,np.nan)
    body=c-o
    spread=(h-l).replace(0,np.nan)
    macd=ema[8]-ema[21]
    ordered={
        "above_sma10":c>c.rolling(10).mean(), "above_sma50":c>c.rolling(50).mean(),
        "ema5_above_13":ema[5]>ema[13], "ema21_above_50":ema[21]>ema[50],
        "rsi5_below_30":r5<30, "rsi5_above_70":r5>70,
        "rsi14_below_35":r14<35,"rsi14_above_65":r14>65,
        "rise_previous_bar":c>lag,"drop_previous_bar":c<lag,
        "positive_3bar_roc":c>c.shift(3),"negative_10bar_roc":c<c.shift(10),
        "prior_5bar_breakout":c>p5,"prior_5bar_breakdown":c<q5,
        "prior_20bar_breakout":c>p20,"prior_20bar_breakdown":c<q20,
        "reclaim_5bar_low":(l<q5)&(c>q5),"reject_5bar_high":(h>p5)&(c<p5),
        "gap_up":o>h.shift(),"gap_down":o<l.shift(),
        "green_large_body":body>.65*spread,"red_large_body":body<-.65*spread,
        "long_lower_shadow":(np.minimum(o,c)-l)>.55*spread,
        "long_upper_shadow":(h-np.maximum(o,c))>.55*spread,
        "inside_bar":(h<h.shift())&(l>l.shift()),"outside_bar":(h>h.shift())&(l<l.shift()),
        "tight_range":tr<.65*atr.shift(),"wide_range":tr>1.6*atr.shift(),
        "upper_band":z>1.5,"lower_band":z<-1.5,
        "three_bar_up_structure":l>h.shift(2),"three_bar_down_structure":h<l.shift(2),
        "macd_above_signal":macd>macd.ewm(span=9,min_periods=9,adjust=False).mean(),
        "macd_below_signal":macd<macd.ewm(span=9,min_periods=9,adjust=False).mean(),
        "volume_surge":vol_factor>1.5,"volume_contraction":vol_factor<.7,
        "up_on_volume":(vol_factor>1.25)&(c>lag),"down_on_volume":(vol_factor>1.25)&(c<lag),
        "price_above_rolling_vwap":c>((v*(h+l+c)/3).rolling(12).sum()/v.rolling(12).sum()),
        "close_near_low":(c-l)<.15*spread,
    }
    return tuple(ordered), np.ascontiguousarray(np.column_stack(list(ordered.values())),dtype=np.bool_),atr.to_numpy()


@njit
def count_rules(masks, gross, events, trades, indexes, stats, base):
    active=np.empty(40,np.int32)
    for i in range(len(gross)):
        if not trades[i]:
            continue
        side=events[i]
        g=gross[i]
        base[0]+=1
        base[1]+=g
        base[2]+=int(side>0)
        base[3]+=int(side<0)
        n=0
        for k in range(40):
            if masks[i,k]:
                active[n]=k
                n+=1
        for a in range(n):
            for b in range(a,n):
                for c in range(b,n):
                    x,y,z=active[a],active[b],active[c]
                    idx=indexes[x,40,40] if a==b and b==c else indexes[x,z,40] if a==b else indexes[x,y,z] if b!=c else -1
                    if idx>=0:
                        stats[idx,0]+=1
                        stats[idx,1]+=g
                        stats[idx,2]+=int(side>0)
                        stats[idx,3]+=int(side<0)
                        stats[idx,4]+=int(g>0)


def label(b, atr, interval):
    horizon=HORIZONS[interval]
    n=len(b)
    idx=np.arange(max(n-horizon-1,0))
    opens=b.open.to_numpy()
    entry=opens[idx+1]
    exit_=opens[idx+1+horizon]
    net=((CAPITAL-FEE)/(1+FRICTION)*exit_/entry*(1-FRICTION)-FEE)/CAPITAL-1
    raw=exit_-entry
    side=2.0*atr[idx]
    category=np.where(raw>=side,1,np.where(raw<=-side,-1,0))
    # Sample independent entry-to-exit blocks to reduce overlap and keep runtime bounded.
    # Wait for the next real bar. For intraday trials, stay within the feed session.
    valid=(idx % (horizon+1)==0)&np.isfinite(net)&np.isfinite(side)&(side>0)&(entry>0)&(exit_>0)
    ending=b.session.to_numpy()
    if interval in INTRADAY_SECONDS:
        times=b.timestamp.dt.as_unit("s").astype("int64").to_numpy()
        valid &= ((ending[idx]==ending[idx+1+horizon]) &
                  (times[idx+1+horizon]-times[idx+1] == INTRADAY_SECONDS[interval]*horizon))
    split="2024-01-01" if interval in INTRADAY_SECONDS else SPLIT
    valid &= ((ending[idx]>=START)&(ending[idx+1+horizon]<END)&
              ((ending[idx]<split)==(ending[idx+1+horizon]<split)))
    return net,category,valid,ending[idx]>=split


def adjusted_daily(path):
    folder=Path(path).parent.parent
    fields=FIELDS+["adjusted_close"]
    bars=pd.read_parquet(sorted(folder.glob("year=*/bars.parquet")),columns=fields)
    bars=bars[(bars.session>="2013-01-01")&(bars.session<END)].sort_values("timestamp")
    if bars.timestamp.duplicated().any():
        raise ValueError("Duplicate daily observations")
    factor=bars.adjusted_close/bars.close
    for name in ("open","high","low","close"):
        bars[name]*=factor
    return bars


def aggregate(bars, interval, crypto):
    freq=("W-SUN" if crypto else "W-FRI") if interval=="1w" else "M"
    period=pd.to_datetime(bars.session).dt.to_period(freq)
    keep=period.dt.end_time.dt.normalize()<pd.Timestamp(END)
    return bars.loc[keep].groupby(period[keep]).agg(
        session=("session","last"), timestamp=("timestamp","last"),open=("open","first"),
        high=("high","max"),low=("low","min"),close=("close","last"),
        volume=("volume",lambda series:series.sum(min_count=len(series)))).reset_index(drop=True)


def freeze(root,out):
    source=root/"feature_cache/capped-sequence/technical_manifest.json"
    cached=read(source)["datasets"]
    ledger=read(root/"checkpoints/capped-sequence/daily.json")
    daily_names={d["symbol"] for d in cached if d["interval"]=="1d"}
    catalog=root/"database/warehouse/catalog.duckdb"
    adjusted={}
    with duckdb.connect(str(catalog),read_only=True) as db:
        for symbol,rev,path,rows,last in db.execute("""SELECT symbol,sha256,parquet_glob,
            json_extract_string(audit,'$.bars'),json_extract_string(audit,'$.last')
            FROM datasets WHERE bar_interval='1d' ORDER BY symbol, sha256""").fetchall():
            if symbol in daily_names and rows==str(ledger[symbol][1]) and last==ledger[symbol][3]:
                adjusted.setdefault(symbol,[rev,path])
    manifests={}
    for item in cached:
        interval=item["interval"]; symbol=item["symbol"]
        if interval in {"1m","5m","1h"}:
            manifests.setdefault(symbol,{})[interval]=[item["path"],item["sha256"]]
    for symbol,entry in adjusted.items():
        manifests.setdefault(symbol,{})["adjusted_daily"]=entry
    data={"source_manifest_sha256":digest(source),"code_sha256":digest(Path(__file__)),
          "created_utc":now(),"scope":"provisional forward-outcome screen",
          "timeframes":HORIZONS,"conditions":40,"maximum_depth":3,"combinations":len(RULES),
          "dates":[START,SPLIT,END],"intraday_validation_start":"2024-01-01","symbols":manifests,
          "modeled_cost":{"capital":CAPITAL,"cost_per_side":FRICTION,"fee_per_fill":FEE}}
    atomic_json(out/"plan.json",data)
    return data


def run(root,out,max_charts):
    started=perf_counter()
    f=out/"plan.json"
    plan=read(f) if f.exists() else freeze(root,out)
    if plan["code_sha256"]!=digest(Path(__file__)):
        raise ValueError("Study code changed")
    stats=np.zeros((6,2,len(RULES),5),dtype=np.float64)
    baseline=np.zeros((6,2,4),dtype=np.float64)
    count=Counter()
    folder=out/"checkpoints"
    folder.mkdir(exist_ok=True)
    processed=0
    restored=0
    fingerprint=digest(f)
    labels=None
    for symbol,revisions in plan["symbols"].items():
        check(root)
        cache=folder/f"{symbol}.npz"
        if cache.exists():
            with np.load(cache,allow_pickle=False) as saved:
                if str(saved["fingerprint"])!=fingerprint:
                    raise RuntimeError("Unexpected checkpoint scope")
                stats+=saved["stats"];baseline+=saved["baseline"]
                count.update(json.loads(str(saved["counts"])))
                restored+=1
                labels=tuple(saved["labels"])
            continue
        local=np.zeros_like(stats); base=np.zeros_like(baseline); current=Counter()
        data=adjusted_daily(revisions["adjusted_daily"][1]) if "adjusted_daily" in revisions else None
        for order,(interval,_) in enumerate(HORIZONS.items()):
            if interval in {"1d","1w","1mo"}:
                if data is None:
                    continue
                b=data if interval=="1d" else aggregate(data,interval,symbol.endswith(".CC"))
            else:
                if interval not in revisions:
                    continue
                rel,checksum=revisions[interval]
                path=root/"feature_cache/capped-sequence"/rel
                if digest(path)!=checksum:
                    raise ValueError(f"Technical cache fingerprint changed for {symbol} {interval}")
                b=pd.read_parquet(path,columns=FIELDS+["volume_features_eligible"])
            if len(b)<100:
                continue
            labels,mask,atr=features(b)
            net,events,allowed,late=label(b,atr,interval)
            for split in range(2):
                count_rules(mask[:len(net)],net,events,allowed & (late==bool(split)),
                            INDEX,local[order,split],base[order,split])
            current[interval]+=1
        if labels is None:
            raise RuntimeError("No supported features")
        temp=folder/f"{symbol}.tmp"
        with temp.open("wb") as dest:
            np.savez_compressed(dest,stats=local,baseline=base,counts=json.dumps(current),
                                labels=labels,fingerprint=fingerprint)
        temp.replace(cache)
        stats+=local;baseline+=base;count.update(current);processed+=1
        atomic_json(out/"progress.json",{"state":"running","pid":os.getpid(),"symbol":symbol,
            "chart_counts":dict(count),"symbols_checked":restored+processed,
            "target_symbols":len(plan["symbols"]),"elapsed":perf_counter()-started,"updated_utc":now()})
        if max_charts and processed>=max_charts:
            break
    if labels is None:
        raise RuntimeError("No chart results")
    summaries={}
    for j,(interval,_) in enumerate(HORIZONS.items()):
        v=stats[j]
        rankings=[]
        for i,rule in enumerate(RULES):
            a,b=v[0,i],v[1,i]
            if a[0]<100 or b[0]<100:
                continue
            rankings.append({"conditions":[labels[k] for k in rule],"train_opportunities":int(a[0]),
                "train_mean_net":a[1]/a[0],"train_up_move_fraction":a[2]/a[0],"train_down_move_fraction":a[3]/a[0],"validation_opportunities":int(b[0]),
                "validation_mean_net":b[1]/b[0],"validation_up_move_fraction":b[2]/b[0],
                "validation_down_move_fraction":b[3]/b[0],"validation_win_rate":b[4]/b[0]})
        rankings.sort(key=lambda x:-x["train_mean_net"])
        trained,valid=baseline[j]
        summaries[interval]={"charts":count[interval],"scored_rules_min_100_each":len(rankings),
              "validation_baseline_count":int(valid[0]),
              "validation_unconditional_net":float(valid[1]/valid[0]) if valid[0] else None,
              "validation_unconditional_up_fraction":float(valid[2]/valid[0]) if valid[0] else None,
              "validation_unconditional_down_fraction":float(valid[3]/valid[0]) if valid[0] else None,
              "top_training_rules":rankings[:25],
              "top_training_up_precursors":sorted(rankings,key=lambda x:-x["train_up_move_fraction"])[:10],
              "top_training_down_precursors":sorted(rankings,key=lambda x:-x["train_down_move_fraction"])[:10]}
    state="batch_complete" if max_charts and processed>=max_charts else "complete"
    atomic_json(out/"report.json",{"state":state,"official_v2_evaluations":0,"canonical_rules_per_timeframe":len(RULES),
             "timeframes":summaries,"method":"Fixed-horizon after-cost standalone opportunity returns; sparsely sampled targets.",
             "limitations":["Historical development outcomes only. Not an account backtest or independent forward evidence.",
                "Downward event frequency is descriptive; no short borrow or short execution simulated.",
                "Intraday scans use provider session labels and five-minute data may contain extended equity hours.",
                "Monthly groups are from adjusted daily prices. Historical chart coverage varies."]})
    current=read(out/"progress.json") if (out/"progress.json").exists() else {}
    atomic_json(out/"progress.json",{**current,"state":state,"chart_counts":dict(count),"updated_utc":now()})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("--max-charts",type=int,default=0)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    with exclusive(args.out/"worker.lock"):
        run(args.root,args.out,args.max_charts)
