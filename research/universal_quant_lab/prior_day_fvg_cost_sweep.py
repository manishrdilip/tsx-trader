"""Measure cost sensitivity on the same completed FVG cohort and checkpoints."""
import argparse
import os
from pathlib import Path

from numba import njit
import numpy as np

from amd_smc_screen import load, schedule
from available_intraday_screen import CAPITAL, PACK, SPLIT, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from prior_day_fvg_cohort import summarize
from prior_day_fvg_replay import GRID, sequence
from run_universe import read


MODELS = tuple((name, bps, fee) for name,bps,fee in (
    ("frictionless_control",0.,0.), ("low_cost_sensitivity",2.,0.),
    ("liquid_us_sensitivity",5.,1.), ("intermediate_sensitivity",10.,1.),
    ("original_stress",30.,1.)))


@njit
def simulate(tape, prior_high, ends, capacity, stops, target_prior, first, last, rate, fee):
    cash=peak=CAPITAL
    max_drawdown=0.
    quantity=0.
    floor=target=entry=0.
    before=CAPITAL
    closed=wins=gross_wins=0
    for i in range(first,last):
        o,h,l,c=tape[i]
        if quantity==0 and i>first and not ends[i-1] and not ends[i]:
            floor=stops[i]-.01
            risk=o-floor
            if np.isfinite(risk) and risk>0:
                target=prior_high[i] if target_prior else o+2*risk
                if target>o:
                    per_share=o*(1+rate)-floor*(1-rate)
                    size=np.floor(min((cash-fee)/(o*(1+rate)),capacity[i]/(o*(1+rate)),
                                      (.01*cash-2*fee)/per_share))
                    if size>=1:
                        before=cash
                        entry=o
                        quantity=size
                        cash-=quantity*o*(1+rate)+fee
        execution=0.
        if quantity>0:
            if i==last-1 or ends[i] or o<=floor:
                execution=o
            elif l<=floor:
                execution=max(.01,floor)
            elif h>=target:
                execution=target
            if execution>0:
                cash+=quantity*execution*(1-rate)-fee
                quantity=0.
                closed+=1
                wins+=int(cash>before)
                gross_wins+=int(execution>entry)
        mark=cash if quantity==0 else cash+quantity*c*(1-rate)-fee
        peak=max(peak,mark)
        max_drawdown=max(max_drawdown,1-mark/peak)
    return cash/CAPITAL-1,max_drawdown,closed,wins,gross_wins


def evaluate(root,job,days):
    bars=load(root,job,days).reset_index(drop=True)
    groups=bars.groupby("session")
    prior=groups.agg(low=("low","min"),high=("high","max")).reindex(days.index).shift()
    limit=bars.session.map(prior.high).to_numpy()
    bars["bucket"]=groups.cumcount()//3
    b=bars.groupby(["session","bucket"],sort=True).agg(
        open=("open","first"),high=("high","max"),low=("low","min"),
        close=("close","last"),last=("timestamp","last"))
    sessions=b.index.get_level_values(0)
    lows=prior.low.reindex(sessions).to_numpy()
    ending=np.r_[sessions[1:]!=sessions[:-1],True]
    ends=bars.session.ne(bars.session.shift(-1)).to_numpy()
    tape=np.ascontiguousarray(bars[list(PACK)].to_numpy(dtype=float))
    capacity=((bars.close*bars.volume.where(bars.volume>0)).rolling(8).min().fillna(0)*.001).shift(fill_value=0).to_numpy()
    loc=bars.timestamp.searchsorted(b["last"].to_numpy())+1
    boundary=int(bars.session.searchsorted(SPLIT))
    masks={lookback:sequence(b[list(PACK)].to_numpy(dtype=float),ending,lows,lookback) for lookback in (4,8)}
    rows={name:[] for name,_,_ in MODELS}
    for lookback,stop,target in GRID:
        anchor=masks[lookback][:,0 if stop=="sweep" else 1]
        chosen=(loc<len(tape))&~ending&np.isfinite(anchor)
        stops=np.full(len(tape),np.nan)
        stops[loc[chosen]]=anchor[chosen]
        for name,bps,fee in MODELS:
            row={"lookback_15m_bars":lookback,"stop":stop,"target":target}
            for phase,first,last in (("training",0,boundary),("later",boundary,len(tape))):
                net,dd,trades,wins,gross=simulate(tape,limit,ends,capacity,stops,target=="prior_high",
                                             first,last,bps/10000,fee)
                row[phase]={"net":net,"drawdown":dd,"trades":trades,"wins":wins,"gross_wins":gross}
            rows[name].append(row)
    return rows


