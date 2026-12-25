"""Use shared read-only price arrays for the same monthly VMM replay."""
from argparse import ArgumentParser
from dataclasses import replace
from pathlib import Path
import pickle
from time import monotonic
from types import SimpleNamespace

import numpy as np
import pandas as pd

from monthly_permanent import (DailyCache, FEES, FILL_MODELS, FINISH, FIRST, LAST, FastPermanent,
                              Permanent, RULES, apply_cash_events, apply_mattr_alias, compare,
                              digest, get_json, run, set_view, settings, write_json)

FIELDS = ("raw_open", "raw_close", "adj", "dvol20")


def open_compact(root):
    with (root / "LOCAL_INDEX.pkl").open("rb") as file:
        m = pickle.load(file)
    frames = {name: pd.DataFrame(np.load(root / f"LOCAL_{name}.npy", mmap_mode="r"),
                                 index=m["dates"], columns=m["symbols"], copy=False) for name in FIELDS}
    panel = SimpleNamespace(**frames, dates=m["dates"], actions=m["actions"],
                            stock_symbols=m["stocks"], mkt="CA")
    panel.close = panel.raw_close
    cache = DailyCache.__new__(DailyCache)
    cache.index = m["dates"]
    cache.day = {d: i for i, d in enumerate(cache.index)}
    cache.rows = m["rows"]
    return panel, cache, m["source"]


def prepare(archive, root):
    path = archive / "panel_CA.pkl"
    source = digest(path)
    if source != get_json(archive / "inputs_CA.json")["private_panel_sha256"]:
        raise ValueError("Input archive was changed")
    with path.open("rb") as file:
        panel = pickle.load(file)
    apply_mattr_alias(panel)
    apply_cash_events(panel)
    panel = set_view(panel, FINISH)
    cache = DailyCache(panel)
    candidates = {name for _, _, names in cache.rows.values() for name in names} | {"XIU.TO"}
    columns = panel.adj.columns
    selected = np.flatnonzero(columns.isin(candidates))
    root.mkdir(parents=True, exist_ok=True)
    for name in FIELDS:
        np.save(root / f"LOCAL_{name}.npy", getattr(panel, name).to_numpy(copy=False)[:, selected], allow_pickle=False)
    actions = replace(panel.actions, **{
        group: tuple(event for event in getattr(panel.actions, group) if event.sym in candidates)
        for group in ("splits", "dividends", "terminals", "reviews")
    })
    with (root / "LOCAL_INDEX.pkl").open("wb") as file:
        pickle.dump({"source": source, "dates": panel.dates, "symbols": columns[selected],
                     "stocks": tuple(s for s in panel.stock_symbols if s in candidates),
                     "actions": actions, "rows": {i: (weak[selected], gate, names)
                     for i, (weak, gate, names) in cache.rows.items()}}, file)
    compact, shortened, _ = open_compact(root)
    count = 0
    for mode, limit in FILL_MODELS.items():
        for rule in ("A", "F"):
            fee = FEES[count % len(FEES)]
            cfg = settings(fee, limit)
            start = "2018-01-01"
            reference, trades, _ = run(panel, Permanent(panel, rule, RULES, {}), cfg, start, FINISH, actions=panel.actions)
            actual, actual_trades, _ = run(compact, FastPermanent(compact, rule, shortened), cfg,
                                          start, FINISH, actions=compact.actions)
            pd.testing.assert_frame_equal(reference, actual, check_exact=True)
            pd.testing.assert_frame_equal(trades, actual_trades, check_exact=True)
            count += 1
            print("Shared array exact parity", mode, fee, rule, flush=True)
    write_json(root / "READY.json", {"input_sha256": source, "exact_checks": count, "columns": len(selected)})


def replay(root, output, worker, workers):
    if not 0 <= worker < workers:
        raise ValueError("Invalid worker")
    ready = get_json(root / "READY.json")
    panel, cache, source = open_compact(root)
    if ready["input_sha256"] != source or ready["exact_checks"] != 4:
        raise ValueError("Shared panel was not verified")
    months = pd.date_range(FIRST, LAST, freq="MS").strftime("%Y-%m-%d").tolist()
    for month in months[worker::workers]:
        target = output / f"{month}.json"
        if target.exists():
            old = get_json(target)
            if old["input_sha256"] != source or len(old["rows"]) != 4:
                raise ValueError(f"Invalid checkpoint {target.name}")
            continue
        since = monotonic()
        write_json(target, {"input_sha256": source, "rows": compare(panel, cache, month)})
        print(month, f"{monotonic() - since:.1f}s", flush=True)


if __name__ == "__main__":
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, required=True)
    ap.add_argument("--archive", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--worker", type=int, default=0)
    ap.add_argument("--workers", type=int, default=1)
    o = ap.parse_args()
    if o.archive:
        prepare(o.archive, o.root)
    else:
        replay(o.root, o.out, o.worker, o.workers)
