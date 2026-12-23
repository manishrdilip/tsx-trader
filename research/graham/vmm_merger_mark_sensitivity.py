"""Value the missing ASCU consideration without changing the archived strategy path."""
import argparse
import gzip
import json
from math import floor
from pathlib import Path
import sqlite3

import pandas as pd
from independent_run import get_json,write_json

PUBLIC=["https://www.sec.gov/Archives/edgar/data/1322422/000106299326003325/exhibit99-1.htm",
        "https://www.sec.gov/Archives/edgar/data/1322422/000106299326001351/exhibit99-2.htm",
        "https://www.stockwatch.com/News/Item/Z-C%21ASCU-3836137/C/ASCU"]

def raw(vault,symbol):
    batch={}
    with sqlite3.connect((vault/"manifest.sqlite3").as_uri()+"?mode=ro",uri=True) as db:
        for ident in ("daily_TO_active/"+symbol,"daily_TO_delisted/"+symbol,"daily_final_reference/"+symbol,"final_exchange_session/TO"):
            row=db.execute("select file from files where id=? and status='saved'",(ident,)).fetchone()
            if row is None:
                continue
            with gzip.open(vault/row[0],"rt",encoding="utf8") as f:
                for bar in json.load(f)["data"]:
                    if "code" not in bar or bar["code"]==symbol.split(".")[0]:
                        batch[bar["date"]]=bar
    return pd.DataFrame.from_dict(batch,orient="index").sort_index()

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--lab",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args()
    root=a.lab/"results/vmm-risk-position-v2/later/0.003/volatility_cap"
    curve=pd.read_parquet(root/"equity.parquet")
    audit=get_json(root/"execution.json")
    unresolved=next(x for x in audit["unresolved"] if x["symbol"]=="ASCU.TO")
    qty=unresolved["shares"]
    whole=floor(qty*.242)
    vault=a.lab/"data-vault"
    ascu=raw(vault,"ASCU.TO")
    hbm=raw(vault,"HBM.TO")
    dates=curve.index.strftime("%Y-%m-%d").tolist()
    valid=ascu.reindex(dates)["close"]
    old=valid.ffill(limit=19).fillna(0)*qty
    old.iloc[-1]=0.
    start="2026-06-25"
    sale="2026-06-26"
    sale_mark=whole*float(hbm.at[sale,"open"])*(1-.003)*(1-.0005)
    marks=hbm.reindex(dates)["close"]
    hold=whole*marks
    outcomes={}
    for case in ("hypothetical_sale_at_second_open","retain_successor_until_mark"):
        trail=curve.equity.copy()
        for i,day in enumerate(dates):
            if day<start:
                continue
            if pd.isna(hold.iloc[i]):
                raise ValueError(f"No documented successor mark for {day}")
            replacement=sale_mark if case.startswith("hypothetical") and day>=sale else hold.iloc[i]
            trail.iloc[i]+=replacement-old.iloc[i]
        end=trail.loc[:"2026-11-27"]
        outcomes[case]=dict(final_value_nov27=float(end.iloc[-1]),daily_net_nov27=(end.iloc[-1]/5000)**(1/len(end))-1,
                            max_drawdown=float((1-end/end.cummax().clip(lower=5000)).max()))
    write_json(a.out/"MERGER_SENSITIVITY.json",dict(public_terms=PUBLIC,unit_ratio=.242,converted_lots=1,
        assumption="Whole-share successor at published marks or hypothetical second opening sale; no reinvestment, no claim of broker receipt or executable fill.",
        modeled_one_lot_sale_net_cad=sale_mark,results=outcomes))
    print(outcomes)

if __name__=="__main__":
    main()
