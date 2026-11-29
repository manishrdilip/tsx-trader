"""Preregistered shared-account, point-in-time US index-member rotation replay."""
import argparse
from datetime import datetime, timezone
from itertools import product
from pathlib import Path

import duckdb
import exchange_calendars as xc
from numba import njit
import numpy as np
import pandas as pd

from available_intraday_screen import check, digest
from eodhd import atomic_json
from run_universe import read


START, SPLIT, END = "2016-01-01", "2022-01-01", "2024-11-27"
CAPITAL, COST, FEE = 5000., .003, 1.
SLOTS, TURNOVER_CAP = 5, .0001
LOOKBACKS = (63,126,252)
EXITS = ("scheduled_rank_exit","daily_below_200_sma","daily_10pct_trailing")
GRID = tuple(product(LOOKBACKS,("weekly","monthly"),range(len(EXITS))))


def freeze(root,out):
    universe=root/"config/universe.json"
    entries={r["symbol"]:r["index_memberships"] for r in read(universe)["daily"] if r["market"]=="US"}
    ledger=read(root/"checkpoints/capped-sequence/daily.json")
    with duckdb.connect(str(root/"database/warehouse/catalog.duckdb"),read_only=True) as db:
        rows=db.execute("""SELECT symbol, sha256, parquet_glob, json_extract_string(audit,'$.bars'),
                           json_extract_string(audit,'$.last')
                           FROM datasets WHERE market='US' AND bar_interval='1d' AND source='eodhd'
                             AND (symbol='SPY.US' OR json_extract_string(audit,'$.last')<='2024-11-26')
                           ORDER BY symbol, CAST(json_extract_string(audit,'$.bars') AS INTEGER) DESC,sha256""").fetchall()
    revisions={}
    for symbol,rev,path,n,last in rows:
        if symbol=="SPY.US" or (symbol in entries and symbol in ledger and n is not None and int(n)==ledger[symbol][1] and last==ledger[symbol][3]):
            revisions.setdefault(symbol,[rev,path])
    if "SPY.US" not in revisions:
        raise RuntimeError("Matched SPY price history missing")
    selected={symbol:{"revision":revisions[symbol][0],"path":revisions[symbol][1],"membership":value}
              for symbol,value in entries.items() if symbol in revisions}
    registration={"registered_utc":datetime.now(timezone.utc).isoformat(),"code_sha256":digest(Path(__file__)),
        "universe_sha256":digest(universe),"scope":"provisional development","dates":[START,SPLIT,END],
        "symbols":selected,"benchmark":revisions["SPY.US"],"strategy_grid":GRID,"positions":SLOTS,
        "costs":{"starting_cash_usd":CAPITAL,"side":COST,"per_fill":FEE,"turnover_participation":TURNOVER_CAP},
        "decision":"Rank positive trailing total return among prior-close index members above the 200-session SMA. Enter at the next open.",
        "ranking":"Maximum compounded training return. Final results show all 18 rules."}
    atomic_json(out/"plan.json",registration)
    return registration


def data(pattern,calendar):
    folder=Path(pattern).parent.parent
    files=[p for p in sorted(folder.glob("year=*/bars.parquet")) if 2013<=int(p.parent.name[5:])<=2024]
    if not files:
        raise ValueError(f"No development partitions for {folder}")
    raw=pd.read_parquet(files,columns=["session","open","close","adjusted_close","volume"])
    raw=raw[raw.session.isin(calendar)].set_index("session").sort_index()
    if raw.index.has_duplicates:
        raise ValueError("Duplicate trading dates")
    x=raw.reindex(calendar)
    p=x.adjusted_close/x.close
    opens=(x.open*p).to_numpy()
    closes=x.adjusted_close.to_numpy()
    turnover=(x.close*x.volume).rolling(20,min_periods=20).min().to_numpy()
    return opens,closes,turnover,{p.parent.name:digest(p) for p in files}


@njit
def simulate(opens, closes, room, score, trend, eligible, rotation, first, last, exit_style):
    cash=CAPITAL
    n=opens.shape[1]
    units=np.zeros(n); top=np.zeros(n); basis=np.zeros(n)
    last_price=np.zeros(n); missed=np.zeros(n,np.int32)
    peak=CAPITAL; dd=0.; sells=0; wins=0; fills=0; writeoffs=0
    nav=np.empty(last-first)
    for i in range(first,last):
        desired=np.zeros(n,np.bool_)
        if i>0 and (rotation[i] or i==first) and i<last-1:
            rank=np.argsort(score[i-1])
            found=0
            for k in range(n-1,-1,-1):
                j=rank[k]
                if np.isfinite(score[i-1,j]) and score[i-1,j]>0 and trend[i-1,j] and eligible[i-1,j]:
                    desired[j]=True
                    found+=1
                    if found==SLOTS:
                        break
        retired=np.zeros(n,np.bool_)
        marked=cash
        for j in range(n):
            if units[j]==0.:
                continue
            p=opens[i,j]
            if np.isfinite(p) and p>0:
                missed[j]=0
            else:
                missed[j]+=1
            cut=(i==last-1 or not eligible[i-1,j] or (rotation[i] and not desired[j]) or
                (exit_style==1 and not trend[i-1,j]) or
                (exit_style==2 and np.isfinite(closes[i-1,j]) and closes[i-1,j]<=top[j]*.9))
            if cut and np.isfinite(p) and p>0:
                proceeds=units[j]*p*(1-COST)-FEE
                cash+=proceeds
                marked+=proceeds
                wins+=int(proceeds>basis[j]);sells+=1;fills+=1
                units[j]=0.
                retired[j]=True
            elif missed[j]>=5 or (i==last-1 and not np.isfinite(p)):
                units[j]=0.
                sells+=1;writeoffs+=1
                retired[j]=True
            else:
                marked+=units[j]*(p if np.isfinite(p) and p>0 else last_price[j])
        if (rotation[i] or i==first) and i<last-1:
            slots=np.count_nonzero(units)
            for j in range(n):
                if slots>=SLOTS:
                    break
                p=opens[i,j]
                cap=room[i-1,j]*TURNOVER_CAP
                if desired[j] and not retired[j] and units[j]==0. and np.isfinite(p) and p>0 and np.isfinite(cap):
                    exposure=min(cash-FEE,marked/SLOTS-FEE,cap)
                    if exposure>=100.:
                        units[j]=exposure/(p*(1+COST))
                        basis[j]=exposure+FEE
                        cash-=basis[j]
                        top[j]=p
                        last_price[j]=p
                        slots+=1;fills+=1
        equity=cash
        for j in range(n):
            if units[j]>0.:
                price=closes[i,j]
                if np.isfinite(price) and price>0:
                    last_price[j]=price
                    top[j]=max(top[j],price)
                equity+=max(0.,units[j]*last_price[j]*(1-COST)-FEE)
        peak=max(peak,equity)
        dd=max(dd,1-equity/peak)
        nav[i-first]=equity
    return nav, dd, sells, wins, fills, writeoffs


