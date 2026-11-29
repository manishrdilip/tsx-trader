"""Check frozen shortlist neighbors and annual slices without tuning them."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
from time import sleep

import numpy as np
import pandas as pd

from available_intraday_screen import CAPITAL, FEE, FRICTION, check, digest, now
from bounded_signal_search import BY_FAMILY, EXIT_IDS, choices, masks, run_signal
from daily_campaign import exclusive
from eodhd import atomic_json
from forty_condition_grid import END, EXITS, RULES, load_inputs
from run_universe import read


def neighbors(ids):
    for loc,rule_id in enumerate(ids):
        family,current=RULES[rule_id]
        for column,value in enumerate(current):
            comparable=[]
            for index in BY_FAMILY[family]:
                _,value_set=RULES[index]
                if all(value_set[j]==x for j,x in enumerate(current) if j!=column):
                    comparable.append((value_set[column],index))
            comparable.sort()
            at=comparable.index((value,rule_id))
            for k in (at-1,at+1):
                if 0<=k<len(comparable):
                    yield ids[:loc]+(comparable[k][1],)+ids[loc+1:]


def passive(tape):
    o=tape[0][:,0]
    first=tape[-1]
    size=np.floor((CAPITAL-FEE)/(o[first]*(1+FRICTION)))
    return (CAPITAL-size*o[first]*(1+FRICTION)-FEE+size*o[-1]*(1-FRICTION)-FEE)/CAPITAL-1


def phase_tapes(frozen,tapes,year):
    result=[]
    for tape,source in zip(tapes,frozen["inputs"].values()):
        session=pd.read_parquet(list(source["files"]),columns=["session"]).session
        session=session[session<END].sort_values().to_numpy()
        start=session.searchsorted(f"{year}-01-01")
        end=session.searchsorted(f"{year+1}-01-01")
        prices,signal,atr,cap,_,_=tape
        result.append((prices[:end],signal[:,:end],atr[:end],cap[:end],start,start))
    return result


def report(root,source,out):
    source_plan=read(source/"plan.json")
    parent=source/"report.json"
    waiting_deadline=datetime.fromisoformat(source_plan["utc_deadline"])
    while not parent.exists():
        if datetime.now(timezone.utc)>=waiting_deadline:
            atomic_json(out/"progress.json",{"state":"inconclusive","utc":now(),"reason":"Search report unavailable at deadline."})
            return
        atomic_json(out/"progress.json",{"state":"waiting_for_shortlist","utc":now()})
        sleep(20)
    parent_plan=digest(source/"plan.json")
    found=read(parent)
    if found["plan_sha256"]!=parent_plan:
        raise ValueError("Shortlist plan fingerprint changed")
    scope=root/"results/forty-condition-grid-v2/plan.json"
    plan=read(scope)
    if source_plan["source_plan_sha256"]!=digest(scope):
        raise ValueError("Original daily plan changed")
    script=Path(__file__)
    dependencies={p.name:digest(p) for p in (script,script.with_name("bounded_signal_search.py"),
                  script.with_name("forty_condition_grid.py"),script.with_name("seven_indicator_screen.py"))}
    settings={"code":dependencies,"shortlist_sha256":digest(parent),"shortlist_plan_sha256":parent_plan,
              "calendar_years":[2022,2023,2024],
              "minimum_excess_positive_years":2,"minimum_excess_positive_neighbor_fraction":2/3,
              "split_fills":"Flat each January; 2024 ends before November 27; next-open execution.",
              "interpretation":"Development confirmation only on already accessible data. No post-selection retuning."}
    frozen=out/"plan.json"
    if frozen.exists() and read(frozen)!=settings:
        raise ValueError("Frozen robustness settings changed")
    atomic_json(frozen,settings)
    check(root)
    tapes=load_inputs(plan)
    periods={y:phase_tapes(plan,tapes,y) for y in settings["calendar_years"]}
    benchmark=np.array([passive(t) for t in tapes])
    rows=[]
    for candidate in found["results"]:
        check(root)
        j=candidate["job"]
        ex=EXITS.index(tuple(candidate["exit"]))
        if ex not in EXIT_IDS:
            raise ValueError("Unexpected exit")
        selected=choices(j)
        years={}
        for year, cohort in periods.items():
            performance=np.mean([run_signal(t,x,ex,1)[0]-passive(t)
                                 for t,x in zip(cohort,masks(cohort,selected))])
            years[str(year)]=float(performance)
        deltas=[]
        for alt in dict.fromkeys(neighbors(selected)):
            values=[run_signal(t,x,ex,1)[0] for t,x in zip(tapes,masks(tapes,alt))]
            deltas.append(float(np.mean(values-benchmark)))
        share=float(np.mean(np.asarray(deltas)>0)) if deltas else None
        robust=share is not None and share>=settings["minimum_excess_positive_neighbor_fraction"]
        screening="PASS" if robust and sum(x>0 for x in years.values())>=2 else "FAIL"
        combined="PASS" if screening=="PASS" and candidate["historical_screen"]=="PASS" else "FAIL"
        rows.append({"job":j,"exit":candidate["exit"],"annual_excess_vs_passive":years,
                     "neighbor_excess_vs_passive":deltas,"positive_neighbor_fraction":share,
                     "fragility_screen":screening,"historical_gates":combined,"independent_forward":"INCONCLUSIVE"})
    atomic_json(out/"report.json",{"scope":"historical development only","plan_sha256":digest(frozen),"rows":rows,
                                  "passes":sum(x["historical_gates"]=="PASS" for x in rows),"official_evaluations":0})
    atomic_json(out/"progress.json",{"state":"complete","screened":len(rows),"utc":now()})


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("source",type=Path)
    p.add_argument("out",type=Path)
    a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    with exclusive(a.out/"worker.lock"):
        report(a.root,a.source,a.out)
