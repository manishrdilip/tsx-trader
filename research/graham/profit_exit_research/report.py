"""Render the frozen experiment's main fee schedule and later-period gates."""
from argparse import ArgumentParser
from pathlib import Path
import json


def show(value, pattern):
    return format(value, pattern) if value is not None else "—"


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("aggregate", type=Path)
    parser.add_argument("report", type=Path)
    parser.add_argument("--limits", type=Path)
    parser.add_argument("--verification", type=Path)
    args = parser.parse_args()
    study = json.loads(args.aggregate.read_text(encoding="utf-8-sig"))
    gates = study["later_slice_gate"]
    limits = json.loads(args.limits.read_text(encoding="utf-8-sig")) if args.limits else None
    verification = json.loads(args.verification.read_text(encoding="utf-8-sig")) if args.verification else None
    header = [
        "# Profit exit rule - needs Dilip's decision", "",
        "Offline research only. The VMM workflow, production planner, broker adapter, account flags and credentials were not changed.", "",
        "## Prior Stock project evidence", "",
        "- The Nov. 9 exit grid studied roughly 390 versions on 586 surviving TSX stocks. Baseline CAGR was 21.7% with 45.9% drawdown. Locking 3% after a 13% gain yielded 20.5–23.8% CAGR, with favorable robustness in 3 of 10 tests. The 20%-to-break-even lock was described as weak. Tight 5–10% trails returned about 1–16% CAGR. The winning 28% trail with a further-drop re-entry condition returned 27.6% CAGR and 37.6% drawdown, but the notes flag survivor bias, in-sample selection, and a different next-close modeling convention. The existing trailing-stop family was not re-searched.",
        "- The weekly lessons record that fixed 10% and 15% entry stops cost about 2–5 percentage points annually. A 20% fixed entry stop offered no clear gain. A sell limit missed a falling session in one recorded case. Rebuy-on-bounce had already been rejected. The old records reviewed did not list these exact half-sale or fixed +25% exit rules.",
        "- The new evidence for revisiting the break-even mechanism is the delisted-inclusive panel, separate current account profiles, and next-open rather than next-close execution. A 12% trail armed only after +15% is distinct from the rejected unconditional tight trails.", "",
        "## Results", "",
        "C$5,000 per account, whole shares, no leverage, 0.50% trading cost per side plus modeled liquidity slippage. The accompanying aggregate also contains the 0.30% sensitivity. Earlier is 2003–2017 and later is 2018–November 2026. The thresholds were fixed before this replay. Both historical slices have been studied previously and do not constitute a fresh holdout. The Canadian panel contains 5,286 priced common listings, including 2,893 delisted. The modeled baseline applies the pinned default TFSA and RRSP signals. Unresolved corporate-action records remain in the aggregate.", "",
        "A = reference, B = half at +20%, C = half at +30%, D = arm 12% trail at +15%, E = arm entry-price stop at +20%, F = full at +25%. A former winner is a position that gained at least 20% on a close and later closed at a cumulative net loss. Trade averages and counts are per closed position; the two legs of a half sale are combined. Average wins and losses are in CAD.", "",
        "| Account | Slice | Rule | CAGR | Max drawdown | Return / drawdown | Win rate | Avg win | Avg loss | Trades / yr | Winners to losses | Limit replay CAGR / drawdown |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for account, windows in study["panels"].items():
        for window, levels in windows.items():
            for rule, metric in levels["0.005"].items():
                items = [account, window, rule, show(metric["CAGR"], ".2%"), show(metric["max_drawdown"], ".2%"),
                         show(metric["return_drawdown"], ".3f"), show(metric["win_rate"], ".1%"),
                         show(metric["average_win_CAD"], ",.2f"), show(metric["average_loss_CAD"], ",.2f"),
                         show(metric["trades_per_year"], ".1f"), str(metric["winners_became_losses"])]
                sensitivity = limits["panels"][account]["later"]["0.005"][rule] if limits and window == "later" else None
                items.append(f'{sensitivity["CAGR"]:.2%} / {sensitivity["max_drawdown"]:.2%}' if sensitivity else "—")
                header.append("| " + " | ".join(items) + " |")
    header.extend(["", "## Decision", ""])
    common = set(study["protocol"]["rules"]) - {"A"}
    for account, rules in gates.items():
        passed = [name for name, gate in rules.items() if gate["passes_matched_proxy"]]
        header.append(f"- {account}: " + (f'{", ".join(passed)} passed the return/drawdown gate at both fees in the research proxy.'
                                         if passed else "No rule passed the return/drawdown gate at both fees."))
        if limits:
            after_limits = [name for name in passed if limits["later_slice_gate"][account][name]["passes_matched_proxy"]]
            header.append(f"  Still ahead under the opening-limit sensitivity: {', '.join(after_limits) if after_limits else 'none'}.")
            passed = after_limits
        common.intersection_update(passed)
    header.extend(["", f"Rules meeting the tested return/drawdown screens in both accounts: {', '.join(sorted(common)) if common else 'none'}.",
                   "", "The limit sensitivity used the production order limits of 101% of the prior close for buys and 97% for sells. An opening below a sell limit or above a buy limit did not fill. Daily OHLC cannot establish an intraday fill, so this sensitivity excludes them. ETF cash parking and intraday guards remain outside the reference.",
                   "", "The research baseline was verified against its unmodified offline counterpart for each of the 8 account/period/fee combinations. Production parity and actual broker average costs remain unverified.",
                   "", "The Dec. 24 tracked bot snapshots showed zero sell orders in either account and omitted broker average buy prices. The displayed 12-month return is a ranking input. It cannot be used as the gain on the held lot. No profit-exit stock list can be verified from those reports.", ""])
    if verification:
        lower = sum(row["lower_family_adjusted_annualized_return"] > 0
                    for row in verification["comparisons"].values())
        legs = verification["closed_fill_legs_checked"]
        header.extend(["## Verification", "",
                       f"{legs:,} closed fill legs audited across 48 replays. No same-session signal/fill or duplicate half sale was found. {lower} of 20 later comparisons showed a positive adjusted lower bound for incremental return. These development periods cannot establish prospective performance.", ""])
    args.report.write_text("\n".join(header), encoding="utf-8")


if __name__ == "__main__":
    main()
