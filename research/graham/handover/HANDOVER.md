# Graham research — handover to independent auditor

Branch: `research/graham-value` in `manishrdilip/tsx-trader` (**public repo**). Research only: nothing here
touches the production bot, broker accounts or orders. Commit of this package: see `COMMIT.json`.

## Where everything is
| What | Location |
|---|---|
| Source code | `research/graham/` (`eodhd.py`, `entitlement.py`, `fetch.py`, `panel.py`, `backtest.py`, `benchmark.py`, `strategies/`, `allocation.py`, `validation.py`, `run_all.py`, `make_report.py`, `tests/`) and `.github/workflows/graham_research.yml` |
| Strategy configurations | in code: `strategies/graham.py::all_originals`, `run_all.py::main` (hybrids, stops, regime, 20 random controls), `backtest.Cfg` (capital 5,000; fee 0.5%/side; max 20 positions; min dollar volume 20k; max 5% of 20-day dollar volume; min price 0.20; delist haircut 30%) |
| API entitlement | `API_ENTITLEMENT.md`, `results/entitlement.json` (TSX + US prices/fundamentals/dividends/splits/delisted OK; NSE India not in plan; bulk fundamentals 403) |
| Results | `research/graham/results/` (schema in `SCHEMA.md`) |
| Licensed EODHD data | **not in git.** GitHub Actions cache (`graham-data-*`) and the encrypted artifact `graham-handover-licensed-ENCRYPTED` from workflow "Graham handover package" |
| Public package | artifact `graham-handover-public` (code, results, docs, manifests; no licensed data) |
| Known problems | `KNOWN_ISSUES.md` (8 auditor issues confirmed, 14 more found) |

## Licensing
EODHD data is licensed to the subscriber. Because the repo is public, raw and derived EODHD data is shipped
only as an AES-256 7z with encrypted file names. The password is the repo secret `HANDOVER_ZIP_PASSWORD`,
set by the owner. Whether giving the data to a third-party tool is allowed under the subscription is the
subscriber's call. Check EODHD's terms.

## Experiments actually executed
| Run | Commit | Outcome |
|---|---|---|
| Entitlement probe | 1e8a40a | done, 21 API calls |
| Data fetch (CA 5,149 incl. 2,778 delisted; US sample 3,000 incl. 2,237 delisted) | 380d45f | done, 24,866 calls |
| Canada run_all #1 | e6e5200 | finished, but results lost (push failed in a shallow checkout) |
| Canada run_all #2: 61 configs + 20 random controls + fresh 2019+ test runs | 42bd10a | done, but **invalid** (bad ticks, C1). Kept as `*_PRECLEAN_*` |
| Canada run_all #3 with spike cleaning | bf3a320 | in progress at handover. Its cleaning has the look-ahead flaw A4 |
| US run_all | — | **not run** |

What run #2 suggests (directional only; affected by C1 and A1–A8): net-net (G01) lost money at every
threshold. The Graham Number (G04) was the strongest Graham method. Graham filters added to VMM hurt it.
The strict defensive screen almost never qualified anything. No result is validated, and no "3× VMM"
claim is made.

## Outstanding work
1. Fix A1–A8 and C2/C3/C7/C9/C11/C12. Most important: execute on raw prices with split/dividend accounting
   (A1); clean spikes using only past data (A4); evidence-based delisting outcomes (A2); charge exit costs
   at the end (A7); treat missing debt as missing, not zero (A8).
2. Rerun Canada, then US. India needs another data source.
3. Read the actual book and verify `BOOK_ANALYSIS.md` / `FORMULAS.md` against page numbers.
4. G09 special situations remain untestable without deal data.
5. Final report: `make_report.py` builds tables from results. `FINAL_REPORT.md`, `STRATEGY_MATRIX.md`,
   `DATA_AUDIT.md` and `FAILED_EXPERIMENTS.md` were **not written**, because no valid results exist yet.
