"""Run a recoverable settings sweep over forty chart-condition families."""
import argparse
from functools import lru_cache
from itertools import product
from math import comb
import os
from pathlib import Path
from time import perf_counter

from numba import njit
import numpy as np
import pandas as pd

from available_intraday_screen import CAPITAL, FEE, FRICTION, PACK, check, digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
from run_universe import read
from seven_indicator_screen import replay


START, SPLIT, END = "2016-01-01", "2022-01-01", "2024-11-27"
PANEL = ("AAPL.US","AMD.US","NVDA.US","MSFT.US","JPM.US","SHOP.TO","RY.TO","TD.TO","CNR.TO","SU.TO")
EXITS = tuple(product((0.,2.,4.), (1.,2.), (5,10,20)))
BATCH = 2048
DEPTH_LIMIT = 40


def registry():
    groups = [
        ("above_sma_fast", (5,10,20)), ("above_sma_slow", (30,50,100,200)),
        ("fast_ema_above_medium", ((5,13),(8,21),(9,21),(13,30))),
        ("medium_ema_above_slow", ((13,45),(21,50),(30,65),(50,200))),
        ("fast_rsi_below", tuple(product(range(5,14),range(20,81)))),
        ("fast_rsi_above", tuple(product(range(5,14),range(20,81)))),
        ("slow_rsi_below", tuple(product(range(14,51),range(20,81)))),
        ("slow_rsi_above", tuple(product(range(14,51),range(20,81)))),
        ("rise_previous_bar", (0.,.005,.01)), ("drop_previous_bar",(0.,.005,.01)),
        ("positive_rate_of_change", tuple(product((3,5,10),(0.,.01,.03)))),
        ("negative_rate_of_change", tuple(product((5,10,20),(0.,.01,.03)))),
        ("short_breakout",(3,5,10)), ("short_breakdown",(3,5,10)),
        ("long_breakout",(15,20,30,55)), ("long_breakdown",(15,20,30,55)),
        ("reclaim_prior_low",(3,5,10,20)), ("reject_prior_high",(3,5,10,20)),
        ("gap_up",(0.,.005,.01)), ("gap_down",(0.,.005,.01)),
        ("large_green_body",(.5,.65,.8)), ("large_red_body",(.5,.65,.8)),
        ("long_lower_shadow",(.4,.55,.7)), ("long_upper_shadow",(.4,.55,.7)),
        ("inside_bar",(0.,.05,.10)), ("outside_bar",(0.,.05,.10)),
        ("tight_range",tuple(product((8,14,21),(.5,.65,.8)))),
        ("wide_range",tuple(product((8,14,21),(1.3,1.6,2.)))),
        ("upper_bollinger",tuple(product((12,20,30),(1.5,2.,2.5)))),
        ("lower_bollinger",tuple(product((12,20,30),(1.5,2.,2.5)))),
        ("three_bar_up_structure",(0.,.005,.01)), ("three_bar_down_structure",(0.,.005,.01)),
        ("macd_above_signal",tuple(product((8,12),(21,26),(5,9)))),
        ("macd_below_signal",tuple(product((8,12),(21,26),(5,9)))),
        ("volume_surge",tuple(product((8,12,20),(1.25,1.5,2.)))),
        ("volume_contraction",tuple(product((8,12,20),(.5,.7,.85)))),
        ("up_on_volume",tuple(product((8,12,20),(1.1,1.25,1.5)))),
        ("down_on_volume",tuple(product((8,12,20),(1.1,1.25,1.5)))),
        ("above_rolling_vwap",(8,12,20,30)), ("close_near_low",(.10,.15,.25)),
    ]
    return tuple((family,(value if isinstance(value,tuple) else (value,)))
                 for family,settings in groups for value in settings)


RULES = registry()
N = len(RULES)
TOTALS = {str(d):comb(N,d)*len(EXITS) for d in range(1,DEPTH_LIMIT+1)}
assert len({name for name,_ in RULES}) == 40 and len(set(RULES)) == N


