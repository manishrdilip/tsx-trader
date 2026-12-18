"""Replay frozen Canadian finalists with dated issuer cash and successor evidence."""

import argparse
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass, replace
import json
from pathlib import Path
import pickle

import numpy as np
import pandas as pd

from independent_engine import Terminal
from independent_run import digest, freeze_code, get_json, simulate, write_json


@dataclass(frozen=True)
class CashEvent:
    symbol: str
    amount_cad: float
    first_no_fill: str
    credit_session: str
    released_or_effective: str
    sources: tuple[str, ...]
    timing: str


EVENTS = (
    CashEvent(
        "NSU.TO", 6., "2019-03-11", "2019-03-13", "2019-03-12",
        (
            "https://www.zijinmining.com/upload/file/2019/03/13/4bf4c42ec80648099e3650a429cec913.pdf",
            "https://cdcc.ca/u_avis_en/035-19_en.pdf",
        ),
        "Shares delisted at the March 8 close. Zijin reported compulsory acquisition complete by 5 p.m. March 12. Credit at the following session is a modeled cash date.",
    ),
    CashEvent(
        "TRQ.TO", 43., "2022-12-19", "2022-12-20", "2022-12-16",
        (
            "https://www.sec.gov/Archives/edgar/data/1158041/000115752322001751/a53077747ex99_1.htm",
            "https://www.sec.gov/Archives/edgar/data/1158041/000119312522310018/d394397dex992.htm",
        ),
        "Conservative first-open exclusion after the arrangement completed December 16. The issuer reports TSX listing ended December 19 at the close. The December 19 exclusion is a scenario, and December 20 credit reflects the next session.",
    ),
    CashEvent(
        "UNS.TO", 48., "2023-08-02", "2023-08-03", "2023-08-01",
        (
            "https://investor.lkqcorp.com/news/news-details/2023/LKQ-Corporation-Completes-Acquisition-of-Uni-Select-Inc/default.aspx",
            "https://www.sec.gov/Archives/edgar/data/1065696/000106569623000066/lkq-20230801.htm",
        ),
        "Conservative first-open exclusion after completion August 1. LKQ reports funding the depositary and payment as soon as reasonably practicable. August 3 models cash availability.",
    ),
    CashEvent(
        "GIVX.TO", 1.50, "2024-11-08", "2024-11-12", "2024-11-08",
        ("https://www.newsfilecorp.com/release/229279",),
        "Arrangement effective November 8 at 12:01 a.m. Toronto time. Givex expected TSX delisting around November 11. November 12 models cash availability.",
    ),
)


def apply_cash_events(panel, events=EVENTS):
    """Mask delivery after the declared cutoff and apply evidenced cash terms."""
    existing = {event.sym: event for event in panel.actions.terminals}
    cutoffs, own_events, evidence = {}, [], {}
    for event in events:
        sym = event.symbol
        first_date, pay = pd.Timestamp(event.first_no_fill), pd.Timestamp(event.credit_session)
        if pay not in panel.dates or first_date not in panel.dates or pay < first_date:
            raise ValueError("Cash evidence requires ordered, named Canadian exchange sessions")
        if sym not in panel.raw_open:
            evidence[sym] = {"status": "absent_from_original_panel"}
            continue
        orig = existing.get(sym)
        if orig is not None and orig.cash_per_share is not None and not np.isclose(
            orig.cash_per_share, event.amount_cad, rtol=0., atol=1e-10
        ):
            raise ValueError("Issuer cash conflicts with an existing documented payout")
        cutoffs[sym] = first_date
        mask = panel.dates >= first_date
        open_values = panel.raw_open.loc[mask, sym].to_numpy(dtype=float)
        close_values = panel.raw_close.loc[mask, sym].to_numpy(dtype=float)
        evidence[sym] = {
            "status": "admitted",
            "positive_open_rows_excluded_under_timing_scenario": int((np.isfinite(open_values) & (open_values > 0)).sum()),
            "positive_close_rows_excluded_under_timing_scenario": int((np.isfinite(close_values) & (close_values > 0)).sum()),
        }
        for column in ("raw_open", "raw_close", "adj", "dvol20"):
            getattr(panel, column).loc[mask, sym] = np.nan
        for key in ("div_history", "splits_by_symbol"):
            history = getattr(panel, key, {})
            if sym in history:
                history[sym] = [(date, value) for date, value in history[sym] if pd.Timestamp(date) < first_date]
        own_events.append(Terminal(pay, sym, event.amount_cad, event.sources[0]))

    def before_cutoff(symbol, date):
        return symbol not in cutoffs or pd.Timestamp(date) < cutoffs[symbol]

    panel.actions = replace(
        panel.actions,
        splits=tuple(event for event in panel.actions.splits if before_cutoff(event.sym, event.date)),
        dividends=tuple(event for event in panel.actions.dividends if before_cutoff(event.sym, event.ex_date)),
        terminals=tuple(event for event in panel.actions.terminals if event.sym not in cutoffs) + tuple(own_events),
    )
    panel.close = panel.raw_close
    for key in ("_independent_action_schedule", "_independent_execution_arrays"):
        panel.__dict__.pop(key, None)
    return evidence


