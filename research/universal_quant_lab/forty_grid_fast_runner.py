"""Resume the same frozen strategy grid with compact leaderboard updates."""
import argparse
import os
from pathlib import Path
from time import perf_counter

import numpy as np

import accelerated_forty_grid as accelerator
from available_intraday_screen import digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
import forty_condition_grid as campaign
import forty_grid_bitpacked as bitpacked
from run_universe import read


COMMIT_BATCHES=4
TOP=100


def leaderboard(values, selections, ids, previous, depth):
    possible=np.flatnonzero(values[:,0,2]>0)
    order=np.lexsort((possible,-values[possible,0,0]))[:TOP]
    proposed=[]
    for at in possible[order]:
        candidate=ids[at]
        v=values[at]
        proposed.append({"depth":depth,"index":candidate,"conditions":[campaign.RULES[k] for k in selections[at]],
                    "exit":campaign.EXITS[candidate%len(campaign.EXITS)],"train_net":float(v[0,0]/10),
                    "later_net":float(v[1,0]/10),"later_trades":int(v[1,2]),"later_mean_drawdown":float(v[1,1]/10)})
    return sorted(previous+proposed,key=lambda r:(-r["train_net"],r["depth"],r["index"]))[:TOP]


def verify_leaderboard():
    rng=np.random.default_rng(48)
    values=np.zeros((2048,2,4))
    values[:,0,0]=rng.integers(-10,12,len(values))
    values[:,0,2]=rng.integers(0,8,len(values))
    values[:,1,2]=rng.integers(0,8,len(values))
    ids=list(range(2048))
    selections=np.zeros((2048,1),dtype=int)
    exact=[{"depth":1,"index":i,"conditions":[campaign.RULES[k] for k in selections[i]],
            "exit":campaign.EXITS[i%18],"train_net":float(v[0,0]/10),"later_net":float(v[1,0]/10),
            "later_trades":int(v[1,2]),"later_mean_drawdown":float(v[1,1]/10)}
           for i,v in enumerate(values) if v[0,2]>0]
    exact.sort(key=lambda r:(-r["train_net"],r["depth"],r["index"]))
    assert leaderboard(values,selections,ids,[],1)==exact[:TOP]


def run(root,out):
    pin=out/"plan.json"
    fingerprint=digest(pin)
    plan=read(pin)
    evidence=read(out/"bitpacked_evidence.json")
    if (evidence["state"]!="pass" or evidence["kernel_sha256"]!=digest(Path(bitpacked.__file__))
            or evidence["plan_sha256"]!=fingerprint or len(plan["inputs"])!=10):
        raise ValueError("Missing matching parity and panel evidence")
    for filename,checksum in plan["code"].items():
        if digest(Path(__file__).with_name(filename))!=checksum:
            raise ValueError(f"Frozen dependency changed: {filename}")
    verify_leaderboard()
    device=accelerator.NvidiaTemperatures()
    accelerator.accelerated_check(root,device)
    panel=[]
    for symbol, entry in plan["inputs"].items():
        accelerator.accelerated_check(root,device)
        prices,features,atr,cap,first,mid=campaign.load_inputs({"inputs":{symbol:entry}})[0]
        panel.append((prices,bitpacked.pack(features),atr,cap,first,mid))
        del features
    ledger=out/"checkpoint.json"
    state=read(ledger)
    if state["plan_sha256"]!=fingerprint or sum(state["offsets"].values())!=state["completed"]:
        raise ValueError("Checkpoint scope or count changed")
    initial=state["completed"]
    initial_pairs=state["offsets"]["2"]
    started=perf_counter()
    packed=bitpacked.compute_packed
    decoder=bitpacked.SequentialDecoder()
    atomic_json(out/"bitpacked_active.json",{"plan_sha256":fingerprint,
                "runner_sha256":digest(Path(__file__)),"kernel_sha256":evidence["kernel_sha256"],
                "checkpoint_start":initial,"checkpoint_start_pairs":initial_pairs,
                "committed_every_batches":COMMIT_BATCHES,"started_utc":now()})
    while True:
        finished=False
        for _ in range(COMMIT_BATCHES):
            accelerator.accelerated_check(root,device)
            positions=state["offsets"]
            todo=[d for d in range(1,campaign.DEPTH_LIMIT+1) if positions[str(d)]<campaign.TOTALS[str(d)]]
            if not todo:
                finished=True
                break
            cycle=[d for d in todo if d>2]
            depth=todo[0] if state["batches"]%2==0 or not cycle else cycle[(state["batches"]//2)%len(cycle)]
            key=str(depth)
            at=positions[key]
            end=min(at+campaign.BATCH,campaign.TOTALS[key])
            selections,exits=bitpacked.arrays(depth,at,end-at,decoder)
            values=np.zeros((end-at,2,4))
            for tape in panel:
                values+=packed(*tape,selections,exits)
            leaders=leaderboard(values,selections,list(range(at,end)),state["top100"],depth)
            positions[key]=end
            state.update(top100=leaders,completed=sum(positions.values()),batches=state["batches"]+1,
                         with_trades=state["with_trades"]+int((values[:,:,2].sum(axis=1)>0).sum()),
                         candidate_return_sums=(np.asarray(state["candidate_return_sums"])+values[:,:,0].sum(axis=0)/len(panel)).tolist())
        atomic_json(ledger,state)
        observed=read(ledger)
        if observed["plan_sha256"]!=fingerprint or observed["offsets"]!=state["offsets"]:
            raise ValueError("Checkpoint did not round-trip")
        elapsed=perf_counter()-started
        atomic_json(out/"progress.json",{"state":"complete" if finished else "running","pid":os.getpid(),"workers":1,
                    "completed_candidates":state["completed"],"symbol_rule_replays":len(panel)*state["completed"],
                    "executed_with_trades":state["with_trades"],"unique_setting_predicates":campaign.N,
                    "candidate_by_depth":state["offsets"],"batches":state["batches"],"official_evaluations":0,
                    "elapsed":elapsed,"replays_per_second_since_switch":len(panel)*(state["completed"]-initial)/elapsed,
                    "updated_utc":now()})
        if finished:
            break


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--verify",action="store_true")
    a=p.parse_args()
    if a.verify:
        verify_leaderboard()
        print("PASS: compact batch retention matched exhaustive sort, including tied returns.")
    else:
        with exclusive(a.out/"worker.lock"):
            run(a.root,a.out)
