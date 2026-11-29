"""Parity-gated bit-packed CPU worker for the existing forty-condition sweep."""
import argparse
from pathlib import Path
from statistics import median
from time import perf_counter

from numba import njit
import numpy as np

import accelerated_forty_grid as accelerator
from available_intraday_screen import digest, now
from daily_campaign import exclusive
from eodhd import atomic_json
import forty_condition_grid as campaign
from run_universe import read


REFERENCE_COMPUTE = campaign.compute
REFERENCE_DECODE = campaign.decode
BATCH = campaign.BATCH


class SequentialDecoder:
    """Increment adjacent combinations while retaining exact random access."""
    def __init__(self):
        self.last = {}

    def __call__(self, n, depth, rank):
        key = (n,depth)
        old = self.last.get(key)
        if old is not None:
            previous, value = old
            if rank == previous:
                return value
            if rank == previous+1:
                start = depth-1
                while value[start] == n-depth+start:
                    start -= 1
                v = value[:start]+list(range(value[start]+1,value[start]+1+depth-start))
                self.last[key] = (rank,v)
                return v
        result = REFERENCE_DECODE(n,depth,rank)
        self.last[key] = (rank,result)
        return result


def pack(features):
    raw=np.packbits(features,axis=1,bitorder="little")
    extra=(-raw.shape[1])%8
    if extra:
        raw=np.pad(raw,((0,0),(0,extra)))
    return np.ascontiguousarray(raw).view("<u8")


@njit
def first_bit(value):
    shift=0
    for width in (32,16,8,4,2,1):
        mask=(np.uint64(1)<<np.uint64(width))-np.uint64(1)
        if value&mask==0:
            shift+=width
            value>>=np.uint64(width)
    return shift


@njit
def compute_packed(prices, bits, atr, cap, first, mid, selections, exits):
    n=len(prices)
    ends=np.zeros(n,np.bool_)
    reversal=np.zeros(n,np.uint8)
    output=np.zeros((len(selections),2,4))
    old_times=np.empty(n,np.int64)
    new_times=np.empty(n,np.int64)
    last_count=-1
    count=0
    previous=np.full(selections.shape[1],-1)
    cache=np.zeros((18,2,4))
    recorded=np.zeros(18,np.bool_)
    for j in range(len(selections)):
        selected=selections[j]
        if not np.array_equal(previous,selected):
            carry=np.uint64(0)
            count=0
            for w in range(bits.shape[1]):
                state=bits[selected[0],w]
                for k in range(1,len(selected)):
                    if state==0:
                        break
                    state &= bits[selected[k],w]
                edge=state&~((state<<np.uint64(1))|carry)
                carry=state>>np.uint64(63)
                while edge!=0:
                    new_times[count]=64*w+first_bit(edge)
                    count+=1
                    edge&=edge-np.uint64(1)
            if last_count!=count or not np.array_equal(old_times[:count],new_times[:count]):
                old_times,new_times=new_times,old_times
                last_count=count
                recorded[:]=False
            previous=selected
        if count==0:
            continue
        target,stop,hold=exits[j]
        ex=(0 if target==0. else 6 if target==2. else 12)+(0 if stop==1. else 3)+(0 if hold==5 else 1 if hold==10 else 2)
        if not recorded[ex]:
            for side,lo,hi in ((0,first,mid),(1,mid,n)):
                a,b,c,d=campaign.replay(prices,ends,old_times[:count],reversal,atr,atr,cap,0,target,stop,int(hold),lo,hi)
                cache[ex,side,0]=a
                cache[ex,side,1]=b
                cache[ex,side,2]=c
                cache[ex,side,3]=d
            recorded[ex]=True
        output[j]=cache[ex]
    return output


def compiled_worker():
    arrays={}
    def score(prices,features,atr,cap,first,mid,selections,exits):
        key=id(features)
        if key not in arrays:
            arrays[key]=pack(features)
        return compute_packed(prices,arrays[key],atr,cap,first,mid,selections,exits)
    return score


