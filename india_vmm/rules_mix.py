"""India MIX rules (INDIA_STRATEGY=mix): pure functions, no broker or network calls.

Tested 2006 - Nov 2026 on NSE daily files incl. 922 delisted companies (UniversalQuantLab
results/big-tests-v1/india). It beat NIFTYBEES and the random-portfolio "luck line"; the old
India VMM rules did not. In 1,000 damaged re-runs it beat NIFTYBEES over 5 years 88% of the time.

Target money split (of the money the bot manages):
  40% momentum sleeve - 5 NSE stocks, equal weight (8% each)
  40% NIFTYBEES.NS
  20% GOLDBEES.NS

Momentum sleeve:
  Universe: plain NSE stocks (no ETFs/indices/SGBs), close >= Rs 50,
            60-session median traded value (close x volume) >= Rs 5 crore, >= 253 sessions of history.
  Rank by 252-session total return. Keep only return > 0 AND close > 200-day average. Top 5.
  Review once a month (first run of a new month, using the last completed session = previous month end).
  A stock is sold only when it drops out of the top 5 at the review (winners are held, not trimmed).

Sleeve rebalance: back to 40/40/20 at the first run of Jan, Apr, Jul and Oct.
New money: free cash is always spent toward the target (underweight parts first).
No market filter (the tested mix had none).

Switch-over from the old VMM holdings: 4 weekly steps. Each step moves 1/(4 - k) of the remaining
gap (k = steps already done), so the 4 steps are about equal. Buys follow the cash freed by sells.
"""
import math
import os

import numpy as np
import pandas as pd

from rules import is_candidate, tick_up, tick_down, _order

NIFTY = "NIFTYBEES.NS"
GOLD = "GOLDBEES.NS"
ETFS = (NIFTY, GOLD)
W_MOM, W_NIFTY, W_GOLD = 0.40, 0.40, 0.20
N_MOM = 5
MIN_PRICE = 50.0
MIN_MEDIAN_TRADED = 50_000_000.0  # Rs 5 crore, 60-session median
MIN_HISTORY = 253
REBAL_MONTHS = (1, 4, 7, 10)
TRANSITION_STEPS = 4
TRANSITION_DAYS = 7
MIN_TRADE_INR = float(os.environ.get("INDIA_MIX_MIN_TRADE_INR", "100") or 100)  # skip dust orders
# Small accounts: a pick whose single share costs more than this x its rupee target cannot be bought in whole
# shares; the next-ranked stock that fits is used instead (logged). Keeps the money invested as tested.
AFFORD_X = float(os.environ.get("INDIA_MIX_AFFORD_X", "1.0") or 1.0)
MAX_STOCK_ORDER_PCT = float(os.environ.get("INDIA_MIX_MAX_STOCK_ORDER_PCT", "0.15") or 0.15)
MAX_ETF_ORDER_PCT = float(os.environ.get("INDIA_MIX_MAX_ETF_ORDER_PCT", "0.40") or 0.40)
MAX_ORDERS_PER_RUN = int(float(os.environ.get("INDIA_VMM_MAX_ORDERS", "25") or 25))
BUY_UP, SELL_DN = 1.01, 0.97


def mix_signals(closes, volumes):
    """Top-5 momentum picks from completed sessions. Returns a dict (like rules.signals)."""
    closes = closes.sort_index()
    volumes = volumes.reindex(index=closes.index, columns=closes.columns)
    close = closes.iloc[-1]
    sma200 = closes.rolling(200, min_periods=200).mean().iloc[-1]
    if len(closes) >= MIN_HISTORY:
        r12 = closes.iloc[-1] / closes.iloc[-253] - 1
    else:
        r12 = pd.Series(np.nan, index=closes.columns)
    dv60 = (closes * volumes).rolling(60, min_periods=40).median().iloc[-1]
    hist = closes.notna().sum()
    cand = pd.Series([is_candidate(s) for s in closes.columns], index=closes.columns, dtype=bool)
    elig = cand & (close >= MIN_PRICE) & (dv60 >= MIN_MEDIAN_TRADED) & (hist >= MIN_HISTORY) & r12.notna()
    ok = elig & (r12 > 0) & (close > sma200)
    ranked = r12[ok].sort_values(ascending=False).index.tolist()
    return {"date": closes.index[-1], "close": close, "sma200": sma200, "r12": r12, "hist": hist,
            "eligible": elig, "n_eligible": int(elig.sum()), "ranked": ranked, "top": ranked[:N_MOM],
            "keep_cut": np.nan, "market": NIFTY, "market_ok": True,
            "market_close": float(close.get(NIFTY, np.nan)), "market_sma": float(sma200.get(NIFTY, np.nan))}


