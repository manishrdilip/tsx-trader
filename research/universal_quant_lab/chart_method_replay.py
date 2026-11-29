"""Audit and replay chart transforms against underlying market bars."""
import argparse
from pathlib import Path

from numba import njit
import numpy as np
import pandas as pd

from amd_smc_screen import MIN_SESSIONS, load, schedule
from available_intraday_screen import CAPITAL, END, FEE, FRICTION, PACK, SPLIT, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from run_universe import read
from seven_indicator_screen import replay


SETTINGS = (
    ("standard_breakout", (5, 10, 20)),
    ("heikin_ashi", (2, 3, 5)),
    ("renko_close_proxy", (.001, .0025, .005)),
    ("range_close_proxy", (.001, .0025, .005)),
    ("kagi_close_proxy", (.001, .0025, .005)),
    ("point_figure_close_proxy", (.001, .0025, .005)),
    ("line_break_close_proxy", (2, 3, 5)),
    ("regression_channel", (12, 24, 48)),
)
EXITS = ((2., 1., 30), (4., 2., 60), (0., 2., 90))


@njit
def movement(c, mode, step):
    entries = np.zeros(len(c), np.bool_)
    anchor = np.log(c[0])
    highest = lowest = anchor
    direction = 0
    for i in range(1, len(c)):
        x = np.log(c[i])
        change = x-anchor
        if mode == 1:
            highest, lowest = max(x,highest), min(x,lowest)
            if highest-lowest >= step:
                entries[i] = x >= anchor+step*.5
                highest = lowest = anchor = x
        elif mode == 2:
            if direction >= 0 and x >= highest:
                highest=x
            elif direction <= 0 and x <= lowest:
                lowest=x
            elif direction <= 0 and x-lowest>=step:
                direction=1
                highest=x
                entries[i]=True
            elif direction >= 0 and highest-x>=step:
                direction=-1
                lowest=x
        else:
            reversal = 3 if mode == 3 else 2
            if change >= step*(reversal if direction < 0 else 1):
                anchor += int(np.floor(change/step))*step
                entries[i] = direction <= 0
                direction = 1
            elif -change >= step*(reversal if direction > 0 else 1):
                anchor -= int(np.floor(-change/step))*step
                direction = -1
    return entries


@njit
def line_break(c, count):
    event=np.zeros(len(c),np.bool_)
    levels=np.empty(len(c))
    levels[0]=c[0]
    used=1
    last=0
    for i in range(1,len(c)):
        a=levels[used-1]
        recent=levels[max(0,used-count-1):used]
        side=0
        if c[i]>a and (last>=0 or c[i]>np.max(recent)):
            side=1
        elif c[i]<a and (last<=0 or c[i]<np.min(recent)):
            side=-1
        if side:
            event[i]=side==1 and last<=0
            levels[used]=c[i]
            used+=1
            last=side
    return event


def signals(bars):
    o,h,l,c=(bars[k] for k in PACK)
    ha_close=(o+h+l+c)/4
    ha_open=np.empty(len(c))
    ha_open[0]=(o.iloc[0]+c.iloc[0])/2
    for i,x in enumerate(ha_close.to_numpy()[:-1],1):
        ha_open[i]=(ha_open[i-1]+x)/2
    green=ha_close>ha_open
    for name, opts in SETTINGS:
        for w in opts:
            if name=="standard_breakout":
                active=c.gt(h.shift().rolling(w).max())
            elif name=="heikin_ashi":
                active=green.rolling(w).sum().eq(w)
            elif name=="line_break_close_proxy":
                yield name,w,line_break(c.to_numpy(),w)
                continue
            elif name=="regression_channel":
                timestamp=pd.Series(np.arange(len(c),dtype=float),index=c.index)
                p=c.rolling(w)
                x_var=(w*w-1)/12
                slope=p.cov(timestamp,ddof=0)/x_var
                fitted=p.mean()+slope*(w-1)/2
                spread=np.sqrt((p.var(ddof=0)-slope*slope*x_var).clip(lower=0))
                residual=(c-fitted)/spread.where(spread>0)
                active=residual.ge(-1.) & residual.shift().lt(-1.)
            else:
                mode={"renko_close_proxy":0,"range_close_proxy":1,
                      "kagi_close_proxy":2,"point_figure_close_proxy":3}[name]
                yield name,w,movement(c.to_numpy(),mode,np.log1p(w))
                continue
            yield name,w,(active & ~active.shift(fill_value=False)).to_numpy()


