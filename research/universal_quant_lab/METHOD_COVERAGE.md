# Research method coverage

The lab records coverage by method, settings, source data, timeframe, and validation stage. A completed development replay can reject a rule on its tested scope. Promotion requires the separate frozen validation sequence. Data availability and a successful download are tracked separately from completed replays.

| Family | Evidence or next test |
| --- | --- |
| Standard OHLC, close-only, multi-timeframe price action | Historical scan on available minute, hourly, daily, weekly, and monthly bars. Portfolio account replays cover selected scopes. |
| Trend, momentum, mean reversion, volatility, volume, price structure and candles | Daily parameter and combination worker running. See FORTY_CONDITION_GRID_PROGRESS.json and SEVEN_INDICATOR_GRID_PROGRESS.json. |
| Accumulationâ€“manipulationâ€“distribution, fair value gap, liquidity sweep, break of structure, order block | Intraday replay completed for the documented mechanical rules. Mixed settings with the other method families remain open. |
| Heikin-Ashi, Renko, Range, Kagi, Line Break, Point & Figure, regression channels | Chart-method development replay completed on the first panel. Close-based movement proxies use real market OHLC for fills. Expanded 1-minute and 5-minute replay now runs across the frozen 801-series acquisition scope. Wider settings, other timeframes and more matched baselines remain open. |
| Value, quality, profitability, growth, solvency and cash flow | First filed net-margin signal is in the dated-input run. Add original filings by accession, then build as-filed ratios, sector-relative rankings and portfolio tests. |
| Earnings and guidance | First historical EPS surprise replay is in the dated-input run. Verify contemporaneous consensus, actual guidance release times, revisions and event-window conventions. |
| News, sentiment and attention | First daily positive-polarity screen is in the dated-input run. Add volume, negative polarity, polarity changes, source and topic splits, duplicate clustering, and timestamp validation. |
| Macro, rates and regimes | First US release surprise screen is in the dated-input run. Add Canadian releases, vintage series, cross-market regimes, rate and sector sensitivity, and publication clocks. |
| Calendar and corporate events | Add seasonality, dividends, splits, buybacks, insider reports, index changes, listings, delistings and settlement outcomes with dated sources. Historical index membership is already used in the US rotation test. |
| Cross-sectional and portfolio methods | Momentum rotation and matched SPY tested. Queue relative value, factor and sector neutralization, breadth, market/sector relative strength, pair spreads, allocations, portfolio costs and matched VMM comparison. |
| Quantitative and machine-learning methods | Queue linear and nonlinear models, ensembles, clustering, regime inference and cross-validation with purging. Each model gets a deterministic baseline and an untouched evaluation period. |
| Options, short interest and positioning | Audit dated option chains, implied volatility, reported short interest, assignee and borrow evidence before testing strategies that depend on them. |
| Tick, range, volume, market profile and order flow | Bar-level price proxies can run now. Tick, quote, depth, aggressor and auction tests require matching timestamped history. Record each window and any gaps before scoring. |
| Combined technical, fundamental, macro and news methods | Run after per-source event timestamps, universe and revision checks pass. Preregister canonical combinations and report the exact count tested with multiple-testing correction. |
| Cross-market deployment tests | Audit Canada and US equities and ETFs separately, then other instruments by verified execution and historical coverage. Options, futures and other assets need their own settlement and execution rules. |

Use existing local data and subscriptions. Store provider responses under the local run directory. Publish code, coverage counts and aggregate results. Compare methods net of modeled costs and retain raw versus adjusted significance, trade count, drawdown, and a matched benchmark.

## Execution costs and recovery

Pin execution assumptions per market, liquidity regime, and strategy before ranking. Keep the original 30 bps per side intraday assumptions as a stress case. Label lower values as sensitivity scenarios until measured spread, slippage and fees support calibration. Use gross and net controls on the same signals.

Keep independent, atomic checkpoints with the source-data, code, and cost-model hashes. Verify the original scenario against its saved replay, and demonstrate a restart that restores completed work before relying on the new runner.
