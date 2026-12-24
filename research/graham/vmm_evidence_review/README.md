# Evidence of improvement over the frozen VMM reference

No candidate earned promotion. This audit made 48 paired comparisons against the same frozen VMM research reference within each period and cost. It used 64 saved simulated ledgers, each starting at C$5,000, and independently checked daily accounting and calendar alignment. The original trade rules and parameters were frozen. No strategy was reoptimized.

| Gate | Result |
|---|---:|
| Higher ending capital than the matched reference | 18 of 48 |
| Lower max drawdown than the matched reference | 48 of 48 |
| Both more ending capital and lower drawdown | 18 of 48 |
| Positive lower confidence bound after adjustment for 48 comparisons | 0 of 48 |
| Positive relative return after removing the five most favorable relative sessions | 3 of 48 |
| At least 0.10% geometric net per session and drawdown at most 20% | 0 of 48 |
| Comparison with unresolved accounting in at least one arm | 36 of 48 |

In the most recent window at 0.30% cost per side, volatility sizing ended at C$12,875.61 versus C$12,524.93 for the reference, with 29.63% versus 48.58% drawdown. At 0.50%, that same configuration finished C$4,807.72 behind the matched reference. Those results reflect simulated whole-share execution and portfolio paths. They do not establish that higher fees improved the reference. The faster-growing path did not show consistent incremental profit after costs.

The paired bootstrap used 16,000 replicates, circular 21-session blocks, and a Bonferroni-adjusted one-sided lower bound. The 63-session sensitivity also produced zero positive lower bounds. The five-day deletion test measures reliance on the most favorable relative sessions and keeps the same denominator. The historical periods were already inspected, and the frozen reference approximates VMM. These are development results, with no claim about an untouched holdout or live fills. [Frozen VMM reference scope](../independent_vmm.py)

Kronos is collecting fresh comparisons with momentum-only as its control. Its result can establish incremental forecast value for that strategy setup. A future VMM superiority claim requires a separate frozen VMM reference operating over the same forward dates with matched costs, funding, and evidence of execution. The Canadian and US earnings studies likewise need comparable pre-release evidence before providing a strategy result.

The local command below recreates the audit from private ledgers. The published evidence contains aggregate metrics and hashes only.

```powershell
$lab = 'D:/UniversalQuantLab'
& "$lab/venv-graham-audit/Scripts/python.exe" research/graham/vmm_evidence_review/audit.py --lab $lab --out "$lab/results/vmm-evidence-review-v1"
```
