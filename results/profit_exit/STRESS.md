# Second look at the profit exits that passed

Data: {'loaded': 1454, 'delisted': 824, 'source': 'EODHD incl. delisted'}

Code and the conditions set in advance: `lab/profit_exit_stress.py`. A = today's rules, D = 12% trail once +15%, F = sell all at +25%.

## TFSA

| Check | A | D | F |
|---|---|---|---|
| Out-of-sample return / dd / ratio | 23.9% / -40.1% / 0.60 | 25.8% / -30.0% / 0.86 | 32.3% / -23.7% / 1.36 |
| Stricter data-error screen, out-of-sample | 23.3% / -43.0% / 0.54 | 23.0% / -33.5% / 0.69 | 28.6% / -26.2% / 1.09 |
| Stricter data-error screen, in-sample | 4.1% / -48.3% / 0.09 | 11.4% / -34.1% / 0.33 | 10.0% / -46.9% / 0.21 |
| Re-buy allowed after 20 trading days | - | 18.2% / -46.6% / 0.39 | 24.2% / -33.8% / 0.72 |
| Re-buy allowed after 120 trading days | - | 21.0% / -40.6% / 0.52 | 29.4% / -37.1% / 0.79 |
| Re-buy allowed after 250 trading days | - | 22.7% / -31.8% / 0.71 | 28.6% / -28.1% / 1.02 |
| Re-buy allowed after 500 trading days | - | 19.3% / -30.1% / 0.64 | 28.9% / -28.8% / 1.00 |
| Stock money starts at $2,300 | 26.1% / -42.2% / 0.62 | 29.6% / -34.7% / 0.85 | 31.9% / -23.0% / 1.39 |
| Fresh 3-year starts (all, 72): beats A on ratio / on return / drawdown no worse | - | 50% / 49% / 83% | 86% / 81% / 89% |
| Fresh 3-year starts (all): median return / median dd | 6.6% / -36.7% | 10.2% / -26.3% | 16.3% / -23.7% |
| Fresh 3-year starts (start 2006-2012, 28): beats A on ratio / on return / drawdown no worse | - | 36% / 36% / 79% | 93% / 86% / 89% |
| Fresh 3-year starts (start 2006-2012): median return / median dd | 2.7% / -46.5% | 1.1% / -36.5% | 7.7% / -35.3% |
| Fresh 3-year starts (start 2013+, 44): beats A on ratio / on return / drawdown no worse | - | 59% / 57% / 86% | 82% / 77% / 89% |
| Fresh 3-year starts (start 2013+): median return / median dd | 12.9% / -32.3% | 18.9% / -24.0% | 21.6% / -22.2% |
| Fresh 3-year starts, real account with ETF parking (all, 72): beats A on ratio / on return / drawdown no worse | - | 56% / 49% / 74% | 65% / 53% / 79% |
| Fresh 3-year starts, real account with ETF parking (all): median return / median dd | 12.3% / -21.2% | 13.6% / -18.9% | 14.2% / -19.0% |
| Fresh 3-year starts, real account with ETF parking (start 2006-2012, 28): beats A on ratio / on return / drawdown no worse | - | 54% / 46% / 75% | 64% / 61% / 68% |
| Fresh 3-year starts, real account with ETF parking (start 2006-2012): median return / median dd | 4.5% / -31.3% | 7.4% / -25.7% | 8.2% / -26.6% |
| Fresh 3-year starts, real account with ETF parking (start 2013+, 44): beats A on ratio / on return / drawdown no worse | - | 57% / 50% / 73% | 66% / 48% / 86% |
| Fresh 3-year starts, real account with ETF parking (start 2013+): median return / median dd | 16.2% / -20.5% | 16.0% / -18.5% | 16.7% / -18.7% |
| 30% of stocks removed, 20 runs: beats A on ratio / on return / drawdown no worse | - | 20 / 13 / 20 | 20 / 13 / 20 |
| 30% of stocks removed: median return / dd | 20.8% / -40.5% | 23.8% / -28.7% | 23.0% / -23.1% |

| Year | A | D | F |
|---|---|---|---|
| 2006 | 19.4% | 29.5% | 42.1% |
| 2007 | 14.4% | 40.1% | -2.3% |
| 2008 | -47.9% | -28.5% | -23.5% |
| 2009 | 45.6% | 29.8% | 35.1% |
| 2010 | 28.1% | 66.9% | 49.4% |
| 2011 | -37.4% | -24.8% | -29.6% |
| 2012 | 0.6% | 8.0% | 6.5% |
| 2013 | 50.7% | 30.0% | 46.2% |
| 2014 | 11.8% | -0.8% | -3.3% |
| 2015 | 13.4% | 25.6% | 8.8% |
| 2016 | 25.1% | 9.3% | 81.2% |
| 2017 | 49.9% | 17.3% | 10.0% |
| 2018 | -23.2% | -20.3% | -0.5% |
| 2019 | 27.6% | 16.7% | 19.9% |
| 2020 | 28.3% | 88.7% | 72.1% |
| 2021 | 3.3% | 72.1% | 37.1% |
| 2022 | 12.1% | 45.5% | 40.1% |
| 2023 | 12.5% | 3.7% | -3.8% |
| 2024 | 62.1% | 46.1% | 45.2% |
| 2025 | 95.2% | 46.8% | 48.9% |
| 2026 | 7.4% | -1.5% | 30.5% |

