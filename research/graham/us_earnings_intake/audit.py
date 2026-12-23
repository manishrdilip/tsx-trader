"""Read-only US/Canada intake comparison. Intended for an existing lab subscription."""
from argparse import ArgumentParser
from collections import Counter,defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,UTC,timedelta
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import sys
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.parse import urlencode

HOME=Path(__file__).resolve().parent
P=json.loads((HOME/"protocol.json").read_text(encoding="utf-8-sig"))
VENUES={".US":"US",".TO":"TSX",".V":"TSXV"}


def protocol_sha256():
    return hashlib.sha256((HOME/"protocol.json").read_bytes()).hexdigest()


def persist(path,obj):
    payload=json.dumps(obj,indent=2,allow_nan=False)+"\n"
    with NamedTemporaryFile(mode="w",encoding="utf-8",dir=path.parent,delete=False) as handle:
        temp=Path(handle.name)
        handle.write(payload)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def region(code):
    return VENUES.get("."+str(code).rsplit(".",1)[-1],"other")


def valuable(value):
    return isinstance(value,(int,float)) and math.isfinite(value)


def rows(data,key=None):
    if isinstance(data,list):
        return data
    if isinstance(data,dict):
        if key is None:
            return [data]
        return data.get(key,[]) if isinstance(data.get(key),list) else []
    return []


def quotes(d,mode,symbols):
    from websocket import create_connection,WebSocketTimeoutException
    out=defaultdict(list)
    control=[]
    token=d.key()
    begin=d.now()
    if not token:
        return out,["NO_KEY"],begin
    try:
        with_timeout=P["observation"]["quote_sample_seconds"]
        conn=create_connection("wss://ws.eodhistoricaldata.com/ws/"+mode+"?"+urlencode({"api_token":token}),timeout=7)
        try:
            conn.send(json.dumps({"action":"subscribe","symbols":",".join(symbols)}))
            limit=monotonic()+with_timeout
            conn.settimeout(1.5)
            while monotonic()<limit:
                try:
                    text=conn.recv()
                except WebSocketTimeoutException:
                    continue
                at=d.now()
                if not text:
                    break
                body=json.loads(text)
                if isinstance(body,dict) and isinstance(body.get("s"),str) and body["s"] in symbols:
                    out[body["s"]].append((at,body))
                elif isinstance(body,dict):
                    status=body.get("status_code",body.get("code"))
                    control.append(status if isinstance(status,int) else "non_data")
        finally:
            conn.close(timeout=1)
    except Exception as exc:
        control.append(type(exc).__name__)
    return out,control,begin


