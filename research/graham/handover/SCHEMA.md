# Data schema

All tables are Parquet (zstd). `sym` = EODHD ticker with exchange suffix (`.TO` TSX, `.V` TSXV, `.US`).

## licensed/raw/{MKT}/ (fresh full download by the handover job)
| File | Columns |
|---|---|
| ohlcv_raw_{MKT} | sym, date, open, high, low, close (as traded, NOT split-adjusted by EODHD), adjusted_close (split- and dividend-adjusted), volume |
| splits_{MKT} | sym, date, split ("new/old") |
| dividends_{MKT} | sym, date (ex-date), declarationDate, recordDate, paymentDate, period, value (adjusted), unadjustedValue, currency (stored as text) |
| fundamentals_long_{MKT} | sym, statement (Balance_Sheet/Income_Statement/Cash_Flow), freq (yearly/quarterly), period (fiscal period end), filing_date (EODHD, may be missing), currency, field (EODHD field name), value (text, as delivered) |
| fundamentals_raw_json_{MKT}.zip | one complete EODHD fundamentals JSON per symbol |
| company_metadata_{MKT} | sym + every field of EODHD `General` (Name, Exchange, Sector, Industry, ISIN, IPODate, DelistedDate if any, ...), as text |
| symbols_{EX}_{active,delisted} | every field of EODHD exchange-symbol-list (Code, Name, Country, Exchange, Currency, Type, Isin) |
| universe_used_in_backtests_{MKT} | code, name, exch, cur, delisted (bool): the exact list the backtests used. US is a fixed-seed 3,000 sample (seed 20261216) |
| download_status_{MKT} | per symbol: HTTP status and row counts |

## licensed/as_used_by_backtests/ (byte-identical to the backtests' inputs)
| File | Columns |
|---|---|
| prices_{MKT} | date, open, close, adjusted_close, volume, sym (no high/low) |
| fund_{MKT} | sym, freq (y/q), period, filing_date, cur + 14 balance-sheet, 9 income and 5 cash-flow fields (see `fetch.py` BS/IS/CF lists), numbers as float |
| divs_{MKT} | sym, date, value (unadjusted) |
| meta_{MKT} | sym, sector, industry |
| universe_{MKT} | as above |
| bench_* | EODHD eod rows for XIU.TO, XBB.TO, XSB.TO, XIC.TO, VEQT.TO, SPY.US, AGG.US, IEF.US |

## licensed/cleaned/{MKT}/ (output of current `panel.py`, includes look-ahead issue A4)
Wide tables (index = date, columns = sym, float32): `close_wide` (raw close), `adj_wide` (adjusted close),
`adj_open_wide` (open × adjusted/close), `dvol20_wide` (20-day median close×volume). Cells removed by
cleaning are NaN. `fundamentals_pit_annual` = annual rows with `avail` (date the row becomes usable) and
derived fields (eps, eps3, ncav, nca, cr, ltd, tang, fcf, pos5, pos10, ...). `clean_audit` = spike-day count
and the list of symbols cut.

## public/results/
| File | Content |
|---|---|
| summary_{MKT}.json | per strategy: metrics (backtest.metrics), train/validation/test splits, bootstrap p vs VMM, deflated Sharpe probability, share of random controls beaten, ×VMM profit, event study, PBO, fresh 2019+ test runs |
| summary_CA_PRECLEAN_bad_ticks.json, preclean/ | first Canada run, invalid because of bad ticks (C1). Kept for comparison |
| partial_{MKT}.json, rets_{MKT}.parquet | checkpoint: metrics and DAILY returns per strategy |
| equity_{MKT}_{strategy}.csv.gz | WEEKLY: date, equity, invested, contributed |
| trades_{MKT}_{strategy}.csv.gz | sym, entry, exit, ret (net of fees), pnl, why (rule/delisted/end), days |
| entitlement.json, data_fetch_summary.json, clean_audit_*.json, failures_*.json, last_run.log | logs |
