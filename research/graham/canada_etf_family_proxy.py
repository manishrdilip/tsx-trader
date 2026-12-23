"""Frozen Canadian ETF price-proxy studies with a fail-closed lifecycle ledger."""
from argparse import ArgumentParser
from collections import defaultdict
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
import json

import numpy as np
import pandas as pd

from independent_data import LocalData
import independent_engine as engine
from independent_actions import validate_corporate_actions
from independent_run import digest,write_json
from vmm_volatility_validation import metrics, freeze

SECTORS=("XEG.TO","XFN.TO","XMA.TO","XIT.TO","XRE.TO","XUT.TO","XST.TO","XHC.TO")
BENCH="XIU.TO"
WINDOWS={"2011-18":("2011-01-01","2018-12-31"),"2019-22":("2019-01-01","2022-12-31"),
         "2023-26":("2023-01-01","2026-11-27")}
FEES=(.003,.005)
RULES={"sector_6m":("relative",126,0),"sector_12_1":("relative",252,21),
       "reversal_4_3":("reversal",.04,3),"reversal_6_5":("reversal",.06,5)}
ALPHA=.05/(len(FEES)*len(RULES)*len(WINDOWS))

class UnknownLifecycle(RuntimeError):
    pass

class StrictBook(engine._Book):
    """Abort at unsupported terminal valuation. No zero-recovery P&L is recorded."""
    def mark(self,day,row,columns,fx):
        for symbol in self.ledger.shares:
            if not engine.Ledger.valid(row[columns[symbol]]) and self.mark_gap.get(symbol,0)+1>=self.cfg.stale_mark_sessions:
                raise UnknownLifecycle("Stale position exceeds mark deadline")
        return super().mark(day,row,columns,fx)

    def _split(self,action,day,fx):
        expected=self.ledger.shares[action.sym]*action.ratio
        if abs(expected-round(expected))>1e-8 and not engine.Ledger.valid(action.cash_in_lieu):
            raise UnknownLifecycle("Unpriced split fraction")
        return super()._split(action,day,fx)

    def _terminal(self,action,day,fx):
        if action.cash_per_share is None:
            raise UnknownLifecycle("Terminal cash or successor terms missing")
        return super()._terminal(action,day,fx)

    def apply_actions(self,day,events,fx):
        if any(kind=="review" and a.sym in self.ledger.shares for kind,a in events):
            raise UnknownLifecycle("Open position affected by unverified action")
        return super().apply_actions(day,events,fx)

    def quarantine_final(self,symbol,day):
        raise UnknownLifecycle("Final opening print unavailable")


def data(lab):
    sym=(*SECTORS,BENCH)
    dividends,splits,raw,meta=[],[],{},{}
    with LocalData(lab) as source:
        for s in sym:
            b=source.bars(s,"2008-01-01","2026-11-27")
            a=source.actions(s,"2008-01-01","2026-11-27")
            if any(x["status"] not in ("saved","empty") for x in a["coverage"].values()):
                raise ValueError("Missing provider action files for fixed ETF set")
            raw[s]=b
            for x in a["splits"]:
                splits.append(engine.Split(pd.Timestamp(x["date"]),s,x["ratio"]))
            for j,x in enumerate(a["dividends"]):
                if x["currency"]!="CAD" or x["amount"]<=0:
                    raise ValueError("Unverified ETF cash amount or reporting currency")
                dividends.append(engine.Dividend(pd.Timestamp(x["date"]),s,f"{s}:{j}",x["amount"],
                    pd.Timestamp(x["payment_date"]) if x["payment_date"] else None))
            meta[s]=dict(sources=[x.get("sha256") for x in b.attrs["sources"]],
                         split_sha=a["coverage"]["splits"].get("sha256"),
                         dividend_sha=a["coverage"]["dividends"].get("sha256"))
    dates=raw[BENCH].index
    raw_open=pd.DataFrame({s:x.open.reindex(dates) for s,x in raw.items()})
    close=pd.DataFrame({s:x.close.reindex(dates) for s,x in raw.items()})
    adj=pd.DataFrame({s:x.adjusted_close.reindex(dates) for s,x in raw.items()})
    dollars=pd.DataFrame()
    for s,b in raw.items():
        scale=np.ones(len(dates))
        for split in splits:
            if split.sym==s:
                scale[dates<split.date]*=split.ratio
        dollars[s]=(b.close.reindex(dates)*b.volume.reindex(dates)/scale).rolling(20,min_periods=15).median()
    p=SimpleNamespace(dates=dates,raw_open=raw_open,raw_close=close,adj=adj,dvol20=dollars,mkt="CA",div_history={},
                      actions=engine.Actions(tuple(splits),tuple(dividends)))
    check=validate_corporate_actions(p)
    return p,meta,dict(check.counts,missing_payment_dates=sum(x.pay_date is None for x in p.actions.dividends))


