# Known issues in the Graham research code (as of handover)

Nothing below has been fixed. The original code and every result are kept unchanged for comparison.
"Status" says whether the issue was checked against the code.

## Raised by the independent auditor (ChatGPT): each one checked against the code

| # | Issue | Where | Status | Effect on results |
|---|---|---|---|---|
| A1 | Whole-share sizing uses **adjusted** prices. Share counts are in adjusted units, not shares you could actually have bought | `backtest.py` run(): `px = Ov[i,j]` from `panel.adj_open` | **Confirmed** | Early-period positions are sized at artificially low prices (e.g. RY adj 2.13 vs actual 26.25 in 1995). Rounding to whole shares is therefore wrong, and small accounts look able to buy more names than they could |
| A2 | Delisting exit assumes **70% recovery** (30% haircut) with no evidence of what actually happened | `Cfg.delist_haircut=0.30`, `run()` delisting block | **Confirmed** | Bankruptcies are under-penalised and cash takeovers over-penalised. No test was run with other haircut values |
| A3 | A missing open price is replaced by the close | `panel.py`: `p.open.where(p.open > 0, p.close)` | **Confirmed** | Some fills happen at a price that never traded at the open |
| A4 | Price-spike cleaning **looks ahead**: it uses the next 5 days to decide whether a jump was a spike | `panel.py` `_clean()`: `fwd_min`, `fwd_max` shift(-1) | **Confirmed** | The cleaned price series uses information from later dates. It can remove real crashes that later recovered, or keep bad ticks. It must be redone using only past data, or applied as a fixed data-vendor correction list |
| A5 | Dividend-yield field hard-coded to 0 | `panel.py` xs(): `x["div_ttm"] = 0.0` | **Confirmed (field unused)**. G13 ranks by `divpaid / mcap` from cash-flow statements instead | Placeholder only. Dividend-yield screens were never actually implemented from the dividend history |
| A6 | Restatement bias: EODHD statements are the latest restated values, only time-stamped by `filing_date` | `panel._fund()` | **Confirmed, disclosed** | Fundamentals are not truly point-in-time. Bias of unknown size |
| A7 | Liquidation costs left out of final equity: positions still open at the end are closed with zero fee and zero slippage, and final equity is marked before costs | `run()` end: `sell(s, last, ..., "end", 0.0)`, and `E` built before that | **Confirmed** | Final capital is overstated by about 0.5–1.1% of the invested value |
| A8 | Missing long-term debt treated as 0 | `panel._fund()`: `f["ltd"] = f.longTermDebt.fillna(0)` | **Confirmed** | Firms with missing debt data pass the debt tests (G02, G03, G15, H-pools) |

## Found by Claude (also unfixed)

| # | Issue | Status |
|---|---|---|
| C1 | **Bad price ticks in EODHD data** (e.g. RHC.V shows +167,900% in 3 days in March 2025). These inflated the first Canada results: VMM showed +$668,809. Those results are kept in `results/summary_CA_PRECLEAN_bad_ticks.json` and `results/preclean/` and **must not be used** | Confirmed |
| C2 | Weekly-resampled equity curves were saved (`equity_*.csv.gz`), not daily. Daily strategy returns exist only in `results/rets_*.parquet` for runs on or after 42bd10a | Confirmed |
| C3 | Only date, open, close, adjusted_close and volume were kept in the backtest panels. High and low were dropped, and splits were not saved separately. The handover job re-downloads the full OHLCV and the splits | Confirmed |
| C4 | The US universe is a fixed-seed random sample of 3,000 names. Only 1,809 have fundamentals, because EODHD lacks them for many delisted US firms. This is a survivorship bias in every US fundamental strategy | Confirmed |
| C5 | The VMM re-implementation leaves out the live bot's VEQT parking, VIX/XIU guard, loss-halt, the calm filter and the bot's own deposit/slot rules. It is a rules-level approximation of the bot | Confirmed |
| C6 | The minimum holding rule and the 10% rebuy rule are not modelled for VMM. The trailing stop is measured from the peak since entry | Confirmed |
| C7 | `mom12` and `sma200_ok` in `xs()` use adjusted closes, which A4's cleaning modifies, so A4 affects these too | Confirmed |
| C8 | G02's "20-year dividend" rule cannot be met before about 2010, because dividend data starts in 1990. The strict screen produced only 3 trades in Canada | Confirmed |
| C9 | G13 produced 0 trades in Canada. The screen is probably too strict, or there is a bug: `divpaid` comes from the `dividendsPaid` sign convention. Not investigated | Open |
| C10 | The book PDF was not read: the host was blocked here, and the file is an unofficial copy. `BOOK_ANALYSIS.md` is written from knowledge of the book, with no page numbers | Confirmed |
| C11 | The "test period" candidate selection uses validation Sharpe ratios computed from the full-period run, not from separate train-only runs | Confirmed |
| C12 | No CAD/USD conversion. US runs are in USD units with the same "5,000" starting amount | Confirmed |
| C13 | Cash earns 0%, and bond allocation uses XBB/IEF ETFs rather than a bond total-return index | Confirmed |
| C14 | The engine lets `dvol20` from day t−1 gate a buy on day t. That is fine, but positions are capped at 5% of median dollar volume with no partial fills | By design |