def run(root,out,full):
    src=(root/"results/amd-smc-v2/plan.json" if full else
         root/"results/seven-indicator-grid-v2/plan.json")
    path=out/"plan.json"
    files=[Path(__file__),*(Path(__file__).with_name(s) for s in
            ("amd_smc_screen.py","seven_indicator_screen.py","available_intraday_screen.py"))]
    hashes={p.name:digest(p) for p in files}
    if not path.exists():
        p=read(src)
        atomic_json(path,{"dependencies":hashes,"source_sha256":digest(src),"jobs":p["jobs"],
                          "settings":SETTINGS,"exits":EXITS,"dates":p["dates"],"costs":p["costs"],"full":full,
                          "scope":"provisional long-only chart signal development"})
    plan=read(path)
    pin=digest(path)
    if plan["dependencies"]!=hashes or plan["full"]!=full:
        raise ValueError("Implementation differs from frozen plan")
    results=[]
    excluded=0
    calendars={}
    for job in plan["jobs"]:
        check(root)
        label=job["symbol"]+"-"+job["interval"]
        dst=out/(label+".json")
        if not dst.exists():
            key=(job["interval"],job["market"])
            if key not in calendars:
                calendars[key]=schedule(*key)
            bars=load(root,job,calendars[key])
            counts=bars.groupby(bars.session>=SPLIT).session.nunique()
            if len(counts)!=2 or counts.min()<MIN_SESSIONS:
                atomic_json(dst,{"label":label,"plan_sha256":pin,"rows":None})
            else:
                prices=np.ascontiguousarray(bars[list(PACK)].to_numpy(dtype=float))
                c=bars.close
                prev=c.groupby(bars.session).shift()
                tr=pd.concat((bars.high-bars.low,(bars.high-prev).abs(),(bars.low-prev).abs()),axis=1).max(axis=1)
                atr=tr.rolling(14).mean().to_numpy()
                cap=(c*bars.volume.where(bars.volume>0)).rolling(8).min().to_numpy()*.001
                ends=bars.session.ne(bars.session.shift(-1)).to_numpy()
                empty=np.zeros(len(bars),np.uint8)
                mid=int(bars.session.searchsorted(SPLIT))
                rows=[]
                for name,w,signal in signals(bars):
                    entries=np.flatnonzero(signal&~ends)
                    for target,stop,minutes in EXITS:
                        phases=[]
                        for a,b in ((0,mid),(mid,len(bars))):
                            result=replay(prices,ends,entries,empty,atr,atr,cap,0,target,stop,
                                          minutes//int(job["interval"][:-1]),a,b)
                            phases.append(dict(net=float(result[0]),drawdown=float(result[1]),trades=int(result[2])))
                        rows.append({"chart":name,"setting":w,"target_stop_max_minutes":[target,stop,minutes],
                                     "training":phases[0],"later":phases[1]})
                atomic_json(dst,{"label":label,"plan_sha256":pin,"rows":rows})
        document=read(dst)
        if document["plan_sha256"]!=pin:
            raise ValueError("Invalid checkpoint")
        if document["rows"] is None:
            excluded+=1
        else:
            results.append(document)
        atomic_json(out/"progress.json",{"state":"running","checked":len(results)+excluded,"target":len(plan["jobs"]),
                                         "eligible":len(results),"excluded":excluded,
                                         "symbol_rule_replays":72*len(results),"utc":now()})
    ranked=[]
    for items in zip(*(r["rows"] for r in results)):
        sample=items[0]
        summary={k:sample[k] for k in ("chart","setting","target_stop_max_minutes")}
        for phase in ("training","later"):
            summary[phase]={"mean_net":sum(x[phase]["net"] for x in items)/len(items),
                            "mean_drawdown":sum(x[phase]["drawdown"] for x in items)/len(items),
                            "trades":sum(x[phase]["trades"] for x in items)}
        ranked.append(summary)
    ranked.sort(key=lambda r:-r["training"]["mean_net"])
    atomic_json(out/"report.json",{"state":"complete","utc":now(),"scope":plan["scope"],"official_evaluations":0,
                "plan_sha256":pin,"series":[x["label"] for x in results],"candidates":len(ranked),
                "symbol_rule_replays":len(ranked)*len(results),"ranked":ranked,
                "limitations":["All entries and exits use underlying OHLC, costs and liquidity cap.",
                               "Close-only event charts are approximate and do not infer a path within a bar.",
                               "Each symbol-timeframe uses an independent sleeve. No independent forward test."]})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("--full",action="store_true")
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    with exclusive(args.out/"worker.lock"):
        run(args.root,args.out,args.full)