def order_markers(folder, events=EVENTS):
    """Summarize exposure at the affected dates without relying on future prices."""
    fills = get_json(folder / "execution.json")
    trades = pd.read_parquet(folder / "trades.parquet")
    totals = {}
    for event in events:
        sym = event.symbol
        date = event.first_no_fill
        pay = event.credit_session
        scoped = [item for item in fills["orders"] if item.get("sym") == sym and item.get("status") == "filled"]
        early_buys = [item for item in scoped if item["side"] == "buy" and item["date"] < date]
        early_exits = [item for item in scoped if item["side"] == "sell" and item["date"] < date]
        still_open = any(item.get("symbol") == sym and item.get("reason") == "no_final_open"
                         for item in fills["unresolved"])
        affected = trades[trades.sym.eq(sym)]
        entry, exit_ = pd.to_datetime(affected.entry), pd.to_datetime(affected.exit)
        cutoff = pd.Timestamp(date)
        held = bool(((entry < cutoff) & (exit_ >= cutoff)).any() or (early_buys and still_open))
        credits = affected[affected.why.eq("documented_terminal") & exit_.eq(pd.Timestamp(pay))]
        totals[sym] = {
            "held_across_cutoff": held,
            "trade_log_buys_before": len(early_buys),
            "trade_log_sells_before": len(early_exits),
            "trade_log_fills_at_or_after_cutoff": sum(item["date"] >= date for item in scoped),
            "terminal_cash_records": len(credits),
            "terminal_shares": int(credits.shares.sum()) if len(credits) else 0,
            "terminal_cad": float(credits.shares.sum() * event.amount_cad) if len(credits) else 0.,
            "no_final_open": still_open,
        }
    return totals


def _assert_base_hashes(directory, scores, names):
    for name in names:
        files = scores[name]["private_artifact_sha256"]
        if set(files) != {"equity.parquet", "trades.parquet", "execution.json"}:
            raise ValueError("Frozen baseline lacks a complete private artifact set")
        if any(digest(directory / name / filename) != expected for filename, expected in files.items()):
            raise ValueError("Frozen baseline evidence failed its checksum")