def decode(n, depth, rank):
    """Unrank sorted combinations using binomial prefix lengths."""
    result = []
    lower = 0
    for left in range(depth,0,-1):
        origin = comb(n-lower,left)
        lo, hi = lower,n-left
        while lo < hi:
            mid = (lo+hi+1)//2
            if origin-comb(n-mid,left) <= rank:
                lo = mid
            else:
                hi = mid-1
        rank -= origin-comb(n-lo,left)
        result.append(lo)
        lower = lo+1
    if rank:
        raise ValueError("Candidate rank exceeds the frozen depth")
    return result


def indicators(bars):
    o,h,l,c,v = (bars[k] for k in (*PACK,"volume"))
    prev = c.shift()
    d = c.diff()
    ret = c/prev-1
    tr = pd.concat((h-l,(h-prev).abs(),(l-prev).abs()),axis=1).max(axis=1)
    body = c-o
    width = (h-l).replace(0,np.nan)
    v = v.where(v>0)
    @lru_cache(maxsize=16)
    def ema(w):
        return c.ewm(span=w,min_periods=w,adjust=False).mean()
    @lru_cache(maxsize=46)
    def rsi_value(w):
        up=d.clip(lower=0).ewm(alpha=1/w,min_periods=w,adjust=False).mean()
        down=(-d.clip(upper=0)).ewm(alpha=1/w,min_periods=w,adjust=False).mean()
        return 100*up/(up+down).replace(0,np.nan)

    def make(name, values):
        w = values[0]
        if name.startswith("above_sma"): return c > c.rolling(w).mean()
        if "ema_above" in name: return ema(w) > ema(values[1])
        if "_rsi_" in name:
            rsi=rsi_value(w)
            return rsi < values[1] if name.endswith("below") else rsi > values[1]
        if name == "rise_previous_bar": return ret > w
        if name == "drop_previous_bar": return ret < -w
        if name == "positive_rate_of_change": return c/c.shift(w)-1 > values[1]
        if name == "negative_rate_of_change": return c/c.shift(w)-1 < -values[1]
        if name.endswith("_breakout"): return c > h.shift().rolling(w).max()
        if name.endswith("_breakdown"): return c < l.shift().rolling(w).min()
        if name == "reclaim_prior_low":
            low=l.shift().rolling(w).min()
            return (l<low)&(c>low)
        if name == "reject_prior_high":
            high=h.shift().rolling(w).max()
            return (h>high)&(c<high)
        if name == "gap_up": return o > h.shift()*(1+w)
        if name == "gap_down": return o < l.shift()*(1-w)
        if name == "large_green_body": return body > w*width
        if name == "large_red_body": return -body > w*width
        if name == "long_lower_shadow": return np.minimum(o,c)-l > w*width
        if name == "long_upper_shadow": return h-np.maximum(o,c) > w*width
        if name == "inside_bar": return (h<h.shift()-w*width.shift())&(l>l.shift()+w*width.shift())
        if name == "outside_bar": return (h>h.shift()+w*width.shift())&(l<l.shift()-w*width.shift())
        if name == "tight_range": return tr < values[1]*tr.shift().rolling(w).mean()
        if name == "wide_range": return tr > values[1]*tr.shift().rolling(w).mean()
        if name.endswith("_bollinger"):
            r=c.rolling(w)
            mid,sigma=r.mean(),r.std(ddof=0)*values[1]
            return c>mid+sigma if name.startswith("upper") else c<mid-sigma
        if name == "three_bar_up_structure": return l > h.shift(2)*(1+w)
        if name == "three_bar_down_structure": return h < l.shift(2)*(1-w)
        if name.startswith("macd_"):
            diff=ema(w)-ema(values[1])
            avg=diff.ewm(span=values[2],min_periods=values[2],adjust=False).mean()
            return diff>avg if name=="macd_above_signal" else diff<avg
        if "volume" in name:
            prior=v.shift().rolling(w).median()
            recent=v/prior
            if name=="volume_contraction": return recent<values[1]
            above=recent>values[1]
            if name=="up_on_volume": return above&(c>prev)
            if name=="down_on_volume": return above&(c<prev)
            return above
        if name == "above_rolling_vwap": return c > (v*(h+l+c)/3).rolling(w).sum()/v.rolling(w).sum()
        if name == "close_near_low": return (c-l)<w*width
        raise ValueError(f"Unknown condition: {name}")
    matrix = np.empty((N,len(bars)),dtype=bool)
    for i,(name,setting) in enumerate(RULES):
        matrix[i] = make(name,setting).to_numpy(dtype=bool)
    return matrix,tr.rolling(14).mean().to_numpy()


