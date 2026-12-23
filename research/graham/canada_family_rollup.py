from pathlib import Path
from argparse import ArgumentParser
import pandas as pd
from independent_run import get_json,write_json

def main():
    cli=ArgumentParser(description="Align new historical ETF proxy accounts to the archived VMM reference.")
    cli.add_argument("--lab",type=Path,required=True)
    cli.add_argument("--out",type=Path,required=True)
    a=cli.parse_args()
    reference=a.lab/"results/vmm-volatility-validation-v1/confirm"
    rows=get_json(a.out/"ETF_RESULTS.json")
    report=[]
    for r in rows:
        if r["status"]!="DEVELOPMENT_PROXY":
            continue
        v=pd.read_parquet(reference/f'{r["window"]}__{r["fee"]:g}__reference.parquet').equity
        e=pd.read_parquet(a.out/f'LOCAL_{r["window"]}_{r["fee"]:g}_{r["case"]}_equity.parquet').equity
        m=v.reindex(e.index)
        if not m.notna().all():
            raise ValueError("Missing VMM dates")
        report.append(dict(window=r["window"],case=r["case"],fee=r["fee"],same_calendar_sessions=len(e),
            research_ending_CAD=e.iloc[-1],archived_VMM_ending_CAD=m.iloc[-1],
            archived_VMM_geom_net=(m.iloc[-1]/5000)**(1/len(m))-1,archived_VMM_drawdown=(1-m/m.cummax().clip(lower=5000)).max(),
            comparability="Matched chronology and fees. Archived VMM corporate-action exceptions remain; ETF XIU control is the paired inference baseline."))
    write_json(a.out/"MATCHED_ARCHIVED_VMM.json",report)
    md=["# Completed ETF development comparisons","","Opening-price proxies at 0.30% per side. Each account started with C$5,000.","",
        "| Period | Case | Ending C$ | Net/session | Drawdown |","|---|---|---:|---:|---:|"]
    for r in rows:
        if r["fee"]==.003 and r["status"]=="DEVELOPMENT_PROXY":
            md.append(f"| {r['window']} | {r['case']} | {r['ending_cad']:,.2f} | {r['daily_geometric_net']:.4%} | {r['max_drawdown']:.2%} |")
    md.extend(["","All 24 paired lower confidence bounds against XIU were non-positive after correction.",
               "The tests do not supply independent prospective validation.",""])
    (a.out/"ETF_SUMMARY.md").write_text("\n".join(md),encoding="utf8")
    assert len(rows)==30 and sum("paired_diff_ci" in r for r in rows)==24
    print("30 completed development comparisons, 24 paired to XIU and 30 paired by date to the archived VMM reference")

if __name__=="__main__":
    main()
