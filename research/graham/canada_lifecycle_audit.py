"""Read-only Canadian data-vault corporate-action and saved-ledger audit."""
from argparse import ArgumentParser
from collections import Counter,defaultdict
from datetime import date
import gzip
import hashlib
import json
from pathlib import Path
import pickle
import sqlite3

import pandas as pd
from independent_run import digest,get_json,write_json
from replay_verified_canada import EVENTS

GROUPS=tuple(f"{kind}_{venue}_{state}" for kind in ("daily","splits","dividends")
             for venue in ("TO","V") for state in ("active","delisted"))
EXPOSURE=("graham-independent-audit-v1","graham-independent-audit-v2","graham-independent-audit-v3",
          "vmm-risk-position-v2","vmm-exit-sizing-v1","vmm-entry-risk-v1")


def payload(vault,row):
    uid,file,want=row
    data=(vault/file).read_bytes()
    if hashlib.sha256(data).hexdigest()!=want:
        raise ValueError("archive checksum mismatch")
    body=json.loads(gzip.decompress(data))
    if body.get("id")!=uid or not isinstance(body.get("data"),list):
        raise ValueError("archive identity or shape mismatch")
    return body["data"]


def scan(lab,out):
    vault=lab/"data-vault"
    with sqlite3.connect((vault/"manifest.sqlite3").as_uri()+"?mode=ro",uri=True) as conn:
        marks=",".join("?"*len(GROUPS))
        raw=conn.execute(f"select id,file,sha256,status,group_name,first_date,last_date from files where group_name in ({marks}) order by id",GROUPS).fetchall()
        inserts=conn.execute("select id,file,sha256 from files where id in ('universe/TO_delisted','universe/V_delisted') and status='saved'").fetchall()
    group=Counter((r[4],r[3]) for r in raw)
    stats=Counter()
    errors=[]
    daily=[]
    details=[]
    valid_actions=defaultdict(Counter)
    for uid,f,sha,status,g,first,last in raw:
        if status!="saved":
            continue
        symbol=uid.split("/",1)[1]
        try:
            rows=payload(vault,(uid,f,sha))
        except (OSError,ValueError,TypeError) as ex:
            errors.append(dict(id=uid,kind=type(ex).__name__))
            continue
        stats[g+"_files"]+=1
        stats[g+"_rows"]+=len(rows)
        if g.startswith("daily"):
            ds=[r.get("date") for r in rows if r.get("date")]
            dup=len(ds)-len(set(ds))
            if dup:
                stats["daily_duplicate_date_rows"]+=dup
            daily.append(dict(symbol=symbol,listing_bucket=g,first_observed=min(ds) if ds else first,
                              last_observed=max(ds) if ds else last,rows=len(rows),duplicate_dates=dup))
        else:
            previous={}
            for r in rows:
                day=r.get("date")
                if not day:
                    stats["action_missing_effective_day"]+=1
                    continue
                split=g.startswith("splits")
                value=r.get("split") if split else r.get("value")
                logical=(day,value,r.get("paymentDate",""))
                if logical in previous:
                    stats["duplicate_action_rows"]+=1
                previous[logical]=True
                key="split" if split else "cash_dividend_feed"
                valid_actions[symbol][key]+=1
                if not split:
                    pay=r.get("paymentDate") or r.get("payment_date")
                    if not pay:
                        stats["dividend_rows_missing_pay_date"]+=1
                    if r.get("currency") not in ("CAD","",None):
                        stats["dividend_rows_other_reported_currency"]+=1
                # Split/dividend feeds do not identify successor instruments or terminal consideration.
    delisted=set()
    for item in inserts:
        suffix=item[0].split("/")[1].split("_")[0]
        delisted.update(f"{str(r.get('Code')).upper()}.{suffix}" for r in payload(vault,item)
                        if str(r.get("Type","")).lower()=="common stock")
    source=lab/"results/graham-independent-audit-v3/panel_CA.pkl"
    assert digest(source)==get_json(source.with_name("inputs_CA.json"))["private_panel_sha256"]
    with source.open("rb") as f:
        panel=pickle.load(f)
    verified={x.symbol for x in EVENTS}
    original={x.sym for x in panel.actions.terminals if x.cash_per_share is not None}
    documented=verified|original
    watch=[]
    for row in daily:
        sym=row["symbol"]
        if sym in delisted or row["listing_bucket"].endswith("delisted"):
            watch.append(dict(**row,in_common_delisted_catalog=sym in delisted,
                processed_cash_terminal=sym in documented,split_rows=valid_actions[sym]["split"],
                dividend_rows=valid_actions[sym]["cash_dividend_feed"],
                lifecycle="documented_cash_terms" if sym in documented else "cessation_terms_unresolved"))
    counts=Counter()
    by_symbol=defaultdict(set)
    records=[]
    for bucket in EXPOSURE:
        for path in (lab/"results"/bucket).rglob("execution.json"):
            evidence=get_json(path)
            if not isinstance(evidence,dict) or evidence.get("listing_currency","CAD")!="CAD":
                continue
            counts["execution_ledgers_read"]+=1
            for row in evidence.get("unresolved",[]):
                reason=str(row.get("reason") or "unclassified")
                sym=str(row.get("symbol"))
                day=str(row.get("date"))
                counts["issue_rows"]+=1
                counts[reason]+=1
                if reason in {"no_final_open","unpriced_split_fraction","unknown_terminal"} or "terminal" in reason:
                    by_symbol[sym].add((reason,day))
                records.append(dict(symbol=sym,date=day,reason=reason,ledger=path.relative_to(lab).as_posix()))
    result={"objects":[{"group":k,"status":s,"count":n} for (k,s),n in sorted(group.items())],
        "row_counts":dict(stats),"integrity_failures":len(errors),"delisted_common_catalog":len(delisted),
        "delisted_price_objects_in_scope":len(watch),"delisted_unique_symbols_in_scope":len({r["symbol"] for r in watch}),
        "delisted_unique_common_names_with_price_objects":len({r["symbol"] for r in watch if r["in_common_delisted_catalog"]}),
        "terminal_terms_processed_by_prior_panel_or_cash_patch":len(documented),
        "delisted_price_symbols_lacking_processed_cash_terms":len({r["symbol"] for r in watch if not r["processed_cash_terminal"]}),
        "panel_action_counts":{k:len(getattr(panel.actions,k)) for k in ("splits","dividends","terminals","reviews")},
        "saved_ledger_scan":dict(counts),"terminal_or_fraction_symbols_in_saved_ledgers":len(by_symbol),
        "data_limits":"Saved objects and known local ledgers only. Last dated bar and delisted flag are detection leads, not a legal terminal date or recovery. No assumed recovery."}
    pd.DataFrame(daily).to_parquet(out/"LOCAL_OBJECT_COVERAGE.parquet",index=False)
    pd.DataFrame(watch).to_parquet(out/"LOCAL_TERMINAL_REVIEW.parquet",index=False)
    pd.DataFrame(records).to_parquet(out/"LOCAL_EXPOSED_LEDGER_ISSUES.parquet",index=False)
    write_json(out/"DATA_INTEGRITY.json",result)
    write_json(out/"LOCAL_INTEGRITY_EXCEPTIONS.json",errors)
    print(json.dumps(result),flush=True)
    top=Counter(r["symbol"] for r in records if r["reason"] in ("no_final_open","unpriced_split_fraction"))
    print(top.most_common(20),flush=True)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("--lab",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    scan(args.lab,args.out)
