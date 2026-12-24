# Profit exit rule - needs Dilip's decision

Offline research only. The VMM workflow, production planner, broker adapter, account flags and credentials were not changed.

## Prior Stock project evidence

- The Nov. 9 exit grid studied roughly 390 versions on 586 surviving TSX stocks. Baseline CAGR was 21.7% with 45.9% drawdown. Locking 3% after a 13% gain yielded 20.5–23.8% CAGR, with favorable robustness in 3 of 10 tests. The 20%-to-break-even lock was described as weak. Tight 5–10% trails returned about 1–16% CAGR. The winning 28% trail with a further-drop re-entry condition returned 27.6% CAGR and 37.6% drawdown, but the notes flag survivor bias, in-sample selection, and a different next-close modeling convention. The existing trailing-stop family was not re-searched.
- The weekly lessons record that fixed 10% and 15% entry stops cost about 2–5 percentage points annually. A 20% fixed entry stop offered no clear gain. A sell limit missed a falling session in one recorded case. Rebuy-on-bounce had already been rejected. The old records reviewed did not list these exact half-sale or fixed +25% exit rules.
- The new evidence for revisiting the break-even mechanism is the delisted-inclusive panel, separate current account profiles, and next-open rather than next-close execution. A 12% trail armed only after +15% is distinct from the rejected unconditional tight trails.

## Results

C$5,000 per account, whole shares, no leverage, 0.50% trading cost per side plus modeled liquidity slippage. The accompanying aggregate also contains the 0.30% sensitivity. Earlier is 2003–2017 and later is 2018–November 2026. The thresholds were fixed before this replay. Both historical slices have been studied previously and do not constitute a fresh holdout. The Canadian panel contains 5,286 priced common listings, including 2,893 delisted. The modeled baseline applies the pinned default TFSA and RRSP signals. Unresolved corporate-action records remain in the aggregate.

A = reference, B = half at +20%, C = half at +30%, D = arm 12% trail at +15%, E = arm entry-price stop at +20%, F = full at +25%. A former winner is a position that gained at least 20% on a close and later closed at a cumulative net loss. Trade averages and counts are per closed position; the two legs of a half sale are combined. Average wins and losses are in CAD.

| Account | Slice | Rule | CAGR | Max drawdown | Return / drawdown | Win rate | Avg win | Avg loss | Trades / yr | Winners to losses | Limit replay CAGR / drawdown |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| RRSP | earlier | A | 14.37% | 26.72% | 0.538 | 42.8% | 387.78 | -113.24 | 26.7 | 46 | — |
| RRSP | earlier | B | 11.70% | 19.58% | 0.597 | 54.5% | 193.39 | -98.81 | 27.3 | 0 | — |
| RRSP | earlier | C | 12.18% | 21.20% | 0.575 | 47.8% | 249.77 | -99.23 | 27.2 | 27 | — |
| RRSP | earlier | D | 8.68% | 30.15% | 0.288 | 48.8% | 150.57 | -89.90 | 40.5 | 7 | — |
| RRSP | earlier | E | 15.27% | 27.94% | 0.547 | 43.3% | 404.58 | -112.95 | 27.4 | 45 | — |
| RRSP | earlier | F | 9.67% | 25.82% | 0.375 | 49.1% | 156.28 | -95.06 | 43.0 | 32 | — |
| RRSP | later | A | 6.35% | 51.57% | 0.123 | 40.2% | 165.95 | -40.88 | 21.2 | 21 | 7.83% / 39.80% |
| RRSP | later | B | 2.83% | 50.95% | 0.055 | 48.5% | 111.26 | -49.11 | 22.4 | 4 | 4.69% / 43.79% |
| RRSP | later | C | 4.88% | 42.84% | 0.114 | 44.6% | 137.58 | -45.96 | 22.7 | 10 | 1.96% / 45.34% |
| RRSP | later | D | -4.68% | 64.95% | -0.072 | 49.3% | 68.10 | -47.73 | 31.7 | 2 | -3.08% / 57.31% |
| RRSP | later | E | 6.29% | 53.80% | 0.117 | 36.7% | 160.37 | -36.33 | 23.6 | 21 | 6.15% / 47.89% |
| RRSP | later | F | 3.46% | 46.58% | 0.074 | 49.6% | 91.71 | -54.32 | 38.7 | 8 | -2.20% / 53.05% |
| TFSA | earlier | A | 7.70% | 41.68% | 0.185 | 40.6% | 563.69 | -283.52 | 12.0 | 37 | — |
| TFSA | earlier | B | 7.77% | 30.03% | 0.259 | 63.0% | 271.00 | -302.04 | 12.1 | 0 | — |
| TFSA | earlier | C | 8.23% | 33.25% | 0.247 | 52.5% | 377.33 | -281.10 | 12.1 | 19 | — |
| TFSA | earlier | D | 4.80% | 50.90% | 0.094 | 56.6% | 255.31 | -272.60 | 22.9 | 8 | — |
| TFSA | earlier | E | 7.48% | 41.74% | 0.179 | 40.7% | 426.94 | -190.30 | 12.9 | 46 | — |
| TFSA | earlier | F | 4.46% | 39.63% | 0.113 | 55.5% | 285.41 | -296.08 | 23.1 | 14 | — |
| TFSA | later | A | 11.20% | 43.84% | 0.255 | 39.7% | 435.89 | -135.79 | 13.0 | 25 | 9.27% / 43.02% |
| TFSA | later | B | 11.83% | 39.01% | 0.303 | 61.9% | 276.93 | -200.34 | 14.1 | 0 | 5.75% / 31.41% |
| TFSA | later | C | 12.32% | 43.52% | 0.283 | 52.4% | 355.68 | -180.75 | 14.1 | 12 | 7.90% / 34.06% |
| TFSA | later | D | 4.15% | 48.48% | 0.086 | 54.0% | 155.10 | -142.04 | 23.7 | 9 | -2.32% / 42.48% |
| TFSA | later | E | 7.08% | 54.97% | 0.129 | 37.6% | 329.65 | -100.31 | 12.2 | 24 | 3.22% / 46.91% |
| TFSA | later | F | 1.15% | 66.27% | 0.017 | 52.7% | 159.37 | -142.13 | 22.8 | 11 | -1.80% / 60.46% |

## Decision

- RRSP: No rule passed the return/drawdown gate at both fees.
  Still ahead under the opening-limit sensitivity: none.
- TFSA: B, C passed the return/drawdown gate at both fees in the research proxy.
  Still ahead under the opening-limit sensitivity: C.

Rules meeting the tested return/drawdown screens in both accounts: none.

The limit sensitivity used the production order limits of 101% of the prior close for buys and 97% for sells. An opening below a sell limit or above a buy limit did not fill. Daily OHLC cannot establish an intraday fill, so this sensitivity excludes them. ETF cash parking and intraday guards remain outside the reference.

The research baseline was verified against its unmodified offline counterpart for each of the 8 account/period/fee combinations. Production parity and actual broker average costs remain unverified.

The Dec. 24 tracked bot snapshots showed zero sell orders in either account and omitted broker average buy prices. The displayed 12-month return is a ranking input. It cannot be used as the gain on the held lot. No profit-exit stock list can be verified from those reports.

## Verification

14,933 closed fill legs audited across 48 replays. No same-session signal/fill or duplicate half sale was found. 0 of 20 later comparisons showed a positive adjusted lower bound for incremental return. These development periods cannot establish prospective performance.
