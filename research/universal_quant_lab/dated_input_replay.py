"""Acquire and replay dated filings, earnings, headlines and macro releases."""
import argparse
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from available_intraday_screen import END, PACK, SPLIT, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json, query
from run_universe import read
from seven_indicator_screen import replay


SYMBOLS = ("AAPL.US","AMD.US","NVDA.US")
FIRST = "2022-01-01"
CUTOFF = "2024-11-26"
EXITS = ((2.,1.,5),(4.,2.,10))


def pull(out,name,endpoint,**params):
    path=out/"raw"/(name+".json")
    if path.exists():
        document=read(path)
        if document["endpoint"] != endpoint or document["parameters"] != params:
            raise ValueError("Cached request scope mismatch")
        return document["records"]
    status,data=query(endpoint,**params)
    if status!=200:
        raise RuntimeError(f"{name}: provider status {status}")
    atomic_json(path,{"endpoint":endpoint,"parameters":params,"records":data,"retrieved_utc":now()})
    return data


def number(value):
    try:
        n=float(value)
        return n if np.isfinite(n) else None
    except (TypeError,ValueError,OverflowError):
        return None


def financial_events(payload):
    events=defaultdict(list)
    earnings=payload.get("Earnings",{}).get("History",{}) or {}
    histories=earnings.values()
    for row in histories:
        when=row.get("reportDate")
        actual,expected=number(row.get("epsActual")),number(row.get("epsEstimate"))
        if when and actual is not None and expected not in (None,0):
            events["earnings_eps_surprise"].append((when,(actual-expected)/abs(expected)))
    income=payload.get("Financials",{}).get("Income_Statement",{}).get("quarterly",{}) or {}
    for row in income.values():
        when=row.get("filing_date")
        quarter=row.get("date")
        revenue,profit=number(row.get("totalRevenue")),number(row.get("netIncome"))
        if when and quarter and when>=quarter and revenue not in (None,0) and profit is not None:
            events["filed_net_margin"].append((when,profit/abs(revenue)))
    return events


def news(out,symbol):
    found={}
    for start in pd.date_range(FIRST,CUTOFF,freq="MS"):
        end=min((start+pd.offsets.MonthEnd()).date().isoformat(),CUTOFF)
        start=start.date().isoformat()
        for offset in range(0,10000,1000):
            rows=pull(out,f"news-{symbol}-{start}-{offset}","news",
                      s=symbol,limit=1000,offset=offset,direction=1,**{"from":start,"to":end})
            if not isinstance(rows,list):
                raise ValueError("News response is not an array")
            for row in rows:
                at=pd.to_datetime(row.get("date"),utc=True,errors="coerce")
                weight=number((row.get("sentiment") or {}).get("polarity"))
                if not pd.isna(at) and weight is not None:
                    key=row.get("link") or (row.get("title"),at.isoformat())
                    found.setdefault(key,(at.tz_convert("America/New_York").date().isoformat(),weight))
            if len(rows)<1000:
                break
        else:
            raise RuntimeError(f"News pagination capped for {symbol} {start}")
    return list(found.values())


def date_signal(session,events,threshold):
    selected=np.zeros(len(session),dtype=bool)
    for when,value in events:
        if FIRST<=when<=CUTOFF and value>=threshold:
            # Record on the last bar whose close precedes the strict next date's open.
            next_open=int(session.searchsorted(when,side="right"))
            # A report on a non-session date must already be public at order time.
            # Assigning it to the preceding bar would leak, so skip those records.
            if 0<next_open<len(session) and session[next_open-1]==when:
                selected[next_open-1]=True
    return np.flatnonzero(selected)


