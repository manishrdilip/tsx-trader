"""Join all previously exposed lifecycle issues to public terms without posting cash."""
from argparse import ArgumentParser
from collections import Counter,defaultdict
from decimal import Decimal
import json
from pathlib import Path
import sys

import pandas as pd

LOCAL=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(LOCAL))
from canada_action_entitlements import Terms,entitlement
from independent_run import get_json,write_json
from replay_verified_canada import EVENTS


def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("--lab",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    previous=a.lab/"results/canada-integrity-families-v1"
    old=pd.read_parquet(previous/"LOCAL_EXPOSED_LEDGER_ISSUES.parquet")
    raw=json.loads((LOCAL/"canada_lifecycle_public_cases.json").read_text(encoding="utf-8-sig"))
    raw+=json.loads(Path(__file__).with_name("supplemental_action_terms.json").read_text(encoding="utf-8-sig"))
    raw += [dict(symbol=e.symbol,effective=e.released_or_effective,type="cash_takeover",currency="CAD",
                 cash_per_share=e.amount_cad,source=e.sources[0]) for e in EVENTS]
    known={e["symbol"]:e for e in raw if e.get("stage")!="issuer_expectation_only"}
    counters=defaultdict(Counter)
    findings=[]
    docs=defaultdict(set)
    scan=old[old["reason"].isin(("no_final_open","unpriced_split_fraction"))]
    for row in scan.itertuples(index=False):
        event=known.get(row.symbol)
        impact="unresolved_terms"
        proof=None
        if event and row.date>=event["effective"]:
            venue=get_json(a.lab/row.ledger)
            details=[v for v in venue.get("unresolved",[]) if v.get("symbol")==row.symbol and
                     v.get("date")==row.date and v.get("reason")==row.reason]
            if not details:
                raise RuntimeError("Archived issue was removed")
            lot=details[0]
            if row.reason=="unpriced_split_fraction":
                if event["type"]=="share_consolidation" and row.date==event["effective"]:
                    impact="confirmed_split_fraction_treatment_pending"
            elif event["type"]=="cash_or_shares_election":
                impact="public_terms_known_election_unconfirmed"
                docs[row.symbol].add(event["source"])
            elif event["type"] not in {"spinoff","share_consolidation"}:
                opposing=[x for x in venue.get("orders",[]) if x.get("sym")==row.symbol and x.get("status")=="filled"]
                before=[x for x in opposing if x["date"]<event["effective"] and x["side"]=="buy"]
                after=[x for x in opposing if x["date"]>=event["effective"]]
                shares=lot.get("shares")
                impact="public_terms_known_lot_unconfirmed"
                if before and not after and type(shares) is int and shares>0 and before[-1]["quantity"]==shares:
                    kind={"cash_takeover":"cash_merger","share_conversion":"exchange","ticker_continuity":"exchange",
                          "cash_and_contingent_right":"cash_merger","mixed_cash_and_shares_default":"mixed_merger"}[event["type"]]
                    t=Terms(kind,currency=event.get("currency"),
                            cash_per_share=Decimal(str(event["cash_per_share"])) if "cash_per_share" in event else None,
                            share_ratio=Decimal(str(event["shares_per_share"])) if "shares_per_share" in event else None,
                            successor=event.get("successor"),
                            cashless_round_down=event.get("fraction")=="round_down_no_cash",
                            rights_per_share=Decimal(str(event["contingent_rights_per_share"])) if "contingent_rights_per_share" in event else None,
                            evidence=event["source"])
                    claim=entitlement(t,shares)
                    impact="successor_continuity_confirmed" if event["type"]=="ticker_continuity" else "confirmed_unsettled_entitlement"
                    proof=dict(currency=claim.cash_currency,
                               cash_claim=str(claim.cash_receivable) if claim.cash_receivable is not None else None,
                               whole_successor=claim.successor_whole,successor=claim.successor,
                               fractional_pending=str(claim.unresolved_fraction) if claim.unresolved_fraction is not None else None,
                               rights=str(claim.rights) if claim.rights is not None else None)
                docs[row.symbol].add(event["source"])
            if event.get("terms_source") and row.symbol in docs:
                docs[row.symbol].add(event["terms_source"])
        counters[row.reason][impact]+=1
        findings.append(dict(symbol=row.symbol,date=row.date,archive=row.ledger,reason=row.reason,state=impact,
                             entitlement=proof,actual_cash_receipt=None,verified_successor_sale=None))
    write_json(a.out/"LOCAL_CANADIAN_CLAIMS.json",findings)
    out=dict(archived_issues=len(scan),symbols=scan.symbol.nunique(),distinct_symbol_reason_dates=int(scan[["symbol","reason","date"]].drop_duplicates().shape[0]),
             state_by_issue={k:dict(v) for k,v in counters.items()},public_cases_registered=len(known),
             matched_public_sources={k:sorted(v) for k,v in docs.items()},actual_cash_receipts=0,verified_liquidations=0,
             limitation="Scope is saved Canadian account ledgers and documented events. A missing receipt is not a zero-dollar entitlement or economic recovery estimate. Historical audit records are never rewritten.")
    write_json(a.out/"CANADIAN_CLAIMS_AUDIT.json",out)
    print(json.dumps(out))

if __name__=="__main__":
    main()