def replay(root):
    root = root.resolve()
    frozen = root / "CA" / "FROZEN_FINALISTS.json"
    base_dir = root / "CA" / "final"
    base_checkpoint = base_dir / "CHECKPOINT.json"
    manifest_path = root / "CA" / "RUN_MANIFEST.json"
    source = get_json(frozen)
    manifest = get_json(manifest_path)["identity"]
    original = get_json(base_checkpoint)
    if manifest != source["identity"] or manifest != original["identity"] or freeze_code() != manifest["code"]:
        raise ValueError("Original Canadian run or replay code differs from its freeze")
    names = list(dict.fromkeys([*source["controls"], *source["finalists"]]))
    if not names or not set(names).issubset(original["results"]):
        raise ValueError("Original Canadian final replay is incomplete")
    reference = next(name for name in source["controls"] if name.endswith("_REFERENCE_APPROX"))
    _assert_base_hashes(base_dir, original["results"], names)

    panel_path = root / "panel_CA.pkl"
    if digest(panel_path) != manifest["inputs"]:
        raise ValueError("Prepared Canadian panel failed its frozen checksum")
    from canada_successor_alias import apply_mattr_alias
    alias_path = Path(__file__).with_name("canada_successor_alias.py")
    sector_path = root / "sectors_CA.json"
    sector_hash = digest(sector_path) if sector_path.exists() else None
    if sector_hash != manifest["sector_supplement"]:
        raise ValueError("Canadian sector supplement differs from the original run")
    with panel_path.open("rb") as f:
        panel = pickle.load(f)  # The frozen, locally produced panel is checksum-verified above.
    if panel.mkt != "CA":
        raise ValueError("Issuer cash sensitivity is Canadian only")
    if sector_hash:
        panel.sector.update(get_json(sector_path))
    alias_evidence = apply_mattr_alias(panel)
    evidence = apply_cash_events(panel)

    destination = root / "issuer_replay_CA"
    destination.mkdir(exist_ok=True)
    identity = {
        **manifest,
        "sensitivity": "four_dated_issuer_cash_events_and_MATR_successor",
        "base_checkpoint_sha256": digest(base_checkpoint),
        "frozen_finalists_sha256": digest(frozen),
        "sensitivity_script_sha256": digest(Path(__file__)),
        "successor_script_sha256": digest(alias_path),
    }
    plan = {
        "identity": identity, "public_issuer_inputs": [asdict(event) for event in EVENTS],
        "scope": "post-freeze sensitivity on the same Canadian finalists and controls",
        "notes": "All cash credit dates are modeled availability. Artifact files contain private derived values.",
        "selected_cases": names,
    }
    plan_path = destination / "PLAN.json"
    if plan_path.exists() and get_json(plan_path)["identity"] != identity:
        raise ValueError("The issuer sensitivity folder is already frozen to different inputs")
    write_json(plan_path, plan)
    with (destination / "replay.log").open("a", encoding="utf-8") as log, redirect_stdout(log):
        out, failures, _ = simulate(
            panel, destination / "final", "final", identity, selections=names,
        )

    comparisons = {}
    for name in names:
        if name not in out:
            continue
        base, adjusted = original["results"][name], out[name]
        if base["config"] != adjusted["config"]:
            raise ValueError("Sensitivity config no longer matches the base")
        comparisons[name] = {
            "base_net_profit_cad": base["net_profit_cad"],
            "sensitivity_net_profit_cad": adjusted["net_profit_cad"],
            "profit_change_cad": adjusted["ending_cad"] - base["ending_cad"],
            "base_max_drawdown": base["max_drawdown"],
            "sensitivity_max_drawdown": adjusted["max_drawdown"],
            "baseline_exposure": order_markers(base_dir / name),
            "sensitivity_exposure": order_markers(destination / "final" / name),
        }
        if any(e["trade_log_fills_at_or_after_cutoff"] for e in comparisons[name]["sensitivity_exposure"].values()):
            raise ValueError("Sensitivity executed at or after a prohibited opening date")
        if reference in out:
            comparisons[name]["excess_vs_sensitivity_reference_cad"] = adjusted["ending_cad"] - out[reference]["ending_cad"]

    summary = {
        "status": "PASS" if len(comparisons) == len(names) and not failures else "INCONCLUSIVE",
        "complete_replays": len(comparisons), "expected_replays": len(names),
        "failed_replays": len(failures), "issuer_inputs": evidence, "successor_inputs": alias_evidence,
        "reference": reference, "comparisons": comparisons,
    }
    write_json(destination / "SUMMARY_PRIVATE.json", summary)
    return {key: summary[key] for key in ("status", "complete_replays", "expected_replays", "failed_replays")}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path, help="frozen v3 audit output")
    args = cli.parse_args()
    status = replay(args.output)
    print(json.dumps(status))
    return int(status["status"] != "PASS")


if __name__ == "__main__":
    raise SystemExit(main())