def month_key(d):
    d = pd.Timestamp(d)
    return f"{d.year:04d}-{d.month:02d}"


def target_values(equity, mom_names):
    """Rupee target per symbol. Empty momentum list -> that 40% waits in cash until picks exist."""
    t = {NIFTY: W_NIFTY * equity, GOLD: W_GOLD * equity}
    for s in mom_names:
        t[s] = t.get(s, 0.0) + W_MOM * equity / N_MOM
    return t


def desired_shares(ledger, prices, targets, step_frac):
    """Shares to hold after this step. step_frac = 1 moves fully to target."""
    out = {}
    for s in set(ledger) | set(targets):
        px = prices.get(s, np.nan)
        cur = int(ledger.get(s, 0))
        if not (px == px and px > 0):
            out[s] = cur  # no price: leave as is
            continue
        tgt = targets.get(s, 0.0) / px
        x = cur + step_frac * (tgt - cur)
        # selling: round up (keep a share rather than sell a whole small position too early); buying: round down
        out[s] = max(0, int(math.ceil(x - 1e-9) if tgt < cur else math.floor(x + 1e-9)))
    return out


def plan_mix(sig, ledger, equity, cash, today, state, open_syms=frozenset(), protected=frozenset()):
    """Return (orders, notes, state_updates).

    ledger: {symbol: qty} the bot owns (ETFs included). equity: money the bot manages.
    cash: cash for buys now (sell proceeds settle T+1, so buys catch up on later runs).
    state: the bot state dict (reads mix_*); state_updates holds the new mix_* keys.
    """
    notes, upd = [], {}
    today = pd.Timestamp(today)
    prices = {s: float(v) for s, v in sig["close"].items() if v == v}
    mom_held = [s for s, q in ledger.items() if q > 0 and s not in ETFS]
    picks = list(state.get("mix_picks", []))
    review = state.get("mix_review_month") != month_key(today)
    if review or not picks:
        slot_target = W_MOM * equity / N_MOM
        ranked = list(sig.get("ranked", sig["top"]))
        new_top = list(sig["top"])
        keep = [s for s in picks if s in new_top]
        fits = [s for s in ranked if s not in keep and prices.get(s, np.inf) <= AFFORD_X * slot_target]
        skipped = [s for s in new_top if s not in keep and s not in fits[: N_MOM - len(keep)] and prices.get(s, 0) > AFFORD_X * slot_target]
        picks = keep + fits[: N_MOM - len(keep)]
        if skipped:
            notes.append(f"too expensive for an 8% slot (Rs {slot_target:,.0f}) in whole shares, next-ranked used instead: {', '.join(skipped)}")
        upd["mix_picks"] = picks
        upd["mix_review_month"] = month_key(today)
        notes.append(f"monthly review ({month_key(today)}): top {N_MOM} = {', '.join(picks) or 'none qualify'}")

    targets = target_values(equity, picks)
    tr = dict(state.get("mix_transition", {}))
    sell_today = False
    step_frac = 0.0
    if tr.get("done_steps", 0) < TRANSITION_STEPS:
        last = tr.get("last_step")
        if last is None or (today - pd.Timestamp(last)).days >= TRANSITION_DAYS:
            k = int(tr.get("done_steps", 0))
            step_frac = 1.0 / (TRANSITION_STEPS - k)
            tr = {"done_steps": k + 1, "last_step": str(today.date()), "started": tr.get("started", str(today.date()))}
            upd["mix_transition"] = tr
            sell_today = True
            notes.append(f"switch-over step {k + 1} of {TRANSITION_STEPS}: moving {step_frac * 100:.0f}% of the remaining gap")
        desired = dict(state.get("mix_desired", {}))
        if sell_today or not desired:
            desired = desired_shares(ledger, prices, targets, step_frac if sell_today else 0.0)
            upd["mix_desired"] = desired
    else:
        quarter = review and today.month in REBAL_MONTHS and state.get("mix_rebal_month") != month_key(today)
        if quarter:
            upd["mix_rebal_month"] = month_key(today)
            notes.append("quarterly rebalance to 40/40/20")
        dropped = [s for s in mom_held if s not in picks]
        desired = {}
        for s in set(ledger) | set(targets):
            px = prices.get(s, np.nan)
            cur = int(ledger.get(s, 0))
            tgt_sh = int(math.floor(targets.get(s, 0.0) / px)) if px == px and px > 0 else cur
            if s in dropped:
                desired[s] = 0  # not a current pick (left the top 5, or a switch-over leftover)
            elif quarter:
                desired[s] = tgt_sh  # full rebalance
            else:
                desired[s] = max(cur, tgt_sh) if s in targets else cur  # only top up, never trim winners
        sell_today = review or any(int(ledger.get(s, 0)) > 0 and s not in protected for s in dropped)
        upd["mix_desired"] = desired

    orders = []
    # sells (only on step / review days), never protected, never with an open order
    blocked = []
    if sell_today:
        for s, cur in sorted(ledger.items()):
            want = int(desired.get(s, cur))
            if cur <= want or s in protected:
                continue
            if s in open_syms:
                notes.append(f"{s}: sell skipped, an order is already open today")
                blocked.append(s)
                continue
            px = prices.get(s, np.nan)
            if not (px == px and px > 0):
                notes.append(f"{s}: no price, sell skipped")
                blocked.append(s)
                continue
            qty = cur - want
            if qty * px < MIN_TRADE_INR and want > 0:
                continue
            why = "left the top 5" if want == 0 and s not in ETFS else "toward 40/40/20 target"
            orders.append(_order("SELL", s, qty, tick_down(px * SELL_DN), why))

    # a switch-over step only counts when all of its sells were sent; otherwise retry next run
    if blocked and "mix_transition" in upd:
        upd.pop("mix_transition")
        upd.pop("mix_desired", None)
        notes.append(f"switch-over step NOT counted: sells blocked for {', '.join(blocked)}; will retry next run")

    # buys: underweight parts first, limited by cash and per-order caps
    gaps = []
    for s, want in desired.items():
        cur = int(ledger.get(s, 0))
        px = prices.get(s, np.nan)
        if want > cur and px == px and px > 0 and s not in protected:
            gaps.append(((want - cur) * px, s, want - cur, px))
    gaps.sort(reverse=True)
    cash_left = float(cash)
    for val, s, qty, px in gaps:
        if len(orders) >= MAX_ORDERS_PER_RUN:
            break
        if s in open_syms:
            notes.append(f"{s}: buy skipped, an order is already open today")
            continue
        limit = tick_up(px * BUY_UP)
        cap = (MAX_ETF_ORDER_PCT if s in ETFS else MAX_STOCK_ORDER_PCT) * equity
        q = int(math.floor(min(qty * limit, cap, cash_left) / limit))
        if q < 1 or q * limit < MIN_TRADE_INR:
            continue
        sleeve = "NIFTYBEES 40%" if s == NIFTY else ("GOLDBEES 20%" if s == GOLD else "momentum top 5")
        orders.append(_order("BUY", s, q, limit, f"{sleeve}: toward target"))
        cash_left -= q * limit
    held_val = {s: ledger.get(s, 0) * prices.get(s, 0.0) for s in ledger}
    mom_val = sum(v for s, v in held_val.items() if s not in ETFS)
    if equity > 0:
        notes.insert(0, f"now: momentum {mom_val / equity * 100:.0f}% / NIFTYBEES {held_val.get(NIFTY, 0) / equity * 100:.0f}% / "
                        f"GOLDBEES {held_val.get(GOLD, 0) / equity * 100:.0f}% (target 40/40/20)")
    return orders[:MAX_ORDERS_PER_RUN], notes, upd
