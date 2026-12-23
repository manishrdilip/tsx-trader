"""Frozen VMM sizing validation and independently selected defence combinations."""
from argparse import ArgumentParser
import ctypes
import json
from pathlib import Path
import pickle

import numpy as np
import pandas as pd

from canada_successor_alias import apply_mattr_alias
from independent_engine import Cfg, run
from independent_run import digest, get_json, set_view, write_json
from independent_vmm import VMMReference
from replay_verified_canada import apply_cash_events

PERIODS={
    "2003-10":("2003-01-01","2010-12-31"),
    "2011-18":("2011-01-01","2018-12-31"),
    "2019-22":("2019-01-01","2022-12-31"),
    "2023-26":("2023-01-01","2026-11-30"),
}
DEVELOP=("2011-18","2019-22")
FEES=(.003,.0035,.004,.005)
INDEPENDENT={"xiu_sma200_5":("market",5),"xiu_sma200_10":("market",10),
             "position_cap_6":("cap",.06),"position_cap_8":("cap",.08),
             "trail_20":("trail",.20),"trail_24":("trail",.24),
             "vol_band_35":("vol_exit",.035),"vol_band_45":("vol_exit",.045)}
NEIGHBOR={k:list(INDEPENDENT)[i^1] for i,k in enumerate(INDEPENDENT)}
GOAL=.001
DD_TARGET=.20
DRAWS=6000
BLOCK=20


def load(archive):
    f=archive/"panel_CA.pkl"
    if digest(f)!=get_json(archive/"inputs_CA.json")["private_panel_sha256"]:
        raise ValueError("Panel checksum mismatch")
    with f.open("rb") as stream:
        panel=pickle.load(stream)
    panel.sector.update(get_json(archive/"sectors_CA.json"))
    apply_mattr_alias(panel)
    apply_cash_events(panel)
    return panel


def freeze(file,value):
    value=json.loads(json.dumps(value))
    if file.exists():
        if get_json(file)!=value:
            raise ValueError(f"Existing protocol mismatch {file}")
    else:
        write_json(file,value)


class SizedVMM(VMMReference):
    def __init__(self,panel,name):
        super().__init__(panel,name=name,index_symbol="XIU.TO")
        self.volatility_sizing=name.startswith("vol_base")
        chosen=name.partition("+")[2] or name
        self.mode,self.threshold=INDEPENDENT.get(chosen,("none",0))
        x=pd.Series(self.adj[:,self.index],index=self.dates)
        lag=x.lt(x.rolling(200,min_periods=200).mean()).astype(int)
        self.market_exit=(lag.rolling(int(self.threshold),min_periods=int(self.threshold)).sum()==self.threshold).to_numpy() if self.mode=="market" else None

    def volatility(self,d,symbol):
        i=self.dates.get_loc(d)
        p=self.adj[max(0,i-20):i+1,self.col[symbol]]
        if len(p)!=21 or not np.all(np.isfinite(p)&(p>0)):
            return None
        return float(np.std(np.diff(np.log(p)),ddof=1))

    def purchase_budget(self,d,symbol,equity):
        budget=super().purchase_budget(d,symbol,equity)
        if self.volatility_sizing:
            vol=self.volatility(d,symbol)
            if vol is None:
                return 0.
            budget*=min(1.,.018/max(.018,vol))
        if self.mode=="cap":
            budget=min(budget,self.threshold*equity)
        if self.mode=="vol_exit":
            vol=self.volatility(d,symbol)
            if vol is None or vol>=self.threshold*.75:
                return 0.
        return budget

    def exit_now(self,d,sym,position):
        if self.mode=="market" and self.market_exit[self.dates.get_loc(d)]:
            return True
        if self.mode=="trail":
            self._snapshot(d)
            price=self._close[self.col[sym]]
            if self._observed(price) and price<=max(self._peaks.get(sym,price),price)*(1-self.threshold):
                self._blocked.add(sym)
                return True
        if self.mode=="vol_exit" and (vol:=self.volatility(d,sym)) is not None and vol>=self.threshold:
            return True
        return super().exit_now(d,sym,position)


def logs(eq):
    return np.diff(np.log(np.r_[5000.,eq.to_numpy(dtype=float)]))


