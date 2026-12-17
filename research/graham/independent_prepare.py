"""Build a verified, private audit panel from the existing market-data archive."""
import argparse
import hashlib
import json
from pathlib import Path
import pickle
import time

from independent_data import LocalData
from independent_panel import Panel


def prepare(root, output, market, cutoff):
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"panel_{market}.pkl"
    if target.exists():
        raise FileExistsError(f"Choose a new run path to rebuild {target.name}")
    started = time.perf_counter()
    with LocalData(root) as source:
        panel = Panel(source, market, "1998-01-01", cutoff)
    temp = target.with_suffix(".tmp")
    with temp.open("wb") as f:
        pickle.dump(panel, f, protocol=5)
    temp.replace(target)
    with target.open("rb") as f:
        checksum = hashlib.file_digest(f, "sha256").hexdigest()
    status = {
        "market": market, "range": [str(panel.dates[0].date()), str(panel.dates[-1].date())],
        "sessions": len(panel.dates), "audit": panel.audit, "private_panel_sha256": checksum,
        "seconds": round(time.perf_counter() - started, 2),
    }
    (output / f"inputs_{market}.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
    print(json.dumps(status), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--lab", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--market", choices=["CA", "US"], required=True)
    cli.add_argument("--cutoff", default="2026-11-30")
    args = cli.parse_args()
    prepare(args.lab, args.output, args.market, args.cutoff)


if __name__ == "__main__":
    main()
