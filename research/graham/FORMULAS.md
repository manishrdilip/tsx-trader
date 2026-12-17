# Formulas implemented (code: `panel.py`, `strategies/graham.py`)

| Name | Formula | Origin | Notes |
|---|---|---|---|
| NCAV | (Current assets − Total liabilities − Preferred) / shares | BG ch 7, 15 | Buy ≤ k×NCAV, k ∈ {0.40,0.50,0.60,0.667,0.75,0.90}; exit at price ≥ NCAV or 2 yrs |
| Net current assets (working capital) | CA − CL | BG ch 14 | Debt test: LTD ≤ NCA (defensive), ≤ 1.1×NCA (enterprising) |
| Current ratio | CA / CL | BG ch 14/15 | ≥ 2 defensive, ≥ 1.5 enterprising |
| 3-yr avg EPS | mean(EPS_t, EPS_t−1, EPS_t−2), EPS = NI to common / shares | BG ch 12, 14 | split-adjusted to today's share count |
| 10-yr growth | EPS3_t ≥ 4/3 × EPS3_t−9 | BG ch 14 | |
| P/E (defensive) | Price / EPS3 ≤ 15 | BG ch 14 | |
| P/B and product | P/B ≤ 1.5 or P/E × P/B ≤ 22.5 | BG ch 14 | |
| Graham Number | √(22.5 × EPS3 × BVPS) | derived from BG ch 14 (15×1.5) | label is common usage, not Graham's term |
| Growth value | V = EPS_norm × (8.5 + 2g) | BG ch 11 | g = trailing 6-yr EPS CAGR (ex-ante), capped 0–15%, × scenario {0.5,1,1.5}; EPS_norm = 7-yr avg |
| Price vs tangible assets | P < 1.2 × tangible BVPS | BG ch 15 | |
| Margin-of-safety composite | rank(E7/P)+rank(TBV/P)+rank(NCAV/P)+rank(FCF/P) | AD of ch 20 | |
| Payout / coverage / accruals | Div paid / NI ≤ 60%; div ≤ FCF; (NI − CFO)/TA < 5%; share growth < 6%/3 yrs | AD of ch 12/19 | |
| Split index | g_t = ∏ jumps in raw/adjusted price ratio > 30% | engineering | converts statement shares to current shares |
