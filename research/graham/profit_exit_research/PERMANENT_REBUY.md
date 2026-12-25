# TFSA +25% full exit with permanent re-entry ban

**Decision: drop F from the current TFSA proposal.** The permanent ban did not rescue it in the January 2018 comparison. F passed in only one monthly start under all four fee/fill profiles. At the 0.50% headline cost, an opening-limit replay cut maximum drawdown from 43.02% to 40.22% for the January 2018 start, but C$5,000 finished at C$7,773 under F versus C$11,017 under A.

| Fill model | Fee per side | Jan. 2018 A CAGR / drawdown | Jan. 2018 F CAGR / drawdown | F passed |
|---|---:|---:|---:|---:|
| Next valid open | 0.30% | 11.64% / 43.28% | 3.31% / 54.46% | 7 of 72 |
| Next valid open | 0.50% | 11.20% / 43.84% | 2.47% / 55.54% | 6 of 72 |
| Opening limit | 0.30% | 9.71% / 42.87% | 5.67% / 39.26% | 16 of 72 |
| Opening limit | 0.50% | 9.27% / 43.02% | 5.08% / 40.22% | 11 of 72 |

This follows the comparison requested after PRs #85 and #86. A uses the frozen PR #85 TFSA reference. F sells the whole position after a completed close reaches 25% above the split-adjusted execution entry price. The only change to the original F is the re-entry policy. A permanent ban starts after the replay ledger records an actual full profit exit. A missed limit order or an unrelated exit does not establish the ban. The existing weakness exits and their separate re-entry restrictions still apply.

Each month from January 2016 through December 2021 starts with C$5,000 and no positions. Test runs end November 30, 2026. The first exchange session of the month is used when the first calendar day is closed. Both portfolios use the original audited Canadian panel, the TFSA quarterly review and 182-day hold for ordinary weakness exits, whole shares, one-session settlement and causal slippage. Fees are 0.30% and 0.50% per side. The opening-limit case uses 101% of the prior close for buys and 97% for sells, without crediting an intraday fill after a missed opening limit.

The main gate is F having a strictly higher annual return divided by maximum drawdown, with maximum drawdown no worse than A. The monthly starts overlap. Counting how often the gate passes measures start-date sensitivity and cannot establish independent statistical replicates. This remains a stock-sleeve research replay, with ETF parking and intraday guards omitted, and unresolved corporate-action counts retained.

The CSV publishes all 288 comparisons and 576 aggregate portfolio outcomes. The JSON publishes the four grouped results and the January 2018 comparison. Equity and closed trade rows from cached and uncached calculations matched exactly in 12 cases. Four additional comparisons verified the read-only worker arrays. The original PRs and live bot remain unchanged.

## Reproduce

In the research checkout, run both shards of the standard replay. It uses the existing local audit panel and can resume from the individual monthly checkpoints.

    $lab = 'D:/UniversalQuantLab'
    $base = "$lab/results/graham-independent-audit-v3"
    $out = "$lab/results/profit-exit-review-v1/monthly-permanent"
    $python = "$lab/venv-graham-audit/Scripts/python.exe"
    & $python research/graham/profit_exit_research/monthly_permanent.py --archive $base --out $out --shard 0
    & $python research/graham/profit_exit_research/monthly_permanent.py --archive $base --out $out --shard 1
    & $python research/graham/profit_exit_research/summarize_permanent.py $out "$lab/results/profit-exit-review-v1"
