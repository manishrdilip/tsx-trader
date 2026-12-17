# Independent research acceptance criteria

Owner revised target: any genuine, robust outperformance over VMM is sufficient; 3x is no longer mandatory. CAD 150/week from CAD 5000 remains a stretch diagnostic, not a selection requirement. No live trading.

## Preregistered comparisons
- Canada first; CAD 5000, 0.5% fee per side, whole as-traded shares, next valid open, no leverage, identical universe and data availability.
- Compare exact VMM rules (or label approximation), broad-market buy-and-hold and cash. Report net profit, CAGR, max drawdown, turnover, weekly P&L and paired block-bootstrap uncertainty. Do not compare different periods or optimize using final holdout.
- Candidate families: Graham Number quality filter, VMM with valuation rank as soft tie-breaker, quality/value/momentum rank, liquid momentum pullback, and risk-managed VMM. Freeze family parameters before validation. Use 20% drawdown as a research preference, not a guaranteed bound.
- Require positive net excess return on untouched chronological data, robustness to costs and removal of largest winning trades, and disclose uncertainty. If no robust winner, report none.

## Execution audit
Eight ledger regression cases passed on a locally reproduced copy of the source retrieved from the GitHub connector. Direct clone failed DNS in the execution sandbox; this is not a GitHub CI result. Integration, vendor as-traded price semantics, actual corporate-action records, filing vintages, and terminal outcomes remain unverified. No historical backtest was executed in this step.