def evaluate(root,out,symbol,entry,macro):
    payload=pull(out,f"fundamentals-{symbol}",f"fundamentals/{symbol}")
    signals=financial_events(payload)
    signals["news_positive_polarity"]=news(out,symbol)
    signals["us_macro_positive_surprise"]=macro
    sources=entry["files"]
    if any(digest(Path(k))!=v for k,v in sources.items()):
        raise ValueError(f"Price revision changed for {symbol}")
    b=pd.read_parquet(list(sources),columns=["session",*PACK,"adjusted_close","volume"])
    b=b[b.session<END].sort_values("session")
    close=b.close.copy()
    for k in PACK:
        b[k]*=b.adjusted_close/close
    prev=b.close.shift()
    atr=pd.concat((b.high-b.low,(b.high-prev).abs(),(b.low-prev).abs()),axis=1).max(axis=1).rolling(14).mean().to_numpy()
    cap=(close*b.volume.where(b.volume>0)).rolling(20).min().to_numpy()*.0001
    prices=np.ascontiguousarray(b[list(PACK)].to_numpy(dtype=float))
    ends=np.zeros(len(b),dtype=bool)
    reverse=np.zeros(len(b),dtype=np.uint8)
    s=b.session.to_numpy()
    start=int(s.searchsorted(FIRST))
    split=int(s.searchsorted(SPLIT))
    rows=[]
    for name,events in signals.items():
        for cutoff in (0.,.05,.2):
            indices=date_signal(s,events,cutoff)
            for target,stop,hold in EXITS:
                metrics=[]
                for lo,hi in ((start,split),(split,len(s))):
                    net,dd,trades,_=replay(prices,ends,indices,reverse,atr,atr,cap,0,target,stop,hold,lo,hi)
                    metrics.append({"net":float(net),"drawdown":float(dd),"trades":int(trades)})
                rows.append({"signal":name,"threshold":cutoff,"exit":[target,stop,hold],
                             "training":metrics[0],"later":metrics[1]})
    return {"symbol":symbol,"events":{k:sum(FIRST<=d<=CUTOFF for d,_ in v) for k,v in signals.items()},"rows":rows}


def economic(out):
    events=[]
    for start in pd.date_range(FIRST,CUTOFF,freq="MS"):
        end=min((start+pd.offsets.MonthEnd()).date().isoformat(),CUTOFF)
        date=start.date().isoformat()
        rows=pull(out,f"us-macro-{date}","economic-events",country="US",limit=1000,**{"from":date,"to":end})
        if not isinstance(rows,list) or len(rows)>=1000:
            raise ValueError(f"Unexpected or truncated macro data {date}")
        for row in rows:
            if row.get("type") not in {"Inflation Rate","Non Farm Payrolls","GDP Growth Rate","Interest Rate Decision"}:
                continue
            at=row.get("date","")[:10]
            actual,estimate=number(row.get("actual")),number(row.get("estimate"))
            if at and actual is not None and estimate not in (None,0):
                events.append((at,(actual-estimate)/abs(estimate)))
    return events


def run(root,out):
    src=root/"results/forty-condition-grid-v2/plan.json"
    pin=out/"plan.json"
    if not pin.exists():
        source=read(src)
        atomic_json(pin,{"source_sha256":digest(src),"code_sha256":digest(Path(__file__)),
                         "replay_sha256":digest(Path(__file__).with_name("seven_indicator_screen.py")),
                         "inputs":{s:source["inputs"][s] for s in SYMBOLS},"dates":[FIRST,SPLIT,END],
                         "scope":"provisional historical dated-input replay",
                         "limits":["Provider values may be restated. Filing date gates availability but does not prove the historical vintage.",
                                   "No article delivery-time archive. Non-session publications excluded rather than mapped back.",
                                   "No independent forward validation."]})
    plan=read(pin)
    if (plan["code_sha256"] != digest(Path(__file__)) or
            plan["replay_sha256"] != digest(Path(__file__).with_name("seven_indicator_screen.py"))):
        raise ValueError("Frozen replay implementation differs")
    atomic_json(out/"progress.json",{"state":"acquiring","utc":now(),"completed":0})
    results=[]
    try:
        check(root)
        macro=economic(out)
        for symbol,entry in plan["inputs"].items():
            check(root)
            p=out/(symbol+".json")
            if not p.exists():
                atomic_json(p,evaluate(root,out,symbol,entry,macro))
            results.append(read(p))
            atomic_json(out/"progress.json",{"state":"running","utc":now(),"completed":len(results)})
    except Exception as error:
        atomic_json(out/"progress.json",{"state":"failed","utc":now(),"completed":len(results),
                                         "error":f"{type(error).__name__}: {error}"})
        raise
    report={"state":"complete","utc":now(),"plan_sha256":digest(pin),
            "official_evaluations":0,"results":results,"limits":plan["limits"],
            "symbol_rule_replays":sum(len(i["rows"]) for i in results)}
    atomic_json(out/"report.json",report)
    atomic_json(out/"progress.json",{"state":"complete","utc":now(),"completed":len(results),
                                     "symbol_rule_replays":report["symbol_rule_replays"]})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    with exclusive(args.out/"worker.lock"):
        run(args.root,args.out)