def freeze(root,out,hashes):
    source=root/"results/chart-precursor-full-v1/plan.json"
    plan=read(source)
    inputs={}
    for symbol in PANEL:
        revision,path=plan["symbols"][symbol]["adjusted_daily"]
        base=Path(path).parent.parent
        files={p.as_posix():digest(p) for p in sorted(base.glob("year=*/bars.parquet"))
               if "2013" <= p.parent.name[5:] <= "2024"}
        if not files:
            raise ValueError(f"Missing pinned inputs for {symbol}")
        inputs[symbol]={"revision":revision,"files":files}
    atomic_json(out/"plan.json",{"scope":"provisional daily long-only parameter coverage",
                 "source_sha256":digest(source),"code":hashes,"inputs":inputs,
                 "rules":RULES,"parameter_count":N,"exit_target_atr_stop_atr_max_sessions":EXITS,
                 "sizes_by_depth":TOTALS,"dates":[START,SPLIT,END],
                 "costs":{"capital":CAPITAL,"fraction_per_side":FRICTION,"per_fill":FEE},
                 "entry":"AND of distinct predicates. Wait for the next open after qualification changes from false to true.",
                 "exit":"ATR bracket and clock; use stop first if both touched; liquidate at split's last open.",
                 "coverage":"Canonical unordered predicate sets including distinct settings of the same family. Alternate depth-first coverage of singles and pairs with a cycle across depths 3 through 40.",
                 "limitations":"Equal-weight summary of individual USD or CAD sleeves. Research data ends in 2024. No final holdout."})


def load_inputs(plan):
    panel=[]
    for name, entry in plan["inputs"].items():
        files=entry["files"]
        if any(digest(Path(p)) != checksum for p,checksum in files.items()):
            raise ValueError(f"Data files changed for {name}")
        b=pd.read_parquet(list(files),columns=["session",*PACK,"adjusted_close","volume"])
        b=b[b.session<END].sort_values("session")
        if b.session.duplicated().any():
            raise ValueError(f"Overlapping daily bars for {name}")
        c=b.close.copy()
        for k in PACK:
            b[k] *= b.adjusted_close/c
        if not np.isfinite(b[list(PACK)].to_numpy()).all() or b[list(PACK)].le(0).any().any():
            raise ValueError(f"Invalid prices for {name}")
        features,atr=indicators(b)
        cap=(c*b.volume.where(b.volume>0)).rolling(20).min().to_numpy()*.0001
        first=int(b.session.searchsorted(START))
        mid=int(b.session.searchsorted(SPLIT))
        panel.append((np.ascontiguousarray(b[list(PACK)].to_numpy(dtype=float)),features,atr,cap,first,mid))
    return panel


@njit
def compute(prices, features, atr, cap, first, mid, combinations, exits):
    n = len(prices)
    end_session = np.zeros(n,np.bool_)
    reverse = np.zeros(n,np.uint8)
    average = np.zeros(n)
    results = np.empty((len(combinations),2,4))
    last_signal = np.empty(n,np.bool_)
    times = np.empty(0,np.int64)
    prior_set = np.full(combinations.shape[1],-1)
    for j in range(len(combinations)):
        selected=combinations[j]
        if not np.array_equal(selected,prior_set):
            active=False
            for i in range(n):
                value=True
                for k in selected:
                    if not features[k,i]:
                        value=False
                        break
                last_signal[i] = value and not active
                active=value
            times=np.flatnonzero(last_signal)
            prior_set=selected
        target,stop,hold=exits[j]
        for side,lo,hi in ((0,first,mid),(1,mid,n)):
            net,dd,trades,held = replay(prices,end_session,times,reverse,average,atr,cap,0,target,stop,int(hold),lo,hi)
            results[j,side,0] = net
            results[j,side,1] = dd
            results[j,side,2] = trades
            results[j,side,3] = held
    return results


