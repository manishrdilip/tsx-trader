"""Generate private reports from completed independent Graham market runs."""

import argparse
import json
from pathlib import Path

MARKETS = {"CA": "Canada", "US": "United States"}
REPORTS = ("FINAL_REPORT.md", "STRATEGY_MATRIX.md", "DATA_AUDIT.md", "FAILED_EXPERIMENTS.md", "MONEY_TABLE.md")
PHASES = ("train", "check", "final")


def money(value, signed=False):
    if value is None:
        return "—"
    sign = "-" if value < 0 else "+" if value > 0 and signed else ""
    return f"{sign}C${abs(value):,.2f}"


def percent(value):
    return "—" if value is None else f"{value:.2%}"


def text(value):
    return str(value).replace("|", r"\|").replace("\r", " ").replace("\n", " ")


def report_table(headers, rows):
    return [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
        *["| " + " | ".join(text(v) for v in row) + " |" for row in rows],
    ]


def load_markets(root, markets):
    reports = {}
    for market in markets:
        filename = root / market / "SUMMARY.json"
        if not filename.is_file():
            continue
        summary = json.loads(filename.read_text(encoding="utf-8"))
        missing = {"input_audit", "matrix", "reference", "controls", "train", "check", "final",
                   "stress", "validation", "errors", "unsupported", "promoted"} - summary.keys()
        if missing:
            raise ValueError(f"{filename} is missing runner keys: {', '.join(sorted(missing))}")
        if any(control not in summary["final"] for control in summary["controls"]):
            raise ValueError(f"{filename} is missing a required final control")
        reports[market] = summary
    if not reports:
        raise ValueError("No completed market SUMMARY.json files were found")
    return reports


def final_names(summary):
    return tuple(dict.fromkeys((*summary["controls"], *summary["matrix"].get("frozen_finalists", []))))


def title_for(name, summary):
    if name == summary["reference"]:
        return "VMM rules approximation"
    if name.startswith("INDEX_buy_and_hold"):
        return "Market ETF buy-and-hold"
    if name == "CASH":
        return "Cash"
    return name


def issuer_comparison(root, summaries):
    overlay = root / "issuer_replay_CA"
    status = overlay / "SUMMARY_PRIVATE.json"
    if "CA" not in summaries or not status.is_file():
        return {}
    check = overlay / "final" / "CHECKPOINT.json"
    completed = json.loads(status.read_text(encoding="utf-8"))
    results = json.loads(check.read_text(encoding="utf-8"))["results"] if check.is_file() else {}
    if completed["status"] != "PASS" or set(results) != set(final_names(summaries["CA"])):
        raise ValueError("Canadian issuer replay lacks the original frozen controls and finalists")
    return results


def money_lines(summaries, issuer=None):
    rows = []
    for market, item in summaries.items():
        period = issuer if market == "CA" and issuer else item["final"]
        ref = period[item["reference"]]
        for name in final_names(item):
            if name not in period:
                continue
            tested = period[name]
            title = title_for(name, item)
            if name == item["reference"] and market == "CA" and issuer:
                title += " with issuer reconciliation"
            rows.append((MARKETS[market], title,
                         money(tested.get("ending_cad")), money(tested.get("net_profit_cad"), signed=True),
                         money(tested["ending_cad"] - ref["ending_cad"], signed=True),
                         percent(tested.get("cagr")), percent(tested.get("max_drawdown"))))
    return report_table(("Market", "C$5,000 account", "Ending balance", "Net profit", "Difference vs VMM",
                         "CAGR", "Max drawdown"), rows)


def period_dates(item):
    periods = []
    for stage in PHASES:
        stats = item[stage].get(item["reference"], {})
        first, last = stats.get("first_session"), stats.get("last_session")
        if first and last:
            periods.append((stage, first, last))
    return periods


