"""US calendar and forecast vintage collection only. Never makes predictions or orders."""
from argparse import ArgumentParser
from contextlib import closing
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
import sys

from audit import P,persist,protocol_sha256,region,rows,valuable


def stable(obj):
    return json.dumps(obj,sort_keys=True,separators=(",",":"),allow_nan=False)


def snapshot(db,d,source,key,params,container):
    epoch=d.now().strftime("%Y-%m-%dT%H:")+("00" if d.now().minute<30 else "30") if key=="calendar" else d.now().strftime("%Y-%m-%d")
    pk=key+":"+epoch
    old=db.execute("select 1 from fetches where id=? and http=200",(pk,)).fetchone()
    if old:
        return
    status,_,payload,error,at=d.call(source,params)
    if status!=200 or not isinstance(payload,dict) or container not in payload or not isinstance(payload[container],list):
        db.execute("insert or ignore into fetches values(?,?,?,?,?,?)",(pk+":"+at.isoformat(),key,at.isoformat(),status,None,error or "response_not_admitted"))
        db.commit()
        return
    items=[]
    day=at.astimezone(d.ET).date().isoformat()
    for raw in rows(payload,container):
        for item in raw if isinstance(raw,list) else [raw]:
            if not isinstance(item,dict) or region(item.get("code"))!="US":
                continue
            if key=="calendar" and (str(item.get("report_date",""))<=day or item.get("actual") is not None):
                continue
            if key=="trends" and str(item.get("date",""))<day:
                continue
            items.append(item)
    body=stable(items)
    with db:
        db.execute("insert or ignore into fetches values(?,?,?,?,?,?)",(pk,key,at.isoformat(),200,body,hashlib.sha256(body.encode()).hexdigest()))


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("--lab",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    args=ap.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    sys.path.insert(0,str(args.lab/"prospective-canada-v1/data-ops"))
    import eodhd as d
    t=d.now()
    day=t.astimezone(d.ET).date()
    with closing(sqlite3.connect(args.out/"LOCAL_US_VINTAGES.sqlite3",timeout=15)) as db:
        db.executescript("""pragma journal_mode=WAL; pragma synchronous=FULL;
         create table if not exists fetches(id text primary key, route text, utc text, http int, raw text, integrity text);
         create table if not exists protocol(id integer primary key, sha text not null);
         create trigger if not exists no_edit before update on fetches begin select raise(abort,'append-only'); end;
         create trigger if not exists no_del before delete on fetches begin select raise(abort,'append-only'); end;""")
        sha=protocol_sha256()
        db.execute("insert or ignore into protocol values(1,?)",(sha,))
        if db.execute("select sha from protocol where id=1").fetchone()[0]!=sha:
            raise ValueError("Admission protocol changed")
        db.commit()
        snapshot(db,d,"calendar/earnings","calendar",{"from":str(day),"to":str(day+timedelta(days=45))},"earnings")
        snapshot(db,d,"calendar/trends","trends",{"symbols":",".join(s for s in P["observation"]["us"] if s!="SPY.US")},"trends")
        latest={}
        for label in ("calendar","trends"):
            row=db.execute("select utc,raw from fetches where route=? and http=200 order by utc desc limit 1",(label,)).fetchone()
            if row:
                facts=json.loads(row[1])
                latest[label]=dict(receipt_utc=row[0],rows=len(facts),
                    estimates=sum(valuable(x.get("estimate")) for x in facts) if label=="calendar" else sum(x.get("earningsEstimateAvg") not in (None,"") for x in facts),
                    revenue_estimates=sum(x.get("revenueEstimateAvg") not in (None,"") for x in facts),
                    explicit_estimate_basis=sum(bool(x.get("estimate_basis") or x.get("basis")) for x in facts))
        result=dict(mode="OBSERVATION_ONLY",seal=sha,latest=latest,
                    successful_epochs=db.execute("select count(*) from fetches where http=200").fetchone()[0],
                    failed_epochs=db.execute("select count(*) from fetches where http is null or http!=200").fetchone()[0],
                    independently_matched_prerelease_consensus=0,paper_orders=0,
                    recorded=t.isoformat())
        persist(args.out/"US_INTAKE_STATUS.json",result)
        if sys.stdout is not None:
            print(json.dumps(result))

if __name__=="__main__":
    main()
