"""Documented-entitlement impact on archived positions without inferring spendable proceeds."""
from argparse import ArgumentParser
from pathlib import Path
import json
from collections import Counter
from decimal import Decimal
from canada_action_entitlements import Terms, entitlement

import pandas as pd
from canada_lifecycle_audit import EXPOSURE
from independent_run import get_json,write_json

def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("--lab",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    evidence=json.loads(Path(__file__).with_name("canada_lifecycle_public_cases.json").read_text(encoding="utf-8-sig"))
    cases={x["symbol"]:x for x in evidence}
    counts=Counter()
    held=Counter()
    values={k:[] for k in cases}
    conversions=Counter()
    for bucket in EXPOSURE:
        for path in (a.lab/"results"/bucket).rglob("execution.json"):
            e=get_json(path)
            if not isinstance(e,dict) or e.get("listing_currency","CAD")!="CAD":
                continue
            open_at=set()
            tpath=path.with_name("trades.parquet")
            if tpath.exists():
                trades=pd.read_parquet(tpath,columns=["sym","entry","exit"])
                for symbol,action in cases.items():
                    day=pd.Timestamp(action["effective"])
                    if ((trades.sym==symbol)&(trades.entry<day)&(trades.exit>=day)).any():
                        open_at.add(symbol)
            for row in e.get("unresolved",[]):
                sym=row.get("symbol")
                if sym not in cases:
                    continue
                action=cases[sym]
                if row.get("date","")<action["effective"]:
                    continue
                if row.get("reason")=="no_final_open":
                    counts[sym]+=1
                    # This is a lower bound on gross terms, excluding CVRs and delivery. Check the tape held the lot at the event.
                    buys=[o for o in e.get("orders",[]) if o.get("sym")==sym and o.get("side")=="buy"
                          and o.get("status")=="filled" and o.get("date","")<action["effective"]]
                    later=[o for o in e.get("orders",[]) if o.get("sym")==sym and o.get("status")=="filled"
                           and o.get("date","")>=action["effective"]]
                    if buys and not later:
                        open_at.add(sym)
                        if row.get("shares",0)==buys[-1]["quantity"]:
                            count=int(row["shares"])
                            if "cash_per_share" in action and "successor" not in action:
                                terms=Terms("cash_merger", action["currency"], Decimal(str(action["cash_per_share"])),
                                            rights_per_share=Decimal(str(action["contingent_rights_per_share"])) if "contingent_rights_per_share" in action else None,
                                            evidence=action["source"])
                                values[sym].append(float(entitlement(terms,count).cash_receivable))
                            elif action["type"]=="share_conversion":
                                terms=Terms("exchange",share_ratio=Decimal(str(action["shares_per_share"])),
                                            successor=action["successor"],cashless_round_down=True,evidence=action["source"])
                                entitlement(terms,count)
                                conversions[sym]+=1
            held.update(open_at)
    report=[]
    for action in evidence:
        sym=action["symbol"]
        vals=values[sym]
        report.append(dict(symbol=sym,event=action["type"],source=action["source"],archived_ledgers_held_on_document_date=held[sym],
                           archived_ledger_final_open_missing=counts[sym],proved_quantity_cash_examples=len(vals),
                           proved_quantity_share_conversions=conversions[sym],
                           gross_currency=action.get("currency"),gross_notional_range=[min(vals),max(vals)] if vals else None))
    write_json(a.out/"PUBLIC_ENTITLEMENT_IMPACT.json",report)
    print(json.dumps(report))

if __name__=="__main__":
    main()