def run(root,out):
    src=root/"results/prior-day-fvg-cohort-v1"
    pins=out/"plan.json"
    deps=("amd_smc_screen.py","prior_day_fvg_cohort.py","prior_day_fvg_replay.py","available_intraday_screen.py")
    code={p.name:digest(p) for p in [Path(__file__),*(Path(__file__).with_name(x) for x in deps)]}
    if not pins.exists():
        original=read(src/"report.json")
        if original["state"]!="complete":
            raise ValueError("Baseline cohort still active")
        scope=read(src/"plan.json")
        jobs=[job for job in scope["jobs"] if job["symbol"] not in original["excluded"]]
        assert len(jobs)==original["eligible_symbols"]
        atomic_json(pins,{"code":code,"baseline_plan_sha256":digest(src/"plan.json"),
                      "baseline_report_sha256":digest(src/"report.json"),
                      "jobs":jobs,"models":MODELS,"definitions":scope["definitions"],"dates":scope["dates"],
                      "risks":["Cost scenarios are sensitivity inputs, not measurements of actual execution.",
                               "The spread/slippage assumption and commission influence position sizing.",
                               "Gap risk, adverse selection and live liquidity can differ from modeled fills."]})
    manifest=read(pins)
    if (manifest["code"]!=code or manifest["baseline_plan_sha256"]!=digest(src/"plan.json")
            or manifest["baseline_report_sha256"]!=digest(src/"report.json")):
        raise ValueError("Frozen costs, baseline or implementations changed")
    pin=digest(pins)
    paths=out/"checkpoints"
    paths.mkdir(exist_ok=True)
    outcomes={name:[] for name,_,_ in MODELS}
    restored=0
    checked=0
    days=schedule("5m","US")

    def publish(state,symbol=None,error=None):
        p={"state":state,"pid":os.getpid(),"checked":checked,"target":len(manifest["jobs"]),
           "cost_scenario_replays":checked*len(GRID)*len(MODELS),
           "baseline_reproductions":checked,"restored_checkpoints":restored,
           "official_evaluations":0,"symbol":symbol,"updated_utc":now(),"error":error}
        atomic_json(out/"progress.json",p)
        if state=="complete" or checked%10==0:
            aggregates={}
            for key, rows in outcomes.items():
                values=summarize(rows)
                for v in values:
                    idx=GRID.index((v["lookback_15m_bars"],v["stop"],v["target"]))
                    for phase in ("training","later"):
                        gross=sum(x[idx][phase]["gross_wins"] for x in rows)
                        v[phase]["gross_wins"]=gross
                        trades=v[phase]["trades"]
                        v[phase]["gross_win_rate"]=gross/trades if trades else None
                        v[phase]["net_win_rate"]=v[phase]["wins"]/trades if trades else None
                aggregates[key]=values
            atomic_json(out/"report.json",{**p,"summary":aggregates,"models":MODELS,"plan_sha256":pin,
                        "dates":manifest["dates"],"risks":manifest["risks"]})

    publish("running")
    for job in manifest["jobs"]:
        symbol=job["symbol"]
        path=paths/(symbol+".json")
        try:
            baseline=src/"checkpoints"/(symbol+".json")
            expected=read(baseline)
            if expected["plan_sha256"] != manifest["baseline_plan_sha256"]:
                raise ValueError("Unexpected baseline checkpoint")
            if path.exists():
                cached=read(path)
                if cached["plan_sha256"]!=pin or cached["baseline_sha256"]!=digest(baseline):
                    raise ValueError("Unexpected cost checkpoint")
                rows=cached["rows"]
                restored+=1
            else:
                check(root)
                rows=evaluate(root,job,days)
                if len(rows["original_stress"])!=len(GRID):
                    raise ValueError("Incomplete baseline verification")
                for old,new in zip(expected["rows"],rows["original_stress"]):
                    for phase in ("training","later"):
                        if any(old[phase][key]!=new[phase][key] for key in ("net","drawdown","trades","wins")):
                            raise ValueError(f"Stress scenario did not reproduce {symbol}")
                atomic_json(path,{"plan_sha256":pin,"baseline_sha256":digest(baseline),"rows":rows})
            for model,data in rows.items():
                outcomes[model].append(data)
            checked+=1
            publish("running",symbol)
        except Exception as exc:
            publish("failed",symbol,f"{type(exc).__name__}: {exc}")
            raise
    publish("complete")


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    with exclusive(a.out/"worker.lock"):
        run(a.root,a.out)
