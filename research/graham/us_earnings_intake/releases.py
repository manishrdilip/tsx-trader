"""Retrospective publication and accounting field concordance. No return inference."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
from audit import HOME,persist,rows

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lab",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    sys.path.insert(0,str(a.lab/"prospective-canada-v1/data-ops"))
    import eodhd as d
    records=json.loads((HOME/"release_cases.json").read_text(encoding="utf-8-sig"))
    report=[]
    competencies={"deterministic":{"needs":"same vintage, comparable actual, stamped executable quote","tested_on_returns":False},
                  "statistical":{"needs":"same observable input, passing development event sample and fresh evaluation","tested_on_returns":False},
                  "frozen_ai":{"needs":"same observable input and validated features; no release-derived price access","tested_on_returns":False}}
    for r in records:
        sym=r["symbol"]
        status,_,data,error,at=d.call("calendar/earnings",{k:r[k] for k in ("from","to")}|{"symbols":sym})
        cal=next((x for x in rows(data,"earnings") if x.get("report_date")==r["report_date"]),{})
        http,_,body,e,receipt=d.call("sec-filings/"+sym+"/8k",{"limit":20})
        filing=next((x for x in rows(body,"data") if x.get("accession_number")==r["accession"]),{})
        official=datetime.fromisoformat(r["acceptance_et"])
        schedule=r.get("scheduled_issuer_release_et")
        gap=(official-datetime.fromisoformat(schedule)).total_seconds() if schedule else None
        eps=cal.get("actual")
        result=dict(symbol=sym,calendar_http=status,filing_http=http,filing_accession_matched=bool(filing),
            provider_filing_has_clock=len(str(filing.get("filed_at","")))>10,
            provider_eps_matches_adjusted=eps==r["adjusted_eps"],provider_eps_matches_gaap=eps==r["gaap_eps"],
            provider_fiscal_matches_issuer=cal.get("date")==r["fiscal_end"],provider_currency_explicit=cal.get("currency")=="USD",
            provider_cal_clock_explicit=bool(cal.get("release_timestamp") or cal.get("published_at")),
            wire_clock_independently_proved=False,
            sec_acceptance_et=r["acceptance_et"],sec_minus_scheduled_issuer_seconds=gap,
            issuer_revenue_and_guidance_available=r["revenue_actual_present"] and r["guidance_present"],
            matched_revenue_consensus_before_release=False,matched_eps_consensus_before_release=r["earlier_matched_consensus"],
            admitted_models=[],publication_source=r["publication_source"],sec_index=r["sec_index"])
        report.append(result)
    result=dict(cases=report,models=competencies,matched_factor_families_tested=0,
                limitation="Clock/basis concordance on two selected public records; fundamental surprise, guidance and text incremental predictive value cannot be measured from this sample.")
    persist(a.out/"US_RELEASE_CONCORDANCE.json",result)
    print(json.dumps(result))

if __name__=="__main__":
    main()
