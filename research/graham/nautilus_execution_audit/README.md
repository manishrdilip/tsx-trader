# NautilusTrader execution cross-check

NautilusTrader 1.231.0 ran offline on Windows against the lab's `quote_sized_execution.py` function. Five paired immediate-or-cancel buy orders used the same visible book, order limit, and requested quantity. Both engines agreed on shares and gross value in every case. The fixed one-unit commission was applied externally per order with any fill, so this comparison does not assess a venue fee model.

| Scenario | Requested | Filled by each |
|---|---:|---:|
| Enough size at one price | 20 | 20 |
| Sweep three eligible prices | 24 | 24 |
| Only five shares displayed | 20 | 5 |
| Only three shares inside the limit | 20 | 3 |
| Entire ask outside the limit | 20 | 0 |

Two stop-market checks used NautilusTrader and an independently specified first-available-bid expectation. In the synthetic example, the stop was 97, but the next bid and simulated fill were 94. The second test used the shape of an archived Royal Bank opening gap, with prices rebased to 100 and a synthetic one-cent spread. The simulated fill was about 8.5 normalized points below its illustrative stop. The lab's independent daily engine does not model resting exchange stop orders. The archived gap is evidence of a daily price move; the quote and fill are simulation inputs and outputs.

No portfolio returns follow from these seven tests. To reconcile actual Canadian orders, the missing inputs are timestamped bid/ask sizes and venue or route evidence at the decision and fill times, plus the original order schedule. A daily bar cannot establish whether the requested shares could trade at the reported opening price. Queue order, latency, partial exit fills, and halt recovery remain untested in this pass.

## Reproduce

Run in an isolated Python 3.12 environment with `nautilus_trader==1.231.0`. The Royal Bank case uses the existing private warehouse and verifies the archived object's checksum before reading.

```powershell
$lab = 'D:\UniversalQuantLab'
$python = "$lab\venv-nautilus-audit\Scripts\python.exe"
$runner = "$lab\graham-independent-audit\research\graham\nautilus_execution_audit\replay.py"
& $python $runner --lab $lab --out "$lab\results\nautilus-execution-audit-v1"
```