def final_report(summaries, requested, issuer=None):
    promoted = [(market, name) for market, summary in summaries.items() for name in summary["promoted"]]
    verdict = ("The audit recorded promotions in the completed markets." if promoted
               else "No candidate passed all criteria for promotion.")
    lines = ["# Independent Graham and VMM report", "", verdict,
             "Each replay started with C$5,000. Results include modeled trading costs and precede personal taxes.", ""]
    if promoted:
        lines += [f"- {MARKETS[market]} · {name}" for market, name in promoted] + [""]
    missing = [MARKETS[m] for m in requested if m not in summaries]
    if missing:
        lines += ["Completed market output is pending for " + ", ".join(missing) + ".", ""]
    for market, item in summaries.items():
        matrix = item["matrix"]
        picks = matrix.get("frozen_finalists", [])
        count = f"{matrix['completed_train']} training and {matrix['completed_check']} validation replays"
        lines += [f"- **{MARKETS[market]}** completed {count} against {matrix['configured_in_each_of_train_and_check']} "
                  f"configured strategies per window. The frozen list had {len(picks)} candidates and "
                  f"the final window completed {matrix['completed_final']} account replays."]
    lines += ["", "## Final window account outcomes", ""]
    if issuer:
        lines += ["Canada includes the issuer-reconciled replay for the frozen comparison. "
                  "The archived base Canadian stress tests and gates are shown in their original scope below.", ""]
    lines += [*money_lines(summaries, issuer), ""]
    for market, item in summaries.items():
        lines += [f"## {MARKETS[market]}", ""]
        periods = period_dates(item)
        if periods:
            lines += report_table(("Window", "First session", "Last session"), periods) + [""]
        lines += ["### Weekly P&L and execution", ""]
        rows = []
        final = issuer if market == "CA" and issuer else item["final"]
        for name in final_names(item):
            tested = final.get(name)
            if not tested:
                continue
            count = tested.get("weekly_observations")
            hit = f"{tested['weeks_at_least_cad150']}/{count}" if count is not None else "—"
            rows.append((
                title_for(name, item), money(tested.get("weekly_net_cad_mean")),
                money(tested.get("weekly_net_cad_median")), money(tested.get("weekly_net_cad_p05")),
                money(tested.get("weekly_net_cad_p95")), hit, tested.get("closed_trades", "—"),
                percent(tested.get("turnover_annual")),
            ))
        lines += report_table(("Rule", "Mean week", "Median week", "5th pct week", "95th pct week",
                               "Weeks at least C$150", "Closed trades", "Annual gross turnover / equity"), rows) + [""]
        if market == "CA" and issuer:
            lines += ["The following gates use the original frozen experiment before the issuer reconciliation. "
                      "Use the corrected table above to compare final Canadian profit and drawdown.", ""]
        for name in item["matrix"].get("frozen_finalists", []):
            state = item["validation"].get(name, {})
            bootstrap = state.get("bootstrap", {})
            interval = bootstrap.get("relative_annualized_ci95")
            gates = [
                (k.replace("_", " ").capitalize(), v)
                for k, v in state.get("gates", {}).items()
            ]
            lines += [f"### {name}", "",
                      f"Validation verdict **{state.get('verdict', 'INCONCLUSIVE')}**.",
                      f"{state['reason']}." if state.get("reason") else
                      "Paired daily equity is compared with the VMM rules approximation.", ""]
            if interval and len(interval) == 2:
                lines += [
                    f"The {bootstrap.get('replications', 0):,}-replicate paired bootstrap used "
                    f"{bootstrap.get('block_sessions', '—')} trading sessions per block. Its 95% range for "
                    f"annualized relative return was {percent(interval[0])} to {percent(interval[1])}. "
                    f"The multiple-finalist-adjusted lower bound was "
                    f"{percent(bootstrap.get('relative_annualized_bonferroni_lower'))}.", "",
                ]
            if gates:
                lines += report_table(("Gate", "Verdict"), gates) + [""]
            stress_rows = []
            for scenario, assessments in item["stress"].items():
                candidate = assessments.get(name)
                reference = assessments.get(item["reference"])
                if candidate and reference:
                    stress_rows.append((
                        scenario.replace("_", " "), money(candidate["ending_cad"]),
                        money(reference["ending_cad"]),
                        money(candidate["ending_cad"] - reference["ending_cad"], signed=True),
                        percent(candidate.get("max_drawdown")),
                    ))
            if stress_rows:
                lines += report_table(("Sensitivity", "Candidate end", "VMM end", "Net excess", "Candidate drawdown"),
                                      stress_rows) + [""]
        lines += [
            "The VMM result uses a rules approximation. The chronological final window has prior research "
            "exposure. Production equivalence and performance on fresh future observations remain inconclusive.", "",
        ]
    lines += ["[Strategy matrix](STRATEGY_MATRIX.md) · [Data audit](DATA_AUDIT.md) · "
              "[Failed experiments](FAILED_EXPERIMENTS.md) · [Money table](MONEY_TABLE.md)"]
    return lines


