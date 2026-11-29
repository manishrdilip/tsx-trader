"""Keep only liquid candidates and compare large daily movers with matched controls."""
import argparse
from pathlib import Path

import exchange_calendars as xc
import numpy as np
import pandas as pd

from available_intraday_screen import check, digest, now
import canada_next_day_five_percent as base
from daily_campaign import exclusive
from eodhd import atomic_json
from run_universe import read


FIT_END, SPLIT = "2023-10-01", "2024-01-01"
FEATURES = ("frequency", "volatility", "trend", "reversal", "breakout", "exhaustion")
SCHEDULES = ((1,3),(0,2,4))
SUSPENSION = "https://www.newswire.ca/news-releases/tsx-venture-exchange-stock-maintenance-bulletins-895564817.html"


def freeze(root,out):
    source=root/"results/canada-next-day-five-percent-v2/plan.json"
    pin=out/"plan.json"
    spec={"source":digest(source),"script":digest(Path(__file__)),"feature_code":digest(Path(base.__file__)),
          "suspension":{"LUCK.V":SUSPENSION},"fit_end_exclusive":FIT_END,"test_start":SPLIT,
          "size":5000,"fee":1,"friction":[.0005,.003],"settings":list(FEATURES),
          "matching":"Training controls from the same exchange and session and similar previous volatility.",
          "filter":"At least CAD 5 and CAD 1 million average daily turnover, using prior completed bars.",
          "label":"Five percent before two percent against direction; stop first if both are within one daily bar.",
          "limits":"Exploratory historical evidence; known suspended symbol excluded. No short-trade PnL or borrow data."}
    if not pin.exists():
        atomic_json(pin,spec)
    if read(pin)!=spec:
        raise ValueError("Frozen source or code changed")
    return read(source)["panel"],digest(pin)


def dataset(root,out,panel,pin):
    sessions=xc.get_calendar("XTSE",start="2022-11-01",end="2024-11-26").sessions.strftime("%Y-%m-%d")
    dates=np.asarray(sessions[2:])
    cache=out/"features"
    cache.mkdir(exist_ok=True)
    names=sorted(panel)
    for n in range(0,len(names),100):
        check(root)
        path=cache/f"{n:05d}.parquet"
        marker=path.with_suffix(".json")
        if marker.exists():
            if read(marker)!={"plan":pin,"sha256":digest(path)}:
                raise ValueError("Feature checkpoint mismatch")
        else:
            blocks=[]
            for symbol in names[n:n+100]:
                if symbol=="LUCK.V":
                    continue
                data=base.examine(panel[symbol],sessions)
                if data is None:
                    continue
                scores,_,liquid,payload=data
                up,down=scores
                take=liquid&(dates>="2023-01-01")&np.isfinite(up).all(axis=0)&np.isfinite(down).all(axis=0)
                if not take.any():
                    continue
                frame=pd.DataFrame({"session":dates[take],"symbol":symbol,"market":panel[symbol]["market"]})
                for side,result in (("up",up),("down",down)):
                    for index in range(len(FEATURES)):
                        frame[f"{side}{index}"]=result[index,take]
                for name,values in zip(base.PAYLOAD,payload[take].T):
                    frame[name]=values
                blocks.append(frame)
            temp=path.with_suffix(".tmp")
            (pd.concat(blocks,ignore_index=True) if blocks else pd.DataFrame()).to_parquet(temp,index=False)
            temp.replace(path)
            atomic_json(marker,{"plan":pin,"sha256":digest(path)})
        atomic_json(out/"progress.json",{"state":"scanning","checked_symbols":min(n+100,len(names)),
                    "target_symbols":len(names),"utc":now()})
    return cache


def sigmoid(x):
    return 1./(1.+np.exp(-np.clip(x,-35,35)))


def fit(matrix,target):
    caps=np.quantile(matrix,[.01,.99],axis=0)
    clean=np.clip(matrix,*caps)
    center,scale=clean.mean(axis=0),np.maximum(clean.std(axis=0),1e-7)
    X=np.column_stack([np.ones(len(clean)),(clean-center)/scale])
    coefficients=np.zeros(X.shape[1])
    penalty=np.eye(len(coefficients))*15
    penalty[0,0]=0
    for _ in range(16):
        p=sigmoid(X@coefficients)
        matrix=X.T@(X*(p*(1-p))[:,None])+penalty
        step=np.linalg.solve(matrix,X.T@(target-p)-penalty@coefficients)
        coefficients+=step
        if np.max(np.abs(step))<1e-7:
            break
    return caps,center,scale,coefficients


def contrast(frame,cols,label):
    work=frame[["session","market",label,*cols]].copy()
    work["vol_band"]=np.digitize(work[cols[1]],np.quantile(work[cols[1]],[.25,.5,.75]))
    keys=["session","market","vol_band"]
    averages=work.loc[~work[label]].groupby(keys)[cols].mean().reset_index()
    pairs=work.loc[work[label]].merge(averages,on=keys,suffixes=("_case","_control"))
    return dict(events=int(work[label].sum()),matched_events=len(pairs),
                case_minus_control={name:float((pairs[col+"_case"]-pairs[col+"_control"]).mean())
                                    for name,col in zip(FEATURES,cols)})


