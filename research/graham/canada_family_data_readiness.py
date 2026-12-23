"""Count usable fundamental and release records without asserting point-in-time vintages."""
from argparse import ArgumentParser
from pathlib import Path
from collections import Counter
import pickle

import numpy as np
import pandas as pd

from independent_run import digest,get_json,write_json

WINDOWS={"2011-18":("2011-01-01","2018-12-31"),"2019-22":("2019-01-01","2022-12-31"),
         "2023-26":("2023-01-01","2026-11-27")}

def main():
    ap=ArgumentParser(description=__doc__)
    ap.add_argument("--lab",type=Path,required=True)
    ap.add_argument("--out",type=Path,required=True)
    a=ap.parse_args()
    archive=a.lab/"results/graham-independent-audit-v3/panel_CA.pkl"
    assert digest(archive)==get_json(archive.with_name("inputs_CA.json"))["private_panel_sha256"]
    with archive.open("rb") as f:
        p=pickle.load(f)
    filings=p.fund.copy()
    skeleton=set(filings.columns)
    earnings="netIncomeApplicableToCommonShares" if "netIncomeApplicableToCommonShares" in skeleton else "netIncome"
    valid=filings.dropna(subset=["filing_date","period","cur","totalRevenue",earnings]).copy()
    valid=valid.loc[valid.totalRevenue>0]
    valid=valid.sort_values(["sym","cur","period","filing_date"]).drop_duplicates(["sym","cur","period"],keep=False)
    grouped=valid.groupby(["sym","cur"],sort=False)
    recent=grouped.period.shift(1)
    oldest=grouped.period.shift(2)
    gap1=(valid.period-recent).dt.days
    gap2=(recent-oldest).dt.days
    eligible=valid[gap1.between(320,410)&gap2.between(320,410)&
                   grouped.filing_date.shift(1).le(valid.filing_date)&grouped.filing_date.shift(2).le(valid.filing_date)&
                   ((valid.filing_date-valid.period).dt.days.between(0,180))]
    report={"fundamental_archive_rows":len(filings),"latest_vendor_data":True,
            "original_vintages_independently_verified":0,"covered_metrics":["same-currency annual revenue","net income"],
            "annual_lookback_panels":{}}
    for w,(lo,hi) in WINDOWS.items():
        part=eligible[eligible.filing_date.between(lo,hi)]
        report["annual_lookback_panels"][w]={"eligible_three_year_sequences":len(part),"issuer_count":part.sym.nunique()}
    old=a.lab/"results/canada-post-event-drift-v2"
    if (old/"DRIFT.csv").exists():
        rows=pd.read_csv(old/"DRIFT.csv")
        main_cases=rows[(rows.hold==5)&(rows.cohort=="exceptional_earnings_beat")]
        report["existing_earnings_drift_coverage"]=[dict(period=r.period,rows=int(r.events),observed=int(r.observed),
            mean_xiu_excess=float(r.excess_mean)) for r in main_cases.itertuples()]
        cases=rows[(rows.hold==5)&rows.cohort.isin(["other_tagged_headline","mining_result_headline"])]
        report["existing_catalyst_coverage"]=[dict(period=r.period,cohort=r.cohort,rows=int(r.events),observed=int(r.observed),
            mean_xiu_excess=float(r.excess_mean)) for r in cases.itertuples()]
    report["reason"]="Filing dates and units support coverage measurement. Latest numeric values do not prove original-as-filed values. No strategy fitted on these sequences."
    write_json(a.out/"FAMILY_DATA_READINESS.json",report)
    print(report)

if __name__=="__main__":
    main()