def interval(changes,alpha=.05):
    n=len(changes)
    rng=np.random.default_rng(20261223)
    starts=rng.integers(n,size=(DRAWS,(n+BLOCK-1)//BLOCK))
    offsets=np.arange(BLOCK)
    resampled=changes[(starts[:,:,None]+offsets)%n].reshape(DRAWS,-1)[:,:n].mean(axis=1)
    return list(np.expm1(np.quantile(resampled,[alpha/2,1-alpha/2])))


def metrics(curve,tape,audit,paired=None,alpha=.05):
    eq=curve.equity
    ret=logs(eq)
    weekly=eq.resample("W-FRI").last().dropna().diff().dropna()
    monthly=eq.resample("ME").last().dropna().pct_change().dropna()
    # Exclude first and last, potentially incomplete, calendar periods.
    weekly=weekly.iloc[:-1]
    monthly=monthly.iloc[:-1]
    peak=eq.cummax().clip(lower=5000.)
    last_high=-1
    longest=0
    for i,(balance,high) in enumerate(zip(eq,peak)):
        if balance>=high:
            longest=max(longest,i-last_high)
            last_high=i
    years=(eq.index[-1]-eq.index[0]).days/365.2425
    result=dict(ending_cad=float(eq.iloc[-1]),net_cad=float(eq.iloc[-1]-5000),sessions=len(eq),
                daily_geometric_net=float(np.expm1(ret.mean())),cagr=float((eq.iloc[-1]/5000)**(1/years)-1),
                max_drawdown=float((1-eq/peak).max()),longest_completed_peak_recovery_sessions=max(0,longest-1),
                current_underwater_sessions=len(eq)-1-last_high,longest_underwater_sessions=max(max(0,longest-1),len(eq)-1-last_high),
                positive_weeks=int((weekly>0).sum()),full_weeks=len(weekly),mean_weekly_cad=float(weekly.mean()),
                median_weekly_cad=float(weekly.median()),weeks_at_least_cad150=int((weekly>=150).sum()),
                worst_month=float(monthly.min()),worst_month_end=str(monthly.idxmin().date()),
                avg_capital_utilization=float((curve.invested/eq).mean()),trades=len(tape),
                return_ci=interval(ret,alpha),unresolved=len(audit["unresolved"]),
                total_fees=audit["fees"],slippage=audit["slippage"])
    if paired is not None:
        if not paired.index.equals(eq.index):
            raise ValueError("Paired dates differ")
        result["paired_diff_ci"]=interval(ret-logs(paired),alpha)
        result["paired_daily_diff"]=float(np.expm1((ret-logs(paired)).mean()))
    return result


def replay(view,win,name,fee):
    strategy=SizedVMM(view,name)
    return run(view,strategy,Cfg(fee=fee,max_pos=strategy.n,settlement_sessions=2,record_order_log=False),
               *PERIODS[win],actions=view.actions)


def cases_for(out,stage):
    if stage=="screen":
        return ("reference",*INDEPENDENT),DEVELOP,(FEES[0],),.05
    prior=get_json(out/"screen.json")
    refs={r["window"]:r for r in prior if r["case"]=="reference"}
    def score(name):
        cases=[r for r in prior if r["case"]==name]
        if len(cases)!=len(DEVELOP):
            raise ValueError("Independent screen is incomplete")
        # Predeclared: discard negative CAGR or any return below half matched baseline.
        valid=all(r["cagr"]>0 and r["daily_geometric_net"]>=.5*refs[r["window"]]["daily_geometric_net"] for r in cases)
        return (not valid,max(r["max_drawdown"] for r in cases),-sum(r["daily_geometric_net"] for r in cases),name)
    nominee=min(INDEPENDENT,key=score)
    eligible=not score(nominee)[0]
    cases=("reference","vol_base",f"vol_base+{nominee}",f"vol_base+{NEIGHBOR[nominee]}") if eligible else ("reference","vol_base")
    freeze(out/"COMBINATION_PREREGISTRATION.json",dict(cases=cases,defence=nominee if eligible else None,
           independent_sha256=digest(out/"screen.json"),fees=FEES,alpha=.05/8,
           significance="Eight comparisons: two fixed combinations against frozen sizing at four costs in 2023-26. Historical carryover, no marketing or prospective promotion.",
           requirements="0.10% per session; prefer <=20% DD; positive paired lower adjusted bound and consistent earlier positive returns; no unpriced terminal events."))
    return cases,tuple(PERIODS),FEES,.05/8


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("stage",choices=("screen","confirm"))
    ap.add_argument("--archive",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    args=ap.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    if hasattr(ctypes,"windll"):
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
    freeze(args.out/"PROTOCOL.json",dict(windows=PERIODS,selection=DEVELOP,fees=FEES,capital=5000,
           base_volatility="20 trading-session sample SD of log total returns; new risk budget scaled by min(1, 1.8%/vol)",
           defend=INDEPENDENT,selection_rule="Find minimum worst drawdown across independent 2011-18 and 2019-22, conditional on positive CAGR and >=50% of matched baseline net/session in each. Break ties on net return then name.",
           paired_bootstrap={"block":BLOCK,"draws":DRAWS},
           input=digest(args.archive/"inputs_CA.json"),code=digest(Path(__file__))))
    cases,windows,fees,alpha=cases_for(args.out,args.stage)
    archive=load(args.archive)
    result=[]
    root=args.out/args.stage
    root.mkdir(exist_ok=True)
    for win in windows:
        view=set_view(archive,PERIODS[win][1])
        for fee in fees:
            cache={}
            for name in cases:
                key=f"{win}__{fee:g}__{name}"
                rowfile=root/f"{key}.json"
                curvefile=root/f"{key}.parquet"
                if rowfile.exists() and curvefile.exists():
                    row=get_json(rowfile)
                    curve=pd.read_parquet(curvefile)
                else:
                    curve,tape,audit=replay(view,win,name,fee)
                    paired=cache.get("vol_base" if "+" in name else "reference")
                    row=dict(window=win,case=name,fee=fee,**metrics(curve,tape,audit,paired,alpha))
                    tmp=curvefile.with_suffix(".tmp")
                    curve.to_parquet(tmp)
                    tmp.replace(curvefile)
                    write_json(rowfile,row)
                cache[name]=curve.equity
                result.append(row)
                write_json(args.out/f"{args.stage}.json",result)
                print(win,fee,name,round(row["daily_geometric_net"]*100,5),round(row["max_drawdown"]*100,3),flush=True)


if __name__=="__main__":
    main()
