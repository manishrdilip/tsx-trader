"""Independently rebuild the saved CAD execution ledger from order tape and raw bars."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from math import floor, isfinite
from pathlib import Path
import gzip
import json
import sqlite3

import numpy as np
import pandas as pd

from canada_successor_alias import EFFECTIVE, PRIOR, SUCCESSOR
from independent_run import digest, get_json, write_json
from vmm_volatility_validation import load, metrics

FEE=.003
STALE=20
SETTLE=2


def tier(dollar_volume):
    for minimum,rate in [(5e6,.0005),(1e6,.001),(2e5,.0025)]:
        if dollar_volume>=minimum:
            return rate
    return .006 if isfinite(dollar_volume) else .01


def known(v):
    return isfinite(v) and v>0


def actions(panel,days):
    schedule=defaultdict(list)
    def add(day,kind,op):
        day=pd.Timestamp(day).normalize()
        if days[0]<=day<=days[-1]:
            schedule[days.searchsorted(day)].append((day,kind,op))
    for x in panel.actions.splits:
        add(x.date,"split",x)
    for x in panel.actions.dividends:
        add(x.ex_date,"ex",x)
        if x.pay_date is not None:
            add(x.pay_date,"pay",x)
    for x in panel.actions.terminals:
        add(x.date,"terminal",x)
    for event in schedule.values():
        event.sort(key=lambda v:v[0])
    return schedule


def compare_raw(lab,orders):
    vault=lab/"data-vault"
    lookups=defaultdict(list)
    errors=[]
    with sqlite3.connect((vault/"manifest.sqlite3").as_uri()+"?mode=ro",uri=True) as db:
        def record(file):
            with gzip.open(vault/file,"rt",encoding="utf8") as stream:
                return json.load(stream)["data"]
        def ticker(o):
            return SUCCESSOR if o["sym"]==PRIOR and pd.Timestamp(o["date"])>=EFFECTIVE else o["sym"]
        symbols={ticker(o) for o in orders}
        for symbol in symbols:
            keys=("daily_TO_active/"+symbol,"daily_TO_delisted/"+symbol,"daily_reference/"+symbol,"daily_final_reference/"+symbol)
            for file, in db.execute("select file from files where id in (?,?,?,?) and status='saved'",keys):
                for bar in record(file):
                    lookups[(symbol,bar["date"])].append(bar.get("open"))
        for file, in db.execute("select file from files where id='final_exchange_session/TO' and status='saved'"):
            for bar in record(file):
                lookups[(bar["code"]+".TO",bar["date"])].append(bar.get("open"))
    counts=Counter()
    for o in orders:
        if o["status"]!="filled":
            continue
        values=lookups[(ticker(o),o["date"])]
        ok=any(v is not None and abs(v-o["price"])<1e-4 for v in values)
        label="match" if ok else "different" if values else "not_in_direct_vault_symbol"
        counts[label]+=1
        if not ok:
            errors.append(dict(symbol=o["sym"],date=o["date"],reason=label))
    return dict(counts),errors


def reconstruct(panel,saved,tape,audit):
    days=saved.index
    source=defaultdict(list)
    for o in audit["orders"]:
        source[pd.Timestamp(o["date"])].append(o)
    schedule=actions(panel,days)
    cash=5000.
    stock={}
    settlement=defaultdict(float)
    claims={}
    rebuilt=[]
    closed=[]
    costs=Counter()
    exceptions=[]
    fill_rows=[]
    for i,day in enumerate(days):
        cash+=settlement.pop(i,0.)
        for _,kind,x in schedule[i]:
            h=stock.get(x.sym)
            if kind=="pay":
                cash+=claims.pop(x.event_id,0.)
            elif h is not None and kind=="ex":
                claims[x.event_id]=h["shares"]*x.per_share
                h["dividend"]+=claims[x.event_id]
                costs["declared_dividends"]+=claims[x.event_id]
            elif h is not None and kind=="split":
                total=h["shares"]*x.ratio
                whole=floor(total+1e-9)
                fractional=total-whole
                h["shares"]=whole
                h["mark"]/=x.ratio
                if fractional>1e-8:
                    if x.cash_in_lieu:
                        credit=fractional*x.cash_in_lieu
                        cash+=credit
                        h["cil"]+=credit
                    else:
                        exceptions.append(("unpriced_fraction",x.sym,str(day.date())))
                if not whole:
                    closed.append((x.sym,h["day"],day,h["dividend"]+h["cil"]-h["debit"]))
                    stock.pop(x.sym)
            elif h is not None and kind=="terminal":
                credit=h["shares"]*(x.cash_per_share or 0.)
                cash+=credit
                closed.append((x.sym,h["day"],day,credit+h["dividend"]+h["cil"]-h["debit"]))
                stock.pop(x.sym)
                if x.cash_per_share is None:
                    exceptions.append(("unknown_terminal",x.sym,str(day.date())))
        for o in source[day]:
            s=o["sym"]
            raw=float(panel.raw_open.at[day,s])
            if o["status"]!="filled":
                if o["status"]=="no_valid_open" and known(raw):
                    raise AssertionError("Nonfill disagrees with raw open")
                continue
            signal=pd.Timestamp(o["signal"])
            if not signal<day or not known(raw) or abs(raw-o["price"])>1e-6 or int(o["quantity"])!=o["quantity"] or o["quantity"]<=0:
                raise AssertionError("Execution differs from admitted raw open or chronology")
            q=o["quantity"]
            slip=tier(float(panel.dvol20.at[signal,s]))
            buy=o["side"]=="buy"
            gross=q*raw*(1+slip if buy else 1-slip)
            fee=gross*FEE
            costs["fees"]+=fee
            costs["slippage"]+=q*raw*slip
            if buy:
                if s in stock or cash+1e-7<gross+fee:
                    raise AssertionError("Duplicate position or purchase exceeded settled CAD")
                cash-=gross+fee
                stock[s]=dict(shares=q,day=day,mark=raw,age=0,debit=gross+fee,dividend=0.,cil=0.,entry_fee=fee,entry_px=raw)
            else:
                hold=stock.pop(s)
                assert q==hold["shares"]
                settlement[i+SETTLE]+=gross-fee
                closed.append((s,hold["day"],day,gross-fee+hold["dividend"]+hold["cil"]-hold["debit"]))
                match=tape[(tape.sym==s)&(tape.entry==hold["day"])&(tape.exit==day)]
                assert len(match)==1
                trade=match.iloc[0]
                assert abs(trade.entry_fee-hold["entry_fee"])<1e-7 and abs(trade.exit_fee-fee)<1e-7
                assert abs(trade.entry_px-hold["entry_px"])<1e-6 and abs(trade.exit_px-raw)<1e-6
            fill_rows.append(dict(date=day,symbol=s,side=o["side"],shares=q,raw_open=raw,fees=fee,
                                  settled_cash_after=cash,pending=sum(settlement.values())))
        invested=0.
        stale=0
        if i==len(days)-1:
            for s in stock:
                exceptions.append(("unpriced_final",s,str(day.date())))
            stale=len(stock)
        else:
            for s,h in stock.items():
                end=float(panel.raw_close.at[day,s])
                if known(end):
                    h["mark"],h["age"]=end,0
                else:
                    h["age"]+=1
                    stale+=1
                if h["age"]<STALE:
                    invested+=h["shares"]*h["mark"]
        pending=sum(settlement.values())
        receivables=sum(claims.values())
        rebuilt.append((cash+invested+receivables+pending,invested,5000.,cash,receivables,pending,stale))
    actual=pd.DataFrame(rebuilt,index=days,columns=saved.columns)
    errors=(actual-saved).abs().max().to_dict()
    assert max(errors.values())<1e-6,errors
    assert len(closed)==len(tape)
    for s,entry,exit,pnl in closed:
        match=tape[(tape.sym==s)&(tape.entry==entry)&(tape.exit==exit)]
        assert len(match)==1 and abs(match.iloc[0].pnl-pnl)<1e-6
    for k in ("fees","slippage"):
        assert abs(costs[k]-audit[k])<1e-6
    return actual,pd.DataFrame(fill_rows),dict(max_absolute_errors=errors,exceptions=exceptions,totals=dict(costs),
                 closes=len(closed),sessions=len(days),outstanding_lots={s:h["shares"] for s,h in stock.items()})


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("--lab",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    args=ap.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    original=args.lab/"results/vmm-risk-position-v2/later/0.003/volatility_cap"
    archive=args.lab/"results/graham-independent-audit-v3"
    panel=load(archive)
    book=get_json(original/"execution.json")
    saved=pd.read_parquet(original/"equity.parquet")
    tape=pd.read_parquet(original/"trades.parquet")
    curve,orders,info=reconstruct(panel,saved,tape,book)
    direct,missing=compare_raw(args.lab,book["orders"])
    orders.to_parquet(args.out/"LOCAL_RECONCILED_FILLS.parquet")
    curve.to_parquet(args.out/"LOCAL_RECONCILED_EQUITY.parquet")
    matched=curve.loc[:"2026-11-27"]
    n=len(matched)
    result=dict(status="PASS_SIMULATED_LEDGER",fill_count=len(orders),direct_open_matches=direct,unmatched_raw=missing,
               geometric_to_nov27=(matched.equity.iloc[-1]/5000)**(1/n)-1,nov27_ending_cad=matched.equity.iloc[-1],
               full_window=metrics(curve,tape,book),input_hashes={p.name:digest(p) for p in original.iterdir() if p.is_file()},**info)
    write_json(args.out/"RECONCILIATION.json",result)
    print(json.dumps(result,default=str))


if __name__=="__main__":
    main()