class Strategy:
    def __init__(self,p,name):
        self.p,self.name=p,name
        self.daily_exits=False
        self.keep_until_exit=False
        self.n=2
        if name in RULES:
            self.family,self.arg,self.hold=RULES[name]
        else:
            self.family="xiu"
            self.n=1
        if self.family=="relative":
            raw=p.adj.shift(self.hold)/p.adj.shift(self.arg)-1
            self.rank=raw.sub(raw[BENCH],axis=0)
        elif self.family=="reversal":
            raw=p.adj/p.adj.shift(5)-1
            self.rank=raw.sub(raw[BENCH],axis=0)
            self.market=p.adj[BENCH]>p.adj[BENCH].rolling(200,min_periods=200).mean()
            self.daily_exits=self.keep_until_exit=True

    def decision_days(self,dates):
        if self.family=="xiu":
            # Signal on the preceding close so the benchmark buys the first valid test session's open.
            # The engine starts inside the window; its earliest reachable fill is the second opening.
            return {dates[0]}
        if self.family=="relative":
            return {days[-1] for _,days in pd.Series(dates,index=dates).groupby(dates.to_period("M"))}
        return set(dates)

    def decide(self,d,held):
        if self.family=="xiu":
            return (BENCH,)
        scores=self.rank.loc[d,list(SECTORS)]
        # Exclude missing past quotes and thin sessions using only data visible on signal day.
        size=self.p.dvol20.loc[d,scores.index]
        valid=scores.index[(size>=1e6)&np.isfinite(scores)]
        if self.family=="relative":
            rank=scores.loc[valid].nlargest(2)
            return tuple(rank[rank>0].index)
        if not self.market.loc[d]:
            return tuple(sorted(held))
        rank=scores.loc[valid].nsmallest(2)
        return tuple(sorted(held))+tuple(x for x in rank[rank<=-self.arg].index if x not in held)

    def purchase_budget(self,d,symbol,equity):
        return equity/self.n

    def exit_now(self,d,symbol,position):
        return self.p.dates.get_loc(d)-self.p.dates.get_loc(position["entry_date"])+1>=self.hold


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("--lab",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    freeze(a.out/"ETF_PREREGISTRATION.json",dict(cases=RULES,symbols=[*SECTORS,BENCH],windows=WINDOWS,
           fees=FEES,cash=5000,settlement_sessions=2,alpha=ALPHA,code=digest(Path(__file__)),
           hypothesis={"relative":"Persistent sector-level repricing creates intermediate continuation after diversification.",
                       "reversal":"Temporary uncompensated sell pressure could reverse in liquid sector baskets."},
           inference="24 historical candidate/cost/window comparisons versus matched XIU. Bonferroni; all periods are development. No promotion from this protocol.",
           acceptance="0.1% geometric per session, preferably <=20% drawdown, positive adjusted paired interval in every window; prospective fills required.",
           next_step="Only allocate across independently profitable families after adjusted cross-period gates clear. No combination grid before this.",
           execution="Whole shares, CAD, no leverage. Simulated next-open print, no verified book. Cash payouts only on documented pay dates, missing assets block results."))
    p,meta,action_stats=data(a.lab)
    write_json(a.out/"ETF_INPUTS.json",dict(sources=meta,action_audit=action_stats))
    base=engine._Book
    engine._Book=StrictBook
    rows=[]
    try:
        for window,(lo,hi) in WINDOWS.items():
            for fee in FEES:
                reference=None
                for name in ("XIU",*RULES):
                    case=Strategy(p,name)
                    try:
                        eq,tape,detail=engine.run(p,case,engine.Cfg(fee=fee,max_pos=case.n,settlement_sessions=2,
                            min_dvol=1e6,record_order_log=True),lo,hi,actions=p.actions)
                    except UnknownLifecycle as ex:
                        rows.append(dict(window=window,fee=fee,case=name,status="INCONCLUSIVE",reason=str(ex)))
                        continue
                    if name=="XIU":
                        reference=eq.equity
                    result=metrics(eq,tape,detail,reference if name!="XIU" else None,ALPHA)
                    result["turnover_annual"]=detail["turnover_gross"]/eq.equity.mean()/(len(eq)/252)
                    result["unpaid_distribution_receivable_count"]=len(detail["unpaid_dividend_receivables"])
                    row=dict(window=window,fee=fee,case=name,status="DEVELOPMENT_PROXY",**result)
                    stem=f"LOCAL_{window}_{fee:g}_{name}"
                    eq.to_parquet(a.out/(stem+"_equity.parquet"))
                    tape.to_parquet(a.out/(stem+"_trades.parquet"))
                    rows.append(row)
                    print(window,fee,name,round(result["daily_geometric_net"]*100,5),round(result["max_drawdown"]*100,3),flush=True)
    finally:
        engine._Book=base
    write_json(a.out/"ETF_RESULTS.json",rows)

if __name__=="__main__":
    main()
