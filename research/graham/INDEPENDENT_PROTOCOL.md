# Independent Graham and VMM audit

The Canadian comparison starts with C$5,000 and uses the frozen TFSA signal-rule
approximation in independent_vmm.py. The United States check uses a labeled
SPY analog and a deterministic sample of up to 3,000 native-USD common stocks
from the archived catalog. It reports in CAD using the last completed USDCAD
close, a spot exchange proxy. Market results are evaluated independently.
The archive cutoff is 2026-11-30. EODHD market data is read from the local vault.
Historical allocation controls use XIU/XBB or SPY/IEF as available.

## Chronological procedure

- Training starts 2001-01-01 and ends 2012-12-31. Validation starts 2013-01-01
  and ends 2018-12-31. Both run the full frozen matrix with fresh cash.
- Freeze at most five challengers per market before final-period replay.
  Eligibility requires at least 10 completed trades, positive net excess over
  VMM in both earlier windows and a positive standalone profit in both.
  Sort by validation profit with drawdown at or below 20% preferred. Sort
  remaining ties by lower drawdown and then name. Baselines replay regardless.
- Replay the frozen list and VMM, market buy-and-hold and cash from 2019-01-01.
  Use a fresh account. Priors can warm up features. Legacy studies have seen
  the broad period. This is chronological evidence from the frozen audit
  protocol, and an independent future sample is required for promotion.
- Compare daily equity, annualized growth, peak-to-trough drawdown, turnover,
  whole-share positions, weekly P&L and the frequency of at least C$150 in a
  week. Include the initial C$5,000 in the drawdown and return calculations.
- Use 2,000 paired circular moving-block bootstrap replicates of daily log
  returns, 21 sessions per block and seed 20261217. Report the 95% interval
  and a Bonferroni lower bound across the actual frozen finalist count.
- Retest finalists at 1%/side, one additional session of execution delay,
  one-session sale settlement and a 50% recovery scenario when a position's
  terminal value is unresolved. Subtract the five percent largest profitable
  closed trades from both outcomes as an attribution stress, without claiming
  the resulting amount is a tradable replay.
- A candidate must earn positive net excess in the final window, survive all
  stresses and clear the adjusted bootstrap lower bound. Missing material
  terminal proceeds, current-vintage filings and the TFSA reproduction gap
  must be resolved before claiming robust outperformance of production VMM.

## Shared execution and disclosure

Use next eligible open, whole as-traded shares, long-only cash funding,
0.5% transaction cost per side and the archived liquidity slippage schedule.
The base assumes same-session sale cash can fund buys. Include a delay
sensitivity. Pay dividends on documented dates and keep unknown payment
dates out of spendable cash. Use explicit share splits and date-qualified
payout evidence. End-of-window liquidation orders are scheduled for the final
open. Resolve missing opens and terminal events as disclosed scenarios only.
Do not infer cash recovery from the delisted catalog or fill at a closing price.

The model omits tax, live brokerage state, discretionary and AI sell decisions,
and broker order constraints. Graham G09 special situations need a dated
event-deal universe and terms and receive an unsupported verdict. Direct
book quotations need a verified edition and page citations. Legacy data and
results remain immutable. Recorded decisions, equity, trades and source
materials remain local when they carry licensed data or licensed derivatives.
The review branch records runnable source, synthetic tests and checksummed
execution evidence. Follow the data owner's publication rights for any
further release.
