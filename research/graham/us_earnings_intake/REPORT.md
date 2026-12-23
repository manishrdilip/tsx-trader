# Canadian corporate actions and US earnings data admission

Audit date December 23, 2026. The US data intake is active. The earnings strategy comparison is **INCONCLUSIVE** and the study is **NOT ADMITTED**. Zero events met the full evidence standard, zero predictions or paper orders were generated, and the 0.10% net geometric daily objective remains unverified.

## Canadian accounting

The prior vault audit found daily-price objects for 2,929 of 2,969 delisted common names on its catalog. This pass reconciled the entire archived exposure list of 422 exception records, representing 66 symbols and 71 symbol/reason/date combinations. These counts include repeated exposures across historical replays. The audit does not establish complete legal-action coverage for the entire Canadian catalog.

| Archive exception | State | Records |
|---|---|---:|
| No final executable open | Confirmed unsettled entitlement | 180 |
| No final executable open | Confirmed successor continuity | 9 |
| No final executable open | Public terms known, archive lot unconfirmed | 29 |
| No final executable open | Public terms known, election and proration unconfirmed | 9 |
| No final executable open | Terms unresolved | 54 |
| Fractional position | Split verified, fractional treatment pending | 19 |
| Fractional position | Terms unresolved | 122 |

An entitlement is an amount or security due under documented terms. It stays outside available cash until a dated receipt can be evidenced. A successor security remains a position until a verified executable liquidation. This audit found zero evidenced cash receipts and zero verified successor sales in the archived exception records. Unknown bankruptcy recoveries, contingent payments, fractional cash and terminal sale proceeds remain open. No archived returns were recalculated. For example, the Valener settlement called for C$26 per common share with its next common dividend payable to the acquirer, while Tembec required an election and possible proration. [Valener closing release](https://www.globenewswire.com/news-release/2019/09/27/1921862/0/en/Valener-Announces-Closing-of-Arrangement.html), [Tembec election terms](https://www.sec.gov/Archives/edgar/data/1597672/000089882217000154/pressrelease.htm)

## Subscription and execution

| Measured coverage | US | TSX | TSXV |
|---|---:|---:|---:|
| Upcoming calendar rows with an EPS estimate, 45-day window | 1,086 / 1,292 | 42 / 52 | 14 / 231 |
| Historical calendar rows with actual EPS, recent 45-day window | 2,144 / 2,263 | 294 / 308 | 77 / 1,043 |
| Median daily CAD turnover across fixed sample names, 20-session lookback | C$17.171B (8) | C$547.73M (5) | C$216,362 (3) |

The EODHD US quote socket produced 2,204 timestamped two-sided messages with sizes in a 24-second regular-session sample, of which 2,203 met the five-second freshness test. The eight Canadian controls produced zero messages on that US socket. A separate Canadian REST audit had observed 17–18 minute quote delays. Two sampled US stocks returned minute bars, while the two sampled Canadian stocks returned no minute bars and did return 5-minute and hourly bars. These are control samples, not exchange-wide estimates. Daily turnover does not establish order-book depth and calendar rows do not establish executable frequency. Quote venue coverage, routability and book data at the study's actual fill times remain unverified. [EODHD streaming coverage](https://eodhd.com/financial-apis/new-real-time-data-api-websockets)

US symbol catalogs, symbol changes, sampled delisted daily bars, splits and dividends were accessible. None of those probes establishes point-in-time membership or validates all delistings, spinoffs and other corporate-action settlements. The calendar supplied no explicit estimate basis or exact publication timestamp for any of the 1,292 upcoming US rows. Forecast snapshots are saved with their local UTC receipt time before the listed report date. A comparable pre-release vintage still requires independent release-time, fiscal-period, currency and EPS-basis confirmation. [EODHD earnings calendar fields](https://eodhd.com/financial-apis/calendar-upcoming-earnings-ipos-and-splits)

For a C$2,500 position within the C$5,000 account, a hypothetical US$100 stock permits 17 whole shares in the base example. The cost model includes the sampled 2.668 bp quoted spread, 15 bp additional slippage per side, US$1 commission per fill, a US$0.05 exit fee reserve, and constant CAD/USD before fee stress. Converting at 0.15% each way loses C$18.12 at a flat stock price and breaks even at a 0.76% gross stock rise. At 1.50% each way the figures become C$84.92 and 3.63%. A funded USD cash ledger needs about 0.45% gross per trade before initial and final conversion and currency movement. This is a sensitivity test, with a two-position whole-share budget and separate currency shocks, rather than an earnings return result. A matched Canadian spread estimate is unavailable. [Questrade currency conversion fee](https://forward.questrade.com/pricing/self-directed-commissions-plans-fees/transaction), [IBKR Canada currency commissions](https://www.interactivebrokers.ca/en/pricing/commissions-spot-currencies.php)

## Earnings release concordance and study readiness

The two desk checks, NVIDIA and Walmart, both matched adjusted issuer EPS. Each materially differed from its GAAP EPS at the displayed precision. NVIDIA also had a fiscal-date label difference and missing currency. Both issuer releases supplied revenue and guidance, but neither check produced a verified timestamped pre-release EPS or revenue consensus. For Walmart, SEC acceptance was 58m 52s after the issuer's scheduled time. EDGAR acceptance and the vendor's date-only filing field cannot establish the first tradable public release. These cases do not establish an earnings surprise or permit a return test. [NVIDIA release](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-third-quarter-fiscal-2027/), [Walmart SEC filing](https://www.sec.gov/Archives/edgar/data/104169/0000104169-26-000168-index.html), [Walmart release schedule](https://corporate.walmart.com/news/2026/11/Walmart-To-Host-Q3-Earnings-Call-Nov-19-2026)

The frozen protocol requires 20 independently verified release pairs across four sectors, fresh quote coverage at eligible windows and documented execution-route support. The proposed comparisons use identical inputs, abstentions and execution assumptions for deterministic rules, statistical models and frozen AI. Three incremental input sets (revenue, guidance and text) each receive a comparison against the EPS-only input. The paired planning calculation gives 961 observations per contrast, with Bonferroni adjustment for nine contrasts, an assumed 7% paired standard deviation, 80% power and a 1.5 clustering inflation. Prospective inference must account for issuer and calendar-month clusters. Previously inspected data is development data. Incremental predictive value and 1/2/5/10/20-session returns remain unmeasured.

The Windows task `UniversalQuantLab-USEarningsIntake-v1` runs observation only under the signed-in Windows user. It checks every ten minutes and stores at most one successful calendar pull per half-hour and one trends pull per UTC day. The task returned exit code 0 at 10:58 ET. A repeated collector invocation reused the same successful snapshot, its stored SHA-256 hash matched, and the database rejected an update to the append-only records. Four Canadian entitlement regression tests passed and the original Canada study seal verified. No VMM parameters, Canadian study rules or production components were edited.

## Reproduce

Use the existing lab Python environments. Run the quote audit during the US regular session. The private vault, audited replay archives and local EODHD configuration are needed for a full replay. Live API outcomes change by date and time. The JSON files in `evidence` contain fixed sanitized results.

```powershell
$lab = 'D:\UniversalQuantLab'
$out = Join-Path $lab 'results\canada-us-admission-v1'
$code = Join-Path $lab 'graham-independent-audit\research\graham\us_earnings_intake'
& "$lab\venv\Scripts\python.exe" "$code\audit.py" --lab $lab --out $out
& "$lab\venv\Scripts\python.exe" "$code\collector.py" --lab $lab --out $out
& "$lab\venv\Scripts\python.exe" "$code\releases.py" --lab $lab --out $out
& "$lab\venv\Scripts\python.exe" "$code\cost.py" "$out\US_CA_API_AUDIT.json" "$out\US_COST_MATRIX.json"
& "$lab\venv-graham-audit\Scripts\python.exe" "$code\claims.py" --lab $lab --out $out
```
