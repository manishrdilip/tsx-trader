"""Build or repair a private research panel without new market-data requests."""
import argparse
import hashlib
import json
from pathlib import Path
import pickle
import time

from independent_actions import validate_corporate_actions
from independent_data import LocalData
from independent_panel import Panel


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path, obj):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(obj, indent=2), encoding="utf-8")
    temp.replace(path)


def prepare(root, output, market, cutoff, repair_from=None):
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"panel_{market}.pkl"
    if target.exists():
        raise FileExistsError(f"Choose a new run path to rebuild {target.name}")
    started = time.perf_counter()
    parent_checksum = None
    if repair_from is None:
        with LocalData(root) as source:
            panel = Panel(source, market, "1998-01-01", cutoff)
    else:
        original = repair_from / target.name
        parent = json.loads((repair_from / f"inputs_{market}.json").read_text(encoding="utf-8"))
        parent_checksum = checksum(original)
        if parent["private_panel_sha256"] != parent_checksum:
            raise ValueError("Prior private panel failed verification")
        with original.open("rb") as f:
            panel = pickle.load(f)  # Audit cache built locally by this program.
        if getattr(panel.actions, "reviews", ()):
            raise ValueError("Repair requires the original unfiltered panel")
    verified = validate_corporate_actions(panel)
    write_json(output / f"action_review_{market}.json", {"aggregate": verified.counts, "exceptions": verified.exceptions})
    panel.audit["corporate_action_checks"] = verified.counts
    temp = target.with_suffix(".tmp")
    with temp.open("wb") as f:
        pickle.dump(panel, f, protocol=5)
    temp.replace(target)
    status = {
        "market": market, "range": [str(panel.dates[0].date()), str(panel.dates[-1].date())],
        "sessions": len(panel.dates), "audit": panel.audit, "private_panel_sha256": checksum(target),
        "parent_panel_sha256": parent_checksum,
        "seconds": round(time.perf_counter() - started, 2),
    }
    write_json(output / f"inputs_{market}.json", status)
    print(json.dumps(status), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--lab", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--market", choices=["CA", "US"], required=True)
    cli.add_argument("--cutoff", default="2026-11-30")
    cli.add_argument("--repair-from", type=Path, help="Reuse a checked private panel before action reconciliation")
    args = cli.parse_args()
    prepare(args.lab, args.output, args.market, args.cutoff, args.repair_from)


if __name__ == "__main__":
    main()