def simulate(rows,side,floor,weekdays,rate):
    selected=rows[rows["score"].ge(floor)&rows.weekday.isin(weekdays)]
    usable=selected.loc[selected.valid]
    hits=int(usable[side+"_hit"].sum())
    summary={"alerts":len(selected),"evaluable":len(usable),"target_hits":hits,
             "hit_fraction":hits/len(selected) if len(selected) else None}
    if side=="down":
        return summary,[]
    cash=peak=5000.
    dd=0.
    fills=[]
    for x in usable.itertuples():
        qty=np.floor(min(cash-1.,.0005*x.dollar_turnover)/(x.open*(1+rate)))
        if qty<1:
            continue
        why,exit_=("stop",x.open*.98) if x.low<=x.open*.98 else (
            ("target",x.open*1.05) if x.high>=x.open*1.05 else ("close",x.close))
        pnl=qty*(exit_*(1-rate)-x.open*(1+rate))-2.
        cash+=pnl
        peak=max(peak,cash)
        dd=max(dd,1-cash/peak)
        fills.append(dict(symbol=x.symbol,date=x.session,score=x.score,shares=qty,entry=x.open,
                          exit=exit_,reason=why,net_cad=pnl,ending_cad=cash))
    summary.update(net_cad=cash-5000.,ending_cad=cash,trades=len(fills),closing_equity_drawdown=dd)
    return summary,fills


def analyze(root,out,cache,pin):
    check(root)
    bars=pd.concat([pd.read_parquet(p) for p in sorted(cache.glob("*.parquet"))],ignore_index=True)
    bars["valid"]=np.isfinite(bars[list(base.PAYLOAD)]).all(axis=1)&bars.open.gt(0)&bars.low.gt(0)&bars.next_day_volume.gt(0)
    bars["up_hit"]=bars.valid&bars.high.ge(bars.open*1.05)&bars.low.gt(bars.open*.98)
    bars["down_hit"]=bars.valid&bars.low.le(bars.open*.95)&bars.high.lt(bars.open*1.02)
    bars["weekday"]=pd.to_datetime(bars.session).dt.day_of_week
    train=bars[bars.session.lt(FIT_END)&bars.valid]
    result={"state":"complete","plan_sha256":pin,"stock_session_examples":len(bars),
            "symbols_with_eligible_data":int(bars.symbol.nunique()),"directions":{}}
    for side in ("up","down"):
        label=side+"_hit"
        cols=[f"{side}{i}" for i in range(len(FEATURES))]
        band,center,scale,params=fit(train[cols].to_numpy(),train[label].to_numpy(dtype=float))
        bars["score"]=sigmoid(params[0]+((np.clip(bars[cols].to_numpy(),*band)-center)/scale)@params[1:])
        top=bars.sort_values(["session","score","symbol"],ascending=[True,False,True]).drop_duplicates("session")
        calibration=top[top.session.ge(FIT_END)&top.session.lt(SPLIT)]
        later=top[top.session.ge(SPLIT)]
        pool=bars[bars.session.ge(SPLIT)&bars.valid]
        candidates=[]
        for q in (0.,.5,.8):
            floor=float(calibration["score"].quantile(q)) if q else 0.
            for days in SCHEDULES:
                test,_=simulate(calibration,side,floor,days,.003)
                if test["evaluable"]>=8:
                    candidates.append((test.get("net_cad",test["hit_fraction"]),floor,days,test))
        if not candidates:
            result["directions"][side]={"state":"inconclusive","reason":"No candidate met the calibration trade count"}
            continue
        _,floor,weekdays,statistics=max(candidates,key=lambda x:x[0])
        classic,trades=simulate(later,side,floor,weekdays,.003)
        cheap,_=simulate(later,side,floor,weekdays,.0005)
        if trades:
            pd.DataFrame(trades).to_csv(out/"later_trade_ledger.csv",index=False)
        result["directions"][side]={"matched_training_profile":contrast(train,cols,label),
             "calibration":statistics,"trained_score_floor":floor,"weekday_mon0":weekdays,
             "later_base_rate":float(pool[label].mean()),"later_stress_30bps":classic,
             "later_sensitivity_5bps":cheap,"fitted_coefficients":params.tolist(),
             "later_90pct_gate":bool(classic["evaluable"]>=30 and classic["hit_fraction"]>=.90)}
    atomic_json(out/"report.json",result)
    atomic_json(out/"progress.json",{"state":"complete","utc":now(),"examples":len(bars)})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    with exclusive(args.out/"worker.lock"):
        try:
            panel,pin=freeze(args.root,args.out)
            analyze(args.root,args.out,dataset(args.root,args.out,panel,pin),pin)
        except Exception as error:
            atomic_json(args.out/"failed.json",{"error":f"{type(error).__name__}: {error}","utc":now()})
            raise
