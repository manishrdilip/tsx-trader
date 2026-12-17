"""Build FINAL_REPORT.md, STRATEGY_MATRIX.md, DATA_AUDIT.md and charts from results/*.json (actual runs only)."""
import glob, json, os, subprocess
import numpy as np, pandas as pd
import matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.abspath(__file__)); RES = f"{HERE}/results"
S = {}
for f in sorted(glob.glob(f"{RES}/summary_*.json")):
    S.update(json.load(open(f)))
fetch = json.load(open(f"{RES}/data_fetch_summary.json")) if os.path.exists(f"{RES}/data_fetch_summary.json") else {}
sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=HERE).stdout.strip()


def origin(k):
    if k.startswith("VMM"): return "benchmark"
    if k.startswith("H") or "+" in k: return "modern hybrid (NEW/AD)"
    if k.startswith(("G06", "G08", "G13", "G15", "G10", "G01b")) or "relaxed" in k: return "Graham-inspired adaptation (AD)"
    if k.startswith("RANDOM"): return "random control"
    if k.startswith(("G12", "INDEX")): return "allocation reference"
    return "Graham original (BG)"


def fmt(v, p=False):
    if v is None or (isinstance(v, float) and not np.isfinite(v)): return "—"
    return f"{v*100:.1f}%" if p else (f"{v:,.0f}" if abs(v) >= 100 else f"{v:.2f}")


md = ["# Graham research — FINAL REPORT", "", f"Generated from actual GitHub Actions runs. Code revision `{sha[:10]}`.", "",
      "All numbers below come from `results/summary_*.json` written by `run_all.py`. Nothing is hand-entered.", ""]
charts = []
verdict_lines = []
for mkt, s in S.items():
    R = s["results"]
    vm = R["VMM_benchmark"]
    md += [f"## {mkt}: full period ({vm['years']} yrs from 2001), $5,000, 0.5%/side + slippage, next-open, whole shares", "",
           f"VMM benchmark: final ${fmt(vm['final_capital'])}, net profit ${fmt(vm['net_profit'])}, CAGR {fmt(vm['cagr'],1)}, max DD {fmt(vm['max_drawdown'],1)}, Sharpe {fmt(vm['sharpe'])}, trades {vm.get('trades')}.", "",
           "| Rank | Strategy | Origin | Final $ | Net profit $ | ×VMM profit | CAGR | Max DD | Sharpe | Trades | Win % | Test-period CAGR (2019+) | Beats random % | p(not > VMM) | DSR prob |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    rows = sorted([k for k in R if not k.startswith("RANDOM_")], key=lambda k: R[k]["net_profit"], reverse=True)
    for i, k in enumerate(rows, 1):
        m = R[k]; t = (m.get("splits") or {}).get("test", {})
        md.append(f"| {i} | {k} | {origin(k)} | {fmt(m['final_capital'])} | {fmt(m['net_profit'])} | {fmt(m.get('x_vmm_net_profit'))} | {fmt(m['cagr'],1)} | {fmt(m['max_drawdown'],1)} | {fmt(m.get('sharpe'))} | {m.get('trades','—')} | {fmt(m.get('win_rate'),1) if m.get('win_rate') is not None else '—'} | {fmt(t.get('cagr'),1)} | {fmt(m.get('pct_of_random_controls_beaten'),1) if m.get('pct_of_random_controls_beaten') is not None else '—'} | {fmt(m.get('p_not_beating_vmm_bootstrap'))} | {fmt(m.get('deflated_sharpe_prob'))} |")
    rc = [R[k]["cagr"] for k in R if k.startswith("RANDOM_")]
    md += ["", f"Random-entry controls (20, same engine & liquidity filter): CAGR range {fmt(min(rc),1)} … {fmt(max(rc),1)}, median {fmt(float(np.median(rc)),1)}." if rc else "",
           f"Probability of backtest overfitting (CSCV, {s['n_configs']} configs): **{fmt(s['pbo_all_configs'])}**.", ""]
    T = s["test_period_fresh_runs"]
    md += [f"### {mkt}: untouched test period, fresh $5,000 on 2019-01-02", f"Candidates chosen ONLY by validation-period (2013–2018) Sharpe: {', '.join(T['selected_on_validation_sharpe'])}.", "",
           "| Strategy | Final $ | Net profit $ | ×VMM | CAGR | Max DD | Sharpe | Trades | $/trading day |", "|---|---|---|---|---|---|---|---|---|"]
    for k, m in T["runs"].items():
        md.append(f"| {k} | {fmt(m['final_capital'])} | {fmt(m['net_profit'])} | {fmt(m.get('x_vmm_net_profit'))} | {fmt(m['cagr'],1)} | {fmt(m['max_drawdown'],1)} | {fmt(m.get('sharpe'))} | {m.get('trades')} | {fmt(m['profit_per_trading_day'])} |")
    winners = [k for k, m in T["runs"].items() if k != "VMM_benchmark" and (m.get("x_vmm_net_profit") or 0) >= 3 and m["max_drawdown"] > -0.5]
    full3 = [k for k in rows if (R[k].get("x_vmm_net_profit") or 0) >= 3 and not k.startswith(("G12", "INDEX"))]
    verdict_lines.append(f"* **{mkt}**: full-period ≥3× VMM profit: {', '.join(full3) or 'none'}; untouched test-period ≥3× with DD > −50%: {', '.join(winners) or 'none'}.")
    best_day = max(R[k]["profit_per_trading_day"] for k in rows)
    md += ["", f"Best average profit per trading day over full period ({mkt}): ${best_day:.2f} (target $100 ⇒ ~504%/yr on $5,000).", ""]
    es = s.get("event_study", {})
    if es:
        hs = ["1", "3", "5", "10", "20", "30", "60", "90", "180", "252", "504"]
        md += [f"### {mkt}: holding-period study — avg excess return of picks vs liquid universe", "", "| Screen | " + " | ".join(hs) + " |", "|---|" + "---|" * len(hs)]
        for k, v in es.items():
            if isinstance(v, dict):
                md.append(f"| {k} | " + " | ".join(fmt((v.get(h) or [None])[0], True) for h in hs) + " |")
        md.append("")
    # charts
    fig, ax = plt.subplots(2, 1, figsize=(11, 8), sharex=True)
    show = ["VMM_benchmark"] + [k for k in rows if k != "VMM_benchmark"][:5]
    for k in show:
        fp = f"{RES}/equity_{mkt}_{k}.csv.gz"
        if not os.path.exists(fp): continue
        e = pd.read_csv(fp, index_col=0, parse_dates=True).equity
        ax[0].plot(e.index, e, label=k, lw=2.2 if k == "VMM_benchmark" else 1.1)
        ax[1].plot(e.index, e / e.cummax() - 1, lw=1)
    ax[0].set_yscale("log"); ax[0].legend(fontsize=7); ax[0].set_title(f"{mkt}: equity (log) — top 5 by net profit vs VMM")
    ax[1].set_title("drawdown"); fig.tight_layout(); fn = f"chart_{mkt}.png"; fig.savefig(f"{RES}/{fn}", dpi=90); plt.close(fig)
    md += [f"![{mkt}](results/{fn})", ""]

md.insert(6, "## Verdict on the 3× VMM target\n" + "\n".join(verdict_lines) + "\n")
open(f"{HERE}/FINAL_REPORT_TABLES.md", "w").write("\n".join(md) + "\n")
print("\n".join(verdict_lines))