def stage_cell(stats):
    if not stats:
        return "—"
    return f"{money(stats.get('ending_cad'))} / {percent(stats.get('max_drawdown'))}"


def screen_status(name, item):
    if name in item["controls"]:
        return "Control"
    if name in item["validation"]:
        return item["validation"][name].get("verdict", "INCONCLUSIVE")
    if name.startswith(("RANDOM_", "G12_")) or name == "VMM_ARCHIVED_GRAHAM_RULES":
        return "Comparison only"
    train = item["train"].get(name)
    check = item["check"].get(name)
    if not train or not check:
        return "Replay unresolved"
    if any(m.get("closed_trades", 0) < 10 for m in (train, check)):
        return "Fewer than 10 closed trades"
    if any(m.get("net_profit_cad", 0) <= 0 for m in (train, check)):
        return "Nonpositive standalone profit"
    ref = item["reference"]
    if (train["ending_cad"] <= item["train"][ref]["ending_cad"]
            or check["ending_cad"] <= item["check"][ref]["ending_cad"]):
        return "Trailed VMM in an earlier window"
    if name in item["matrix"].get("frozen_finalists", []):
        return "Final replay unresolved"
    return "Outside frozen shortlist"


def strategy_matrix(summaries):
    lines = ["# Strategy matrix", "",
             "Each cell shows ending CAD balance and maximum drawdown. Earlier replays started from "
             "fresh cash. Final comparisons used the frozen candidates and the controls shown below.", ""]
    for market, item in summaries.items():
        lines += [f"## {MARKETS[market]}", ""]
        names = set(final_names(item))
        for stage in PHASES:
            names.update(item[stage])
            names.update(item["errors"].get(stage, {}))
        rows = [(
            name, stage_cell(item["train"].get(name)), stage_cell(item["check"].get(name)),
            stage_cell(item["final"].get(name)), screen_status(name, item),
        ) for name in sorted(names)]
        lines += report_table(("Rule", "Training balance / DD", "Validation balance / DD",
                               "Final balance / DD", "Screening status"), rows) + [""]
        if item["unsupported"]:
            lines += report_table(("Rule", "Unsupported requirement"), sorted(item["unsupported"].items())) + [""]
    return lines


def data_audit(summaries):
    lines = ["# Private data and execution audit", "",
             "The audited inputs come from the local market archive. Prepared panels and licensed "
             "source derivatives are local research records.", ""]
    for market, item in summaries.items():
        details = item["input_audit"]
        date_range = details.get("range", [])
        lines += [f"## {MARKETS[market]}", ""]
        if len(date_range) == 2:
            lines += [f"The prepared market calendar spans {date_range[0]} through {date_range[1]}, "
                      f"with {details.get('sessions', 0):,} sessions.", ""]
        lines += report_table(("Audit measurement", "Count or value"), (
            (label.replace("_", " "), f"{value:,}" if isinstance(value, int) else value)
            for label, value in sorted(details.get("audit", {}).items())
        )) + [""]
        if details.get("private_panel_sha256"):
            lines += [f"Prepared panel SHA-256 `{details['private_panel_sha256']}`.", ""]
        lines += ["### Reference scope", ""]
        lines += [f"- {item_line}" for item_line in item.get("scope_of_reference", [])] + [""]
        rows = []
        for name in final_names(item):
            tested = item["final"].get(name)
            if not tested:
                continue
            rows.append((title_for(name, item), tested.get("unresolved_event_count", "—"),
                         "Yes" if tested.get("has_corporate_receivables_at_end") else "No",
                         money(tested.get("fee_cad")), money(tested.get("slippage_cad")),
                         money(tested.get("fx_cost_cad"))))
        lines += report_table(("Rule", "Unresolved events", "Unpaid receivables", "Fees", "Slippage", "FX cost"),
                              rows) + [""]
    lines += [
        "Promotion requires dated payout evidence and fresh data. Vendor filing dates are usable as "
        "availability proxies after stated safeguards. Snapshot statements may contain later revisions. "
        "ETF orders and corporate actions follow the explicit execution rules in the run protocol.", "",
    ]
    return lines