def quote_comparison(d):
    us=[x.removesuffix(".US") for x in P["observation"]["us"]]
    # Supported US socket is evaluated with Canadian subscriptions as negative controls.
    ca=P["observation"]["ca"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        qf=pool.submit(quotes,d,"us-quote",us+ca)
        sf=pool.submit(quotes,d,"us-status",us)
        books,control,start=qf.result()
        states,sc,sstart=sf.result()
    out={}
    limits=P["observation"]
    for s in us+ca:
        book=books[s]
        valid=[]
        for at,b in book:
            try:
                bid,ask,bs,sz,ts=[float(b[x]) for x in ("bp","ap","bs","as","t")]
                age=at.timestamp()-ts/1000
                if not all(math.isfinite(v) and v>0 for v in (bid,ask,bs,sz,ts)) or ask<bid:
                    continue
                valid.append((age,10000*(ask-bid)/((bid+ask)/2),bs,sz,ask,bid))
            except (KeyError,ValueError,TypeError):
                continue
        fresh=[x for x in valid if -limits["max_clock_lead_seconds"]<=x[0]<=limits["max_quote_age_seconds"]]
        out[s]=dict(messages=len(book),uncrossed_with_size=len(valid),fresh=len(fresh),
            median_age_ms=round(1000*median(x[0] for x in fresh),2) if fresh else None,
            descriptive_spread_bps=round(median(x[1] for x in fresh),3) if fresh else None,
            window_large_enough_for_CAD2500_proxy_count=sum(x[3]*x[4]>=2500/1.40 and x[2]*x[5]>=2500/1.40 for x in fresh),
            price_sz_schema=sorted({k for _,x in book[:25] for k in x}),
            status_events_seen=len(states.get(s,[])),
            route_and_firm_size_verified=False)
    return dict(utc=start.isoformat(),state_probe_start=sstart.isoformat(),rows=out,controls=control,state_controls=sc)


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("--lab",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    args=ap.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    side=args.lab/"prospective-canada-v1/data-ops"
    sys.path.insert(0,str(side))
    sys.path.insert(0,str(side/"deps"))
    import eodhd as d
    date=d.now().astimezone(d.ET).date()
    horizon=P["observation"]["calendar_window_days"]
    us,ca=(P["observation"][k] for k in ("us","ca"))
    t=lambda since,until:dict(zip(("from","to"),map(str,(since,until))))
    past=t(date-timedelta(days=horizon),date)
    forward=t(date,date+timedelta(days=horizon))
    contracts=[("calendar_recent","calendar/earnings",past,"earnings"),("calendar_future","calendar/earnings",forward,"earnings"),
        ("calendar_named","calendar/earnings",{**past,"symbols":",".join(us[:6])},"earnings"),
        ("estimate_trends","calendar/trends",{"symbols":",".join(us[:6]+ca[:4])},"trends"),
        ("valuation_fx","eod/USDCAD.FOREX",past,None),
        ("AAPL_news","news",{"s":"AAPL.US","limit":10},None),
        ("AAPL_filings_overview","sec-filings/AAPL.US",{},None),
        ("AAPL_8k","sec-filings/AAPL.US/8k",{"limit":10},"data"),
        ("US_active","exchange-symbol-list/US",{},None),("US_delisted","exchange-symbol-list/US",{"delisted":1},None),
        ("US_symbol_changes","symbol-change-history",{"from":"2023-01-01","to":"2023-12-31","ex":"US"},None),
        ("NVDA_splits","splits/NVDA.US",{"from":"2019-01-01"},None),
        ("AAPL_dividends","div/AAPL.US",{"from":"2024-01-01"},None),
        ("ATVI_delisted_daily","eod/ATVI.US",{"from":"2023-10-01","to":"2023-10-20"},None),
        ("GE_spinoff_history","eod/GE.US",{"from":"2024-03-28","to":"2024-04-08"},None),
        ("US_delayed_book","us-quote-delayed",{"s":"AAPL.US,AMD.US,F.US"},"data")]
    for s in us+ca:
        contracts.append(("daily_"+s,"eod/"+s,past,None))
    for s in ("AAPL.US","AMD.US","RY.TO","PNG.V"):
        n=d.now()
        for size in ("1m","5m","1h"):
            contracts.append(("intraday_"+s+"_"+size,"intraday/"+s,
                {"from":int((n-timedelta(days=7)).timestamp()),"to":int(n.timestamp()),"interval":size},None))
    def req(x):
        return x,d.call(x[1],x[2])
    with ThreadPoolExecutor(max_workers=5) as pool:
        websocket=pool.submit(quote_comparison,d)
        records=list(pool.map(req,contracts))
        streaming=websocket.result()
    matrix={}
    scope={}
    liquids=defaultdict(list)
    fx=next((rows(response[2])[-1]["close"] for (spec,response) in records if spec[0]=="valuation_fx" and rows(response[2])),None)
    for (name,path,params,group),(status,headers,payload,error,received) in records:
        items=rows(payload,group)
        flat=[y for item in items for y in (item if isinstance(item,list) else [item]) if isinstance(y,dict)]
        keys={k for x in flat[:15] for k in x if len(k)<80}
        matrix[name]=dict(status=status,error=error,received_utc=received.isoformat(),rows=len(flat),fields=sorted(keys))
        if name.startswith("calendar_"):
            coverage=defaultdict(Counter)
            for x in flat:
                r=region(x.get("code"))
                if r=="other" or name=="calendar_future" and (str(x.get("report_date"))<=str(date) or x.get("actual") is not None):
                    continue
                z=coverage[r]
                z["events"]+=1
                z["estimates"]+=valuable(x.get("estimate"))
                z["actuals"]+=valuable(x.get("actual"))
                z["explicit_currency"]+=x.get("currency") in {"USD","CAD"}
                z["market_clock_label"]+=x.get("before_after_market") in {"AfterMarket","BeforeMarket"}
                z["basis_explicit"]+=any(x.get(k) for k in ("eps_basis","basis","estimate_basis"))
                z["timestamp_explicit"]+=bool(x.get("release_timestamp") or x.get("published_at"))
            scope[name]={k:dict(v) for k,v in coverage.items()}
            if name=="calendar_future" and status==200:
                private=[x for x in flat if region(x.get("code"))=="US" and str(x.get("report_date"))>str(date) and x.get("actual") is None]
                persist(args.out/"LOCAL_US_VINTAGE.json",dict(received=received.isoformat(),rows=private))
        if name=="estimate_trends":
            matrix[name]["forward_rows_with_eps"]=sum(str(x.get("date"))>=str(date) and x.get("earningsEstimateAvg") not in ("",None) for x in flat)
            matrix[name]["forward_rows_with_revenue"]=sum(str(x.get("date"))>=str(date) and x.get("revenueEstimateAvg") not in ("",None) for x in flat)
        if name.startswith("daily_"):
            m=region(name)
            take=sorted((x for x in flat if str(x.get("date"))<str(date) and valuable(x.get("close"))
                  and valuable(x.get("volume")) and x["volume"]>0),key=lambda x:x["date"])[-20:]
            if take and (m!="US" or valuable(fx)):
                liquids[m].append(median(x["close"]*x["volume"]*(fx if m=="US" else 1) for x in take))
    persist(args.out/"US_CA_API_AUDIT.json",dict(protocol_sha256=protocol_sha256(),
        calendars=scope,quotes=streaming,endpoint_matrix=matrix,
        liquidity=dict(label="median across fixed names of latest 20 positive-volume daily dollar bars in CAD; not book depth",
            by_sample={k:dict(symbols=len(v),median_daily_CAD_turnover=round(median(v))) for k,v in liquids.items()})))
    print(json.dumps(scope),flush=True)
    print("Quote counts",{k:(v["messages"],v["fresh"]) for k,v in streaming["rows"].items()},flush=True)

if __name__=="__main__":
    main()