def run(root,out):
    check(root)
    out.mkdir(parents=True,exist_ok=True)
    plan_path=out/"plan.json"
    plan=read(plan_path) if plan_path.exists() else freeze(root,out)
    if plan["code_sha256"]!=digest(Path(__file__)):
        raise RuntimeError("Model differs from frozen plan")
    cal=xc.get_calendar("XNYS",start="2013-01-01",end="2024-11-26").sessions
    dates=cal.strftime("%Y-%m-%d").to_numpy()
    ix=[int(np.searchsorted(dates,d)) for d in (START,SPLIT,END)]
    O,C,V,known=[],[],[],[]
    used={}
    for i,(symbol,entry) in enumerate(sorted(plan["symbols"].items())):
        if i%40==0:
            check(root)
        open_, close,vol,hashes=data(entry["path"],dates)
        if np.count_nonzero(np.isfinite(close))<126:
            continue
        member=np.zeros(len(dates),dtype=bool)
        for membership in entry["membership"]:
            begin=membership["start"]
            finish=membership["end"] or END
            if begin<finish:
                member|=(dates>=begin)&(dates<finish)
        if not member.any():
            continue
        O.append(open_);C.append(close);V.append(vol);known.append(member)
        used[symbol]={"revision":entry["revision"],"hashes":hashes}
    if len(used)<100:
        raise RuntimeError("Too few admitted index members")
    opens, closes, room=(np.ascontiguousarray(np.column_stack(frame)) for frame in (O,C,V))
    eligibility=np.ascontiguousarray(np.column_stack(known))
    close=pd.DataFrame(closes)
    trend=np.ascontiguousarray((close>close.rolling(200).mean()).to_numpy())
    r={n:np.ascontiguousarray((close/close.shift(n)-1).to_numpy()) for n in LOOKBACKS}
    rot={}
    for name,freq in (("weekly","W-FRI"),("monthly","M")):
        p=cal.to_period(freq)
        rot[name]=np.r_[False,p[1:]!=p[:-1]]
    bo,bc,_,bh=data(plan["benchmark"][1],dates)
    benchmark={}
    rows=[]
    for n,frequency,exit_style in GRID:
        row={"momentum_sessions":n,"rebalance":frequency,"exit":EXITS[exit_style]}
        for name,start,end in (("train",ix[0],ix[1]),("validation",ix[1],ix[2])):
            nav,dd,trades,wins,fills,loss=simulate(opens,closes,room,r[n],trend,eligibility,
                                                   rot[frequency],start,end,exit_style)
            un=(CAPITAL-FEE)/(bo[start]*(1+COST))
            base=np.r_[un*bc[start:end-1]*(1-COST)-FEE,un*bo[end-1]*(1-COST)-FEE]
            if not np.isfinite(nav).all() or not np.isfinite(base).all():
                raise RuntimeError("Invalid strategy or benchmark equity")
            peak=np.maximum.accumulate(np.r_[CAPITAL,base])[1:]
            bench={"net":float(base[-1]/CAPITAL-1),"drawdown":float((1-base/peak).max())}
            benchmark[name]=bench
            row[name]={"net":float(nav[-1]/CAPITAL-1),"final_usd":float(nav[-1]),"drawdown":float(dd),
                       "trades":int(trades),"win_rate":float(wins/trades) if trades else None,
                       "fills":int(fills),"unresolved_exit_writeoffs":int(loss),
                       "benchmark_delta":float(nav[-1]/CAPITAL-1-bench["net"])}
        rows.append(row)
    rows.sort(key=lambda row:-row["train"]["net"])
    atomic_json(out/"data_revision_evidence.json",{"symbols":used,"benchmark_files":bh})
    report={"scope":"provisional development","official_v2_evaluations":0,
            "verified_symbols":len(used),"candidate_accounts":len(rows),"benchmark":benchmark,
            "training_ranked":rows,"plan_sha256":digest(plan_path),
            "limitations":["Historical development periods with provider index membership reconstruction.",
                           "Dividend-adjusted fills and fractional units are approximations.",
                           "No assumed liquidation price when unavailable for five sessions or the final exit. Such positions are written off.",
                           "SPY baseline uses the same dates and costs. No reconciled VMM comparator or independent forward test."]}
    atomic_json(out/"report.json",report)
    print({"symbols":len(used),"candidates":len(rows),"leader":rows[0]},flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    run(args.root,args.out)