def run(root,out):
    code=Path(__file__)
    deps={p.name:digest(p) for p in (code,code.with_name("seven_indicator_screen.py"),
                    code.with_name("available_intraday_screen.py"))}
    pin=out/"plan.json"
    if not pin.exists():
        freeze(root,out,deps)
    plan=read(pin)
    if plan["code"] != deps:
        raise ValueError("Frozen code changed")
    fingerprint=digest(pin)
    ledger=out/"checkpoint.json"
    offsets={str(d):0 for d in range(1,DEPTH_LIMIT+1)}
    state=read(ledger) if ledger.exists() else {"plan_sha256":fingerprint,"completed":0,"batches":0,
              "offsets":offsets,"top100":[],"with_trades":0,"candidate_return_sums":[0.,0.]}
    if state["plan_sha256"] != fingerprint or sum(state["offsets"].values()) != state["completed"]:
        raise ValueError("Checkpoint mismatch")
    panel=load_inputs(plan)
    started=perf_counter()
    while True:
        check(root)
        positions=state["offsets"]
        todo=[d for d in range(1,DEPTH_LIMIT+1) if positions[str(d)]<TOTALS[str(d)]]
        if not todo:
            break
        cycle = [d for d in todo if d > 2]
        if state["batches"] % 2 == 0 or not cycle:
            depth = todo[0]
        else:
            depth = cycle[(state["batches"]//2) % len(cycle)]
        key=str(depth)
        at=positions[key]
        end=min(at+BATCH,TOTALS[key])
        ids=list(range(at,end))
        selections=np.asarray([decode(N,depth,i//len(EXITS)) for i in ids])
        exits=np.asarray([EXITS[i%len(EXITS)] for i in ids])
        vals=np.zeros((len(ids),2,4))
        for tape in panel:
            vals+=compute(*tape,selections,exits)
        n=len(panel)
        proposed=[{"depth":depth,"index":i,"conditions":[RULES[k] for k in selections[j]],
                    "exit":EXITS[i%len(EXITS)],"train_net":float(v[0,0]/n),
                    "later_net":float(v[1,0]/n),"later_trades":int(v[1,2]),"later_mean_drawdown":float(v[1,1]/n)}
                   for j,(i,v) in enumerate(zip(ids,vals)) if v[0,2]>0]
        leaders=state["top100"]+proposed
        leaders.sort(key=lambda r:(-r["train_net"],r["depth"],r["index"]))
        positions[key]=end
        state.update(top100=leaders[:100], completed=sum(positions.values()),batches=state["batches"]+1,
                     with_trades=state["with_trades"]+int((vals[:,:,2].sum(axis=1)>0).sum()),
                     candidate_return_sums=(np.asarray(state["candidate_return_sums"])+vals[:,:,0].sum(axis=0)/n).tolist())
        atomic_json(ledger,state)
        confirm=read(ledger)
        if confirm["plan_sha256"]!=fingerprint or confirm["offsets"]!=positions:
            raise ValueError("Checkpoint verification failed")
        atomic_json(out/"progress.json",{"state":"running","pid":os.getpid(),"workers":1,
                    "completed_candidates":state["completed"],"symbol_rule_replays":n*state["completed"],
                    "executed_with_trades":state["with_trades"],"unique_setting_predicates":N,
                    "depth_finished":depth,"candidate_by_depth":positions,"last_depth_range":[at,end],
                    "batches":state["batches"],"official_evaluations":0,"elapsed":perf_counter()-started,
                    "updated_utc":now()})
    atomic_json(out/"progress.json",{"state":"complete","candidates":state["completed"],
                                     "official_evaluations":0,"updated_utc":now()})


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("out",type=Path)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    with exclusive(args.out/"worker.lock"):
        run(args.root,args.out)