**TFSA, F against the three conditions: 3-year starts ok, 30% removal ok, strict data ok**

## RRSP

| Check | A | D | F |
|---|---|---|---|
| Out-of-sample return / dd / ratio | 17.5% / -27.0% / 0.65 | 9.1% / -22.8% / 0.40 | 7.6% / -23.3% / 0.33 |
| Stricter data-error screen, out-of-sample | 14.1% / -31.0% / 0.45 | 9.3% / -24.5% / 0.38 | 8.3% / -22.4% / 0.37 |
| Stricter data-error screen, in-sample | 18.4% / -27.4% / 0.67 | 14.9% / -17.8% / 0.84 | 10.6% / -19.0% / 0.56 |
| Re-buy allowed after 20 trading days | - | 12.0% / -26.5% / 0.45 | 11.4% / -24.3% / 0.47 |
| Re-buy allowed after 120 trading days | - | 9.6% / -23.5% / 0.41 | 9.7% / -25.5% / 0.38 |
| Re-buy allowed after 250 trading days | - | 10.3% / -22.8% / 0.45 | 8.2% / -23.2% / 0.35 |
| Re-buy allowed after 500 trading days | - | 10.0% / -22.8% / 0.44 | 8.1% / -23.3% / 0.35 |
| Stock money starts at $2,300 | 20.1% / -32.7% / 0.61 | 11.9% / -34.4% / 0.35 | 13.2% / -34.5% / 0.38 |
| Fresh 3-year starts (all, 72): beats A on ratio / on return / drawdown no worse | - | 68% / 35% / 93% | 49% / 19% / 88% |
| Fresh 3-year starts (all): median return / median dd | 12.2% / -24.5% | 12.4% / -15.8% | 8.8% / -16.2% |
| Fresh 3-year starts (start 2006-2012, 28): beats A on ratio / on return / drawdown no worse | - | 82% / 61% / 96% | 71% / 39% / 100% |
| Fresh 3-year starts (start 2006-2012): median return / median dd | 11.7% / -25.9% | 20.4% / -15.9% | 11.1% / -15.7% |
| Fresh 3-year starts (start 2013+, 44): beats A on ratio / on return / drawdown no worse | - | 59% / 18% / 91% | 34% / 7% / 80% |
| Fresh 3-year starts (start 2013+): median return / median dd | 13.0% / -23.5% | 9.9% / -15.7% | 8.2% / -18.8% |
| Fresh 3-year starts, real account with ETF parking (all, 72): beats A on ratio / on return / drawdown no worse | - | 56% / 46% / 72% | 38% / 25% / 79% |
| Fresh 3-year starts, real account with ETF parking (all): median return / median dd | 13.0% / -19.2% | 12.1% / -17.3% | 11.7% / -16.1% |
| Fresh 3-year starts, real account with ETF parking (start 2006-2012, 28): beats A on ratio / on return / drawdown no worse | - | 57% / 50% / 71% | 43% / 25% / 79% |
| Fresh 3-year starts, real account with ETF parking (start 2006-2012): median return / median dd | 9.5% / -27.2% | 10.2% / -20.5% | 7.0% / -19.8% |
| Fresh 3-year starts, real account with ETF parking (start 2013+, 44): beats A on ratio / on return / drawdown no worse | - | 55% / 43% / 73% | 34% / 25% / 80% |
| Fresh 3-year starts, real account with ETF parking (start 2013+): median return / median dd | 13.1% / -17.2% | 12.3% / -15.7% | 12.3% / -15.4% |
| 30% of stocks removed, 20 runs: beats A on ratio / on return / drawdown no worse | - | 3 / 0 / 20 | 0 / 0 / 19 |
| 30% of stocks removed: median return / dd | 13.4% / -29.1% | 6.7% / -19.0% | 5.6% / -21.1% |

| Year | A | D | F |
|---|---|---|---|
| 2006 | 24.8% | 14.5% | 27.3% |
| 2007 | 50.6% | 5.1% | 6.5% |
| 2008 | -25.2% | -8.7% | -9.3% |
| 2009 | 31.5% | 15.4% | 19.1% |
| 2010 | 34.2% | 42.1% | 24.9% |
| 2011 | -12.1% | -4.9% | -5.9% |
| 2012 | 8.3% | 17.4% | 9.1% |
| 2013 | 76.1% | 63.8% | 32.2% |
| 2014 | 15.7% | 17.8% | 6.6% |
| 2015 | 17.6% | 12.2% | 12.6% |
| 2016 | 17.8% | 1.9% | 4.0% |
| 2017 | 4.1% | 8.3% | 1.5% |
| 2018 | -10.1% | -1.5% | -3.6% |
| 2019 | 26.1% | 18.0% | 12.8% |
| 2020 | 2.1% | 9.3% | -3.3% |
| 2021 | 33.6% | 20.5% | 21.7% |
| 2022 | 11.5% | 7.5% | 6.9% |
| 2023 | 9.0% | 5.1% | -0.9% |
| 2024 | 18.0% | 17.7% | 19.1% |
| 2025 | 102.1% | 16.8% | 24.8% |
| 2026 | 6.6% | -1.4% | 5.2% |

**RRSP, F against the three conditions: 3-year starts FAIL, 30% removal FAIL, strict data FAIL**

