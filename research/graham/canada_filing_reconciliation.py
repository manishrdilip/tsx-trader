"""Compare archived quarterly clock and EPS basis with original issuer releases."""
from argparse import ArgumentParser
from datetime import date
import gzip
import json
from pathlib import Path
import sqlite3
from independent_run import write_json

PUBLIC=(
    ("TD.TO","2024-10-31","2024-12-05","CAD",1.97,1.72,3635000000,
     "https://www.td.com/content/dam/tdcom/canada/about-td/pdf/quarterly-results/2024/q4/2024-q4-earnings-newsrelease-en.pdf"),
    ("RY.TO","2025-01-31","2025-02-27","CAD",3.54,3.62,5129000000,
     "https://www.rbc.com/investor-relations/_assets-custom/pdf/2025q1release.pdf"),
    ("SHOP.TO","2024-09-30","2024-11-12","USD",None,None,828000000,
     "https://www.shopify.com/investors/press-releases/shopify-q3-2024-revenue-growth-accelerates-to-26-free-cash-flow-margin-expands-to-20"),
)

def main():
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("--lab",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    v=args.lab/"data-vault"
    rows=[]
    with sqlite3.connect((v/"manifest.sqlite3").as_uri()+"?mode=ro",uri=True) as db:
        for sym,period,release,ccy,reported,adjusted,net,url in PUBLIC:
            found=db.execute("select file from files where id=? and status='saved'",("fundamentals/"+sym,)).fetchone()
            if found is None:
                rows.append(dict(symbol=sym,status="ARCHIVE_MISSING",source=url))
                continue
            with gzip.open(v/found[0],"rt",encoding="utf8") as f:
                data=json.load(f)["data"]
            statement=data["Financials"]["Income_Statement"]["quarterly"][period]
            eps=data["Earnings"]["History"][period]["epsActual"]
            lag=(date.fromisoformat(release)-date.fromisoformat(statement["filing_date"])).days
            basis="unassessed"
            if adjusted is not None and reported is not None:
                basis="adjusted" if abs(eps-adjusted)<1e-4 else "reported" if abs(eps-reported)<1e-4 else "unmatched"
            rows.append(dict(symbol=sym,period=period,issuer_release_date=release,source=url,
                             issuer_reporting_currency=ccy,archive_clock_days_before_release=lag,
                             archive_currency_matches=statement["currency_symbol"]==ccy,
                             archive_reported_net_income_matches=float(statement["netIncome"])==net,
                             archive_eps_consistent_with=basis))
    write_json(args.out/"FILING_RECONCILIATION.json",rows)
    print(json.dumps(rows))

if __name__=="__main__":
    main()