def arrays(depth,start,size,decoder):
    ids=range(start,start+size)
    sel=np.asarray([decoder(campaign.N,depth,i//len(campaign.EXITS)) for i in ids])
    ex=np.asarray([campaign.EXITS[i%len(campaign.EXITS)] for i in ids])
    return sel,ex


def timed(panel, depth, start, size, engine, decoder):
    at=perf_counter()
    selections,exits=arrays(depth,start,size,decoder)
    values=np.zeros((size,2,4))
    for tape in panel:
        values+=engine(*tape,selections,exits)
    return values,perf_counter()-at


def benchmark(root,out):
    scope=read(out/"plan.json")
    snapshot=read(out/"checkpoint.json")
    panel=campaign.load_inputs(scope)
    from functools import lru_cache
    current=lru_cache(maxsize=512)(REFERENCE_DECODE)
    proposed=SequentialDecoder()
    kernel=compiled_worker()
    first=snapshot["offsets"]["2"]
    a,_=timed(panel,2,first,BATCH,REFERENCE_COMPUTE,current)
    b,_=timed(panel,2,first,BATCH,kernel,proposed)
    np.testing.assert_array_equal(a,b)
    records=[]
    for depth in (1,2,2,3,8,20,39):
        max_rank=campaign.TOTALS[str(depth)]-BATCH
        offset=max(0,min(max_rank,snapshot["offsets"][str(depth)]+BATCH*len(records)))
        a,t1=timed(panel,depth,offset,BATCH,REFERENCE_COMPUTE,current)
        b,t2=timed(panel,depth,offset,BATCH,kernel,proposed)
        np.testing.assert_array_equal(a,b)
        records.append({"depth":depth,"candidate_offset":offset,"old_seconds":t1,"new_seconds":t2,
                        "rows_verified":BATCH*len(panel)*2,"speedup":t1/t2})
    pairs=[r for r in records if r["depth"]==2]
    best=median(p["old_seconds"] for p in pairs)/median(p["new_seconds"] for p in pairs)
    mixweights={1:0.,2:.5,3:.125,8:.125,20:.125,39:.125}
    mixbefore=sum(mixweights[d]*median(r["old_seconds"] for r in records if r["depth"]==d) for d in mixweights)
    mixafter=sum(mixweights[d]*median(r["new_seconds"] for r in records if r["depth"]==d) for d in mixweights)
    if min(mixbefore/mixafter,best)<=1.:
        raise ValueError("Bit-packed route did not beat the current worker")
    atomic_json(out/"bitpacked_evidence.json",{"state":"pass","utc":now(),"kernel_sha256":digest(Path(__file__)),
                    "plan_sha256":digest(out/"plan.json"),"parity":"Exact for all audited outcomes and tape splits.",
                    "mix_compute_speedup":mixbefore/mixafter,"pair_compute_speedup":best,"samples":records})
    print("Pair and mixed batch compute speedups",best,mixbefore/mixafter,flush=True)


def run(root,out):
    evidence=read(out/"bitpacked_evidence.json")
    if (evidence["state"]!="pass" or evidence["kernel_sha256"]!=digest(Path(__file__))
            or evidence["plan_sha256"]!=digest(out/"plan.json")):
        raise ValueError("Bit-packed worker lacks matching parity evidence")
    device=accelerator.NvidiaTemperatures()
    campaign.decode=SequentialDecoder()
    campaign.compute=compiled_worker()
    campaign.check=lambda directory:accelerator.accelerated_check(directory,device)
    atomic_json(out/"bitpacked_active.json",{"plan_sha256":evidence["plan_sha256"],
                "kernel_sha256":evidence["kernel_sha256"],"started_utc":now()})
    campaign.run(root,out)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--benchmark",action="store_true")
    a=p.parse_args()
    if a.benchmark:
        benchmark(a.root,a.out)
    else:
        with exclusive(a.out/"worker.lock"):
            run(a.root,a.out)
