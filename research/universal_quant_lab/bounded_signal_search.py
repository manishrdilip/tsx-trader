"""Cover every three-family interaction before sampling the higher depths."""
import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import combinations
from pathlib import Path
import sqlite3

import numpy as np

from available_intraday_screen import CAPITAL, FEE, FRICTION, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from forty_condition_grid import RULES, EXITS, load_inputs
from run_universe import read
from seven_indicator_screen import replay


BATCH = 64
DEPTH_SAMPLES = 1000
DISPATCH_SEED = 19048
NULL_DRAWS = 100
SHORTLIST = 32
EXIT_IDS = (1, 10, 17)
BY_FAMILY = defaultdict(list)
for rule_id, (family, _) in enumerate(RULES):
    BY_FAMILY[family].append(rule_id)
FAMILIES = tuple(BY_FAMILY)
TRIPLES = tuple(combinations(range(len(FAMILIES)), 3))
WORK = len(TRIPLES)*3 + 37*DEPTH_SAMPLES


def choices(job):
    rng = np.random.default_rng(np.random.SeedSequence([DISPATCH_SEED,job]))
    if job < len(TRIPLES)*3:
        offset,idx = divmod(job,len(TRIPLES))
        families = TRIPLES[idx]
        if offset==0:
            return tuple(BY_FAMILY[FAMILIES[j]][len(BY_FAMILY[FAMILIES[j]])//2] for j in families)
    else:
        depth=4+(job-len(TRIPLES)*3) % 37
        families=sorted(rng.choice(len(FAMILIES),depth,replace=False))
    return tuple(int(rng.choice(BY_FAMILY[FAMILIES[j]])) for j in families)


def masks(tapes,predicate_ids):
    return [np.logical_and.reduce(t[1][list(predicate_ids)],axis=0) for t in tapes]


def identity(signals):
    fingerprint=sha256()
    for signal in signals:
        fingerprint.update(len(signal).to_bytes(8,"little"))
        fingerprint.update(np.packbits(signal).tobytes())
    return fingerprint.hexdigest()


def run_signal(tape,signal,exit_id,stage):
    prices,_,atr,cap,first,mid=tape
    n=len(prices)
    if stage==0:
        lo,hi=first,mid
    else:
        lo,hi=mid,n
    times=np.flatnonzero(signal & ~np.r_[False,signal[:-1]])
    target,stop,hold=EXITS[exit_id]
    return replay(prices,np.zeros(n,dtype=bool),times,np.zeros(n,dtype=np.uint8),
                  atr,atr,cap,0,target,stop,hold,lo,hi)


def training(tapes,signals,exit_id):
    metrics=np.array([run_signal(t,m,exit_id,0) for t,m in zip(tapes,signals)])
    return float(metrics[:,0].mean()),int(metrics[:,2].sum())


def confirm(tapes,ranked):
    rows=[]
    n=len(tapes)
    baseline=[]
    for prices,_,_,_,_,mid in tapes:
        shares=np.floor((CAPITAL-FEE)/prices[mid,0]/(1+FRICTION))
        value=CAPITAL-shares*prices[mid,0]*(1+FRICTION)-FEE+shares*prices[-1,0]*(1-FRICTION)-FEE
        baseline.append(float(value/CAPITAL-1))
    cached={}
    for candidate in ranked:
        job,ex,train,trade_count=candidate
        full=masks(tapes,choices(job))
        stats=np.array([run_signal(t,m,ex,1) for t,m in zip(tapes,full)])
        cached[(job,ex)]=full
        rows.append({"job":job,"exit":EXITS[ex],"conditions":[RULES[idx] for idx in choices(job)],
                     "training_net":train,"training_trades":trade_count,"later_net":float(stats[:,0].mean()),
                     "later_mean_drawdown":float(stats[:,1].mean()),"later_trades":int(stats[:,2].sum()),
                     "later_symbols_with_trades":int((stats[:,2]>0).sum()),
                     "passive_net":float(np.mean(baseline)),
                     "later_excess_mean":float(np.mean(stats[:,0]-baseline))})
    maxima=[]
    if rows:
        rng=np.random.default_rng(DISPATCH_SEED+1)
        for _ in range(NULL_DRAWS):
            shifts=rng.uniform(.10,.90,size=n)
            best=-np.inf
            for job,ex,_,_ in ranked:
                values=[]
                for t,signal,phase in zip(tapes,cached[(job,ex)],shifts):
                    mid=t[-1]
                    shuffled=np.zeros_like(signal)
                    shuffled[mid:]=np.roll(signal[mid:], int((len(signal)-mid)*phase))
                    values.append(run_signal(t,shuffled,ex,1)[0])
                best=max(best,float(np.mean(values)))
            maxima.append(best)
        threshold=float(np.quantile(maxima,.95,method="higher"))
        for row in rows:
            row["chance_control"]={
                "percentile_95_of_null_maxima":threshold,
                "p_against_shortlist_max":(1+sum(x>=row["later_net"] for x in maxima))/(1+len(maxima))}
            checks=(row["later_trades"]>=100,row["later_symbols_with_trades"]>=10,
                    row["later_excess_mean"]>0,row["chance_control"]["p_against_shortlist_max"]<=.05)
            row["historical_screen"]="PASS" if all(checks) else "FAIL"
            row["independent_forward"]="INCONCLUSIVE"
    return rows,maxima


def main(root,out,job_limit,deadline_days):
    src=root/"results/forty-condition-grid-v2/plan.json"
    archive=out/"plan.json"
    paths=[Path(__file__),*(Path(__file__).with_name(n) for n in
                             ("forty_condition_grid.py","seven_indicator_screen.py","available_intraday_screen.py"))]
    code={p.name:digest(p) for p in paths}
    if not archive.exists():
        end=datetime.now(timezone.utc)+timedelta(days=deadline_days)
        atomic_json(archive,{"created":now(),"utc_deadline":end.isoformat(),"dependencies":code,
                 "source_plan_sha256":digest(src),"jobs":min(job_limit or WORK,WORK),
                 "definition":"Three settings samples per three-family grouping (one representative and two seeded draws), then seeded four-through-forty-family combinations. The first pass touches all family triples before deeper sampling.",
                 "exit_indices":EXIT_IDS,"seed":DISPATCH_SEED,"official_evaluations":0,
                 "limits":["This is a fixed-panel historical development study. No untouched holdout.",
                           "Equal-weight results across 10 independent sleeves. Liquidity-capped simulated orders.",
                           "Signal equivalence holds only for the pinned panel. Higher-depth parameters are sampled.",
                           "Circular signal timing controls are a shortlist placebo, not global multiple-testing correction."]})
    plan=read(archive)
    if plan["dependencies"]!=code or plan["source_plan_sha256"]!=digest(src):
        raise ValueError("Frozen input or code changed")
    fingerprint=digest(archive)
    check(root)
    tapes=load_inputs(read(src))
    connection=sqlite3.connect(out/"checkpoint.sqlite")
    with connection:
        connection.execute("CREATE TABLE IF NOT EXISTS metadata (k TEXT PRIMARY KEY, v TEXT)")
        connection.execute("CREATE TABLE IF NOT EXISTS signals (digest TEXT PRIMARY KEY, job INTEGER NOT NULL UNIQUE)")
        connection.execute("CREATE TABLE IF NOT EXISTS leaders (job INTEGER, ex INTEGER, score REAL, trades INTEGER, PRIMARY KEY (job,ex))")
        connection.execute("CREATE TABLE IF NOT EXISTS batches (start INTEGER PRIMARY KEY, stop INTEGER, duplicates INTEGER, empty INTEGER, sim INTEGER)")
        connection.execute("INSERT OR IGNORE INTO metadata VALUES ('plan',?)",(fingerprint,))
    if connection.execute("SELECT v FROM metadata WHERE k='plan'").fetchone()[0]!=fingerprint:
        raise ValueError("Checkpoint scope does not match")
    cursor=connection.execute("SELECT coalesce(max(stop),0) FROM batches").fetchone()[0]
    deadline=datetime.fromisoformat(plan["utc_deadline"])
    def progress(state):
        counts=connection.execute("SELECT coalesce(sum(duplicates),0),coalesce(sum(empty),0),coalesce(sum(sim),0) FROM batches").fetchone()
        atomic_json(out/"progress.json",{"state":state,"covered_entry_jobs":cursor,"target_entry_jobs":plan["jobs"],
                  "three_family_groupings_covered":min(len(TRIPLES),cursor),
                  "three_family_groupings_target":len(TRIPLES),"equivalent_on_panel":counts[0],
                  "no_signal_in_research_window":counts[1],"training_candidate_replays":counts[2],
                  "training_symbol_rule_replays":counts[2]*len(tapes),
                  "official_evaluations":0,"deadline_utc":plan["utc_deadline"],"utc":now()})
    progress("running")
    while cursor<plan["jobs"] and datetime.now(timezone.utc)<deadline:
        check(root)
        if datetime.now(timezone.utc)>=deadline:
            break
        stop=min(cursor+BATCH,plan["jobs"])
        dup=empty=replays=0
        with connection:
            for job in range(cursor,stop):
                signals=masks(tapes,choices(job))
                if not any(t[tape[-2]:].any() for t,tape in zip(signals,tapes)):
                    empty+=1
                    continue
                key=identity(signals)
                inserted=connection.execute("INSERT OR IGNORE INTO signals VALUES (?,?)",(key,job))
                if inserted.rowcount!=1:
                    dup+=1
                    continue
                for ex in EXIT_IDS:
                    score,trades=training(tapes,signals,ex)
                    if trades:
                        connection.execute("INSERT INTO leaders VALUES (?,?,?,?)",(job,ex,score,trades))
                    replays+=1
            connection.execute("DELETE FROM leaders WHERE rowid IN (SELECT rowid FROM leaders ORDER BY score DESC, job, ex LIMIT -1 OFFSET ?)",(SHORTLIST,))
            connection.execute("INSERT INTO batches VALUES (?,?,?,?,?)",(cursor,stop,dup,empty,replays))
        if connection.execute("SELECT stop FROM batches WHERE start=?",(cursor,)).fetchone()!=(stop,):
            raise ValueError("Checkpoint failed verification")
        cursor=stop
        progress("running")
    progress("validating")
    ranked=connection.execute("SELECT job,ex,score,trades FROM leaders ORDER BY score DESC,job,ex").fetchall()
    rows,maxima=confirm(tapes,ranked)
    atomic_json(out/"report.json",{"scope":"historical development screening","plan_sha256":fingerprint,
                  "entries_covered":cursor,"results":rows,"placebo_maxima":maxima,
                  "official_evaluations":0,"limits":plan["limits"]})
    progress("complete" if cursor==plan["jobs"] else "deadline_reached")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    parser.add_argument("--jobs",type=int,default=0)
    parser.add_argument("--days",type=float,default=15.)
    a=parser.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    with exclusive(a.out/"worker.lock"):
        main(a.root,a.out,a.jobs,a.days)