def error_class(body):
    tail = str(body).strip().splitlines()
    if not tail:
        return "Missing traceback"
    prefix = tail[-1].split(":", 1)[0].strip()
    return prefix if prefix and len(prefix) < 72 and " " not in prefix else "See private checkpoint"


def failed_experiments(summaries):
    lines = ["# Failed and inconclusive experiments", "",
             "Execution errors identify attempts that did not produce valid account results. Historical "
             "gate failures identify completed replays that did not support promotion.", ""]
    for market, item in summaries.items():
        lines += [f"## {MARKETS[market]}", ""]
        result = []
        for phase, errors in item["errors"].items():
            if phase == "stress":
                for scenario, failure in errors.items():
                    result.extend((scenario.replace("_", " "), name, error_class(body))
                                  for name, body in sorted(failure.items()))
            else:
                result.extend((phase, name, error_class(body)) for name, body in sorted(errors.items()))
        if result:
            lines += report_table(("Window", "Rule", "Execution error class"), result) + [""]
        else:
            lines += ["No execution errors were recorded for the completed runs.", ""]
        gates = []
        for name, validation in sorted(item["validation"].items()):
            if validation.get("verdict") == "PASS":
                continue
            reasons = [
                k.replace("_", " ") + " " + v
                for k, v in validation.get("gates", {}).items() if v != "PASS"
            ]
            gates.append((name, validation.get("verdict", "INCONCLUSIVE"),
                          ", ".join(reasons) or validation.get("reason", "See validation record")))
        if gates:
            lines += report_table(("Rule", "Verdict", "Open or failed gates"), gates) + [""]
        earlier = sorted(set(item["train"]) | set(item["check"]))
        counts = {}
        for name in earlier:
            state = screen_status(name, item)
            if name in final_names(item) or state == "Comparison only":
                continue
            counts[state] = counts.get(state, 0) + 1
        if counts:
            lines += report_table(("Earlier screening outcome", "Strategies"), sorted(counts.items())) + [""]
        if item["unsupported"]:
            lines += report_table(("Rule", "Missing input"), sorted(item["unsupported"].items())) + [""]
    return lines


def write_reports(root, out, markets):
    summaries = load_markets(root, markets)
    issuer = issuer_comparison(root, summaries)
    out.mkdir(parents=True, exist_ok=True)
    documents = (
        final_report(summaries, markets, issuer),
        strategy_matrix(summaries),
        data_audit(summaries),
        failed_experiments(summaries),
        ["# Final window money table", "", *money_lines(summaries, issuer), ""],
    )
    for filename, lines in zip(REPORTS, documents, strict=True):
        destination = out / filename
        temporary = destination.with_suffix(".tmp")
        body = "\n".join(lines).rstrip() + "\n"
        temporary.write_text(body, encoding="utf-8")
        temporary.replace(destination)
    return "\n".join(money_lines(summaries, issuer))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", required=True, type=Path,
                     help="Private results folder with CA and US SUMMARY.json files")
    cli.add_argument("--output", type=Path, help="Private output folder, defaults to the input folder")
    cli.add_argument("--market", action="append", choices=tuple(MARKETS),
                     help="Include a market. Defaults to all completed market summaries.")
    args = cli.parse_args()
    print(write_reports(args.input, args.output or args.input, args.market or tuple(MARKETS)))


if __name__ == "__main__":
    main()
