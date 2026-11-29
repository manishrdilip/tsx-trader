"""Measure and accelerate the frozen forty-condition CPU campaign."""
import argparse
import ctypes
from functools import lru_cache
from pathlib import Path
import shutil
from statistics import median
from time import perf_counter, sleep

import numpy as np

from available_intraday_screen import digest, now
from campaign_watchdog import RESERVE, MemoryStatus, guard, health
from daily_campaign import exclusive
from eodhd import atomic_json
import forty_condition_grid as campaign
from profit_admission import cpu_guard
from run_universe import read


class NvidiaTemperatures:
    def __init__(self):
        executable = shutil.which("nvidia-smi")
        if not executable:
            raise OSError("NVIDIA driver tool unavailable")
        path = Path(executable).with_name("nvml.dll")
        self.driver = ctypes.CDLL(str(path))
        self.driver.nvmlInit_v2.restype = ctypes.c_int
        if self.driver.nvmlInit_v2() != 0:
            raise OSError("Unable to initialize NVML")
        count = ctypes.c_uint()
        if self.driver.nvmlDeviceGetCount_v2(ctypes.byref(count)) != 0 or not count.value:
            raise OSError("Unable to enumerate NVIDIA devices")
        self.handles = []
        handle_of = self.driver.nvmlDeviceGetHandleByIndex_v2
        handle_of.argtypes = [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)]
        for idx in range(count.value):
            handle = ctypes.c_void_p()
            if handle_of(idx, ctypes.byref(handle)) != 0:
                raise OSError("Unable to open NVIDIA device")
            self.handles.append(handle)
        self.sensor = self.driver.nvmlDeviceGetTemperature
        self.sensor.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)]

    def highest(self):
        values = []
        for handle in self.handles:
            current = ctypes.c_uint()
            if self.sensor(handle, 0, ctypes.byref(current)) != 0:
                return None
            if not 0 < current.value <= 125:
                return None
            values.append(current.value)
        return max(values)


def faster_health(root, device):
    thermal = device.highest()
    if thermal is None:
        return health(root)
    memory = MemoryStatus()
    memory.length = ctypes.sizeof(memory)
    valid = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory))
    return {"free_bytes": shutil.disk_usage(root).free,
            "memory_available_bytes": memory.available_physical if valid else None,
            "max_gpu_celsius": thermal, "updated_utc": now()}


def accelerated_check(root, device):
    while guard(faster_health(root, device)) or cpu_guard(root, 85) == "cpu_temperature":
        sleep(20)


def work(panel, depth, offset, decoder):
    start = perf_counter()
    ids = range(offset, offset+campaign.BATCH)
    selections = np.asarray([decoder(campaign.N, depth, i//len(campaign.EXITS)) for i in ids])
    exits = np.asarray([campaign.EXITS[i%len(campaign.EXITS)] for i in ids])
    scores = np.zeros((campaign.BATCH,2,4))
    for tape in panel:
        scores += campaign.compute(*tape,selections,exits)
    return scores, perf_counter()-start


def audit(root, out, device, decoder):
    plan = read(out/"plan.json")
    offsets = read(out/"checkpoint.json")["offsets"]
    accelerated_check(root, device)
    panel = campaign.load_inputs(plan)
    old_result, _ = work(panel, 2, offsets["2"], campaign.decode)
    new_result, _ = work(panel, 2, offsets["2"], decoder)
    np.testing.assert_array_equal(old_result,new_result)
    samples=[]
    for depth in (2, 3, 20, 39):
        for bump in (campaign.BATCH, campaign.BATCH*4):
            accelerated_check(root, device)
            begin=perf_counter()
            previous=health(root)
            full_old=(perf_counter()-begin)
            begin=perf_counter()
            current=faster_health(root,device)
            full_new=(perf_counter()-begin)
            if (previous["max_gpu_celsius"] is None or current["max_gpu_celsius"] is None
                    or abs(previous["max_gpu_celsius"]-current["max_gpu_celsius"])>3):
                raise ValueError("NVML and nvidia-smi temperatures do not agree")
            at=offsets[str(depth)]+bump
            base,t1=work(panel,depth,at,campaign.decode)
            faster,t2=work(panel,depth,at,decoder)
            np.testing.assert_array_equal(base,faster)
            samples.append({"depth":depth,"offset":at,"rows":campaign.BATCH*len(panel)*2,
                            "old_health_seconds":full_old,"native_health_seconds":full_new,
                            "old_compute_seconds":t1,"new_compute_seconds":t2,
                            "nvidia_smi_celsius":previous["max_gpu_celsius"],"nvml_celsius":current["max_gpu_celsius"]})
    before=median(x["old_health_seconds"]+x["old_compute_seconds"] for x in samples)
    after=median(x["native_health_seconds"]+x["new_compute_seconds"] for x in samples)
    if before<=after:
        raise ValueError("No verified speed gain")
    report={"state":"pass","utc":now(),"plan_sha256":digest(out/"plan.json"),
            "accelerator_sha256":digest(Path(__file__)),"samples":samples,
            "median_sample_seconds_before":before,"median_sample_seconds_after":after,
            "speedup_on_tested_batch_path":before/after,
            "replay_parity":"Every net result, drawdown, trade count and holding duration matched exactly.",
            "safety":{"free_ram_min_bytes":1024**3,"disk_reserve_bytes":RESERVE+256*1024**2,
                      "gpu_pause_at_celsius":85,"cpu_pause_at_celsius":85,
                      "sampling":"NVML queried every batch. Falls back to nvidia-smi when a reading is unavailable."}}
    atomic_json(out/"accelerator_evidence.json",report)
    print(report["speedup_on_tested_batch_path"],flush=True)


def main(root,out,benchmark):
    device=NvidiaTemperatures()
    decoder=lru_cache(maxsize=512)(campaign.decode)
    if benchmark:
        return audit(root,out,device,decoder)
    with exclusive(out/"worker.lock"):
        evidence=read(out/"accelerator_evidence.json")
        if (evidence["state"]!="pass" or evidence["plan_sha256"]!=digest(out/"plan.json")
                or evidence["accelerator_sha256"]!=digest(Path(__file__))):
            raise ValueError("Missing benchmark acceptance for this implementation")
        campaign.decode=decoder
        campaign.check=lambda directory:accelerated_check(directory,device)
        atomic_json(out/"accelerator_active.json",{"utc":now(),"implementation_sha256":digest(Path(__file__)),
                                                    "plan_sha256":evidence["plan_sha256"],"gpu_compute":False})
        campaign.run(root,out)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    p.add_argument("--benchmark",action="store_true")
    a=p.parse_args()
    main(a.root,a.out,a.benchmark)
