"""VMM v1 order planner (locked plan: claude/vm-momentum-plan-v1.md in the Stock project).

Reads a broker snapshot of the dedicated VMM TFSA, computes signals from daily closes
up to the last completed session, and writes the orders to place at today's session.

Rules (VMM v1):
  Universe: TSX (.TO) common stocks, $1-100, 20d median dollar volume >= $300k, >= 1y history.
  Buy: 12m return in top 10% of universe, close > 200d SMA, XIU > its 200d SMA, free slot.
  Sell: close < 200d SMA, or 12m return drops out of top 40%.
  Slots: up to 20, equal size, whole shares, strongest 12m first.
  Monthly (first run of a new month): momentum share = vol(XIU)/vol(momentum), capped at 100%,
     rest in XIU. 50/50 until 60 days of momentum history exist.
  Small account: momentum budget < $2,000 -> no new momentum buys; slots 5..20 at ~$400 each.
Usage: python plan.py snapshot.json orders.json
"""
import json, math, os, re, sys, time, datetime as dt
import numpy as np, pandas as pd, yfinance as yf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import stock_filter as sf  # noqa: E402

STATE_DIR = os.path.join(ROOT, os.environ.get("VMM_STATE_DIR", "results/vmm_bot"))  # one folder per account
STATE = os.path.join(STATE_DIR, "state.json")
XIU = "XIU.TO"
SUFFIX = os.environ.get("BROKER_SYMBOL_SUFFIX", ".TO")  # how the broker names TSX tickers
FUND = re.compile(r"Fund|Pool|Portfolio|Class\b|Alternative|Bond|Yield|Savings|Target 20|Split|"
                  r"Income Trust|Private|Mint|Trust Units|Corton|Arbitrage|Long Short|Market Neutral", re.I)
SLOT_DOLLARS, MIN_SLOTS = 400.0, 5
MAX_SLOTS = int(os.environ.get("VMM_MAX_SLOTS", "20"))
# Mode: "daily" = sell rules every day (RRSP). "slow" = TFSA low-turnover: 200d/top-40% sells only at the first run
# of each review month (VMM_REVIEW_MONTHS, default every month) and only after VMM_MIN_HOLD_DAYS held; 28% trail stays daily; buys at the monthly review or on a deposit.
# "index" = FHSA: no stock trading at all; every deposit is simply bought into VMM_PARK_TICKER and held.
MODE = os.environ.get("VMM_MODE", "daily").strip().lower()
MIN_HOLD_DAYS = int(os.environ.get("VMM_MIN_HOLD_DAYS", "91"))
DEPOSIT_BUY_CAD = float(os.environ.get("VMM_DEPOSIT_BUY_CAD", "300"))
# Slow mode review months, e.g. "1,4,7,10" = quarterly (TFSA, Nov 2026). Empty = every month.
REVIEW_MONTHS = {int(m) for m in os.environ.get("VMM_REVIEW_MONTHS", "").replace(" ", "").split(",") if m.strip().isdigit()}
MIN_MOM = float(os.environ.get("VMM_MIN_BUDGET", "0") or 0)  # 0 = always invest free cash (tested plan used 2000)
BUY_LIMIT_UP, SELL_LIMIT_DN = 1.01, 0.97
ADOPT = {t.strip().upper() for t in os.environ.get("VMM_ADOPT", "LCFS.TO,MSA.TO,TWM.TO").split(",") if t.strip()}  # manual holdings handed to the bot
INDEX_LEG = os.environ.get("VMM_INDEX_LEG", "false").lower() == "true"  # false: you manage XIU/VEQT yourself
MAX_ORDER = float(os.environ.get("MAX_ORDER_CAD", "800"))  # floor of the per-order cap
MAX_ORDER_PCT = float(os.environ.get("MAX_ORDER_PCT", "0.10"))  # cap grows to this share of the bot's money
MAX_ORDERS = int(os.environ.get("MAX_ORDERS_PER_RUN", "25"))
BUDGET = float(os.environ.get("VMM_BUDGET_CAD", "0") or 0)  # max dollars the bot may manage (0 = whole account)
EXCLUDE = {t.strip().upper() for t in os.environ.get("VMM_EXCLUDE", "LCFS.TO,TWM.TO").split(",") if t.strip()}  # e.g. takeover targets
PROTECTED = {t.strip().upper() for t in os.environ.get("VMM_PROTECTED", "XIU.TO,AIQ.TO,SPCX.TO,SPCX").split(",") if t.strip()}
try:  # stocks sold by the AI drop check are not bought back for a while (<state dir>/ai_blocks.json)
    from ai_judge import judge as _judge
    AI_BLOCKED = _judge.blocked(os.path.join(STATE_DIR, "ai_blocks.json"),  # per account (TFSA / RRSP)
                                dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date().isoformat())
except Exception as _e:
    print("ai block list unreadable:", _e); AI_BLOCKED = set()
EXCLUDE = EXCLUDE | AI_BLOCKED
# Funding source: when good picks can't be bought for lack of cash, the bot sells this ETF to raise it.
# Never bought by the bot; total sold is capped by VMM_FUND_MAX_CAD (tracked in state). 0 = off.
FUND_TICKER = os.environ.get("VMM_FUND_TICKER", "VEQT.TO").strip().upper()
FUND_MAX = float(os.environ.get("VMM_FUND_MAX_CAD", "3500") or 0)
FUND_KEEP = float(os.environ.get("VMM_FUND_KEEP_CAD", "0") or 0)  # never sell below this VEQT value
# Parking: cash left after momentum buys (e.g. all slots full) goes into a long-term ETF so money is never idle.
# Momentum buys always get first claim on cash each run; only the leftover is parked. "" = off.
PARK_TICKER = os.environ.get("VMM_PARK_TICKER", "VEQT.TO").strip().upper()
PARK_MIN = float(os.environ.get("VMM_PARK_MIN_CAD", "100") or 100)   # park only if leftover is at least this
PARK_KEEP = float(os.environ.get("VMM_PARK_KEEP_CAD", "20") or 0)    # small cash buffer left in the account


GUARD_XIU_DROP = float(os.environ.get("VMM_GUARD_XIU_DROP_PCT", "2.0"))   # XIU down this much today -> guard
GUARD_VIX = float(os.environ.get("VMM_GUARD_VIX", "30"))                   # VIX at/above this -> guard
LOSS_HALT_PCT = float(os.environ.get("VMM_LOSS_HALT_PCT", "15"))  # account down this much vs its 7-day high -> no buys
STALE_BDAYS = int(os.environ.get("VMM_STALE_BDAYS", "2"))  # newest close older than this many business days -> no trading


# Calm filter (tested 9 Dec 2026, Stock doc vmm-calm-portfolio-backtest / vmm-slots-parking-ranking-test):
# keep only buy candidates whose 60d volatility is in the calmer half of the candidates AND whose residual
# momentum (vs XIU, beta-adjusted, 12-1 month, scaled by residual vol) is in the top half. Off unless VMM_CALM=true.
CALM = os.environ.get("VMM_CALM", "false").strip().lower() == "true"


def calm_filter(C, ranked, xiu="XIU.TO"):
    """Return the ranked Series filtered to calm + strong-residual names (order kept)."""
    if len(ranked) < 4:
        return ranked
    R = C[list(ranked.index)].pct_change(fill_method=None).iloc[-252:]
    X = C[xiu].pct_change().iloc[-252:]
    beta = R.apply(lambda s: s.cov(X) / X.var())
    res = R - np.outer(X.values, beta.values)
    rmom = res.iloc[:-21].sum() / res.iloc[:-21].std()
    vol = R.iloc[-60:].std()
    keep = (vol.rank(pct=True) <= .5) & (rmom.rank(pct=True) > .5)
    return ranked[keep.reindex(ranked.index).fillna(False).astype(bool)]


def stale(last_date, today):
    """True when the newest close is too old (e.g. Yahoo stopped updating)."""
    return int(np.busday_count(last_date, today)) > STALE_BDAYS


def loss_halt(eq_hist, equity, today, pct=None):
    """Account equity vs its highest value recorded over the last 7 days."""
    pct = LOSS_HALT_PCT if pct is None else pct
    recent = [v for d, v in eq_hist.items() if (today - dt.date.fromisoformat(d)).days <= 7]
    peak = max(recent + [equity])
    return pct > 0 and equity < peak * (1 - pct / 100), peak


GUARD_VIX_JUMP = float(os.environ.get("VMM_GUARD_VIX_JUMP_PCT", "20"))     # VIX up this much today -> guard
RUN_SLOT = os.environ.get("RUN_SLOT", "AM")
# 28% trailing rule (tested 9 Nov 2026, claude/vmm-exit-rules-grid-2026-11-09.md):
# sell when the close is TRAIL_PCT below the highest close since the bot started tracking the stock;
# after such a sale, buy it back only once it is REBUY_DROP_PCT below the sale price (normal buy rules still apply).
TRAIL_PCT = float(os.environ.get("VMM_TRAIL_PCT", "28") or 0)
# 100 = never buy back (tested 18 Nov 2026 on real delisted data: 25.6%/yr vs 21.7% with 10; claude/vmm-trail-timing-and-rebuy-test-2026-11-18.md)
REBUY_DROP = float(os.environ.get("VMM_REBUY_DROP_PCT", "100") or 0)

# Profit exit (tested 24 Dec 2026, results/profit_exit/): sell the whole holding once the close is this % above the
# broker's average buy price. Checked every run, also in slow mode and inside the minimum hold. 0 / OFF by default.
# A stock sold this way is never bought back (every shorter wait tested worse), same as the 28% rule.
PROFIT_PCT = float(os.environ.get("VMM_PROFIT_EXIT_PCT", "25") or 0)
PROFIT_ON = os.environ.get("VMM_PROFIT_EXIT", "false").strip().lower() == "true" and PROFIT_PCT > 0
RETRY_WAIT = 20  # seconds between price retries


def retry_missing(C, V, tickers, tries=3):
    """Re-download holdings whose newest close is blank. Returns (C, V, tickers still without a price)."""
    blank = lambda: [t for t in tickers if t not in C or not np.isfinite(C[t].iloc[-1])]
    for k in range(tries):
        miss = blank()
        if not miss:
            break
        time.sleep(RETRY_WAIT if k else 0)
        try:
            c, v = prices(miss)
        except Exception as e:
            print("price retry failed:", e); continue
        C, V = C.copy(), V.copy()
        for t in miss:
            if t in c and C.index[-1] in c.index and np.isfinite(c[t].get(C.index[-1], np.nan)):
                C[t] = c[t].reindex(C.index); V[t] = v[t].reindex(C.index)
    return C, V, blank()


def buy_price(t, broker_cost, units, saved, C, since):
    """(average buy price, None) or (None, why it can't be trusted). Uses the broker's figure; the saved one only
    when the broker's is blank and the share count has not changed. A price outside what the stock traded at since
    the bot bought it means a split or a wrong figure, so it is refused rather than read as a huge gain."""
    cost = broker_cost
    if not cost and saved and saved.get("units") == units:
        cost = saved.get("cost")
    if not cost:
        return None, "broker gives no average buy price"
    if t not in C:
        return None, "no price data"
    seen = C[t][C.index >= pd.Timestamp(since) - pd.Timedelta(days=7)].dropna()
    if len(seen) and not seen.min() * 0.85 <= cost <= seen.max() * 1.15:
        return None, f"buy price {cost:.2f} does not fit its price history ({seen.min():.2f}-{seen.max():.2f}); split?"
    return float(cost), None


def market_guard():
    """Shock check on 15-minute bars: XIU intraday drop and the VIX fear index.
    Guard mode = no new buys and no VEQT selling; the normal sell rules still run."""
    why = []
    try:
        x = yf.download(XIU, period="5d", interval="15m", auto_adjust=False, progress=False, threads=False, multi_level_index=False)["Close"].dropna()
        xd = yf.download(XIU, period="10d", interval="1d", auto_adjust=False, progress=False, threads=False, multi_level_index=False)["Close"].dropna()
        today = dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date()
        prev = float(xd[xd.index.date < today].iloc[-1]); last = float(x.iloc[-1])
        chg = (last / prev - 1) * 100
        if chg <= -GUARD_XIU_DROP: why.append(f"XIU {chg:+.1f}% today")
    except Exception as e:
        print("guard: XIU check failed", e)
    try:
        v = yf.download("^VIX", period="10d", interval="1d", auto_adjust=False, progress=False, threads=False, multi_level_index=False)["Close"].dropna()
        vl, vp = float(v.iloc[-1]), float(v.iloc[-2])
        if vl >= GUARD_VIX: why.append(f"VIX {vl:.1f} (fear high)")
        if (vl / vp - 1) * 100 >= GUARD_VIX_JUMP: why.append(f"VIX jumped {(vl/vp-1)*100:.0f}%")
    except Exception as e:
        print("guard: VIX check failed", e)
    return why


def to_broker(t):
    return t[:-3] + SUFFIX if t.endswith(".TO") else t


def from_broker(s):
    s = (s or "").upper()
    if s.endswith(".TO"):
        return s
    if s.endswith(SUFFIX.upper()) and SUFFIX:
        s = s[: -len(SUFFIX)]
    return s + ".TO"


def universe():
    tick = json.load(open(os.path.join(ROOT, "universe_tickers.json")))
    out = []
    for t in tick:
        if not t.endswith(".TO") or any(k in t for k in ("-DB", "-PF", "-WT")):
            continue
        if not sf.is_stock(t):
            continue
        name = sf.company(t) or ""
        if not name or FUND.search(name):
            continue
        out.append(t)
    return out


def prices(tickers):
    frames = []
    for i in range(0, len(tickers), 100):
        d = yf.download(tickers[i:i + 100], period="2y", interval="1d", auto_adjust=True,
                        progress=False, group_by="ticker", threads=True)
        frames.append(d)
    D = pd.concat(frames, axis=1)
    lv = D.columns.get_level_values(0).unique()
    C = pd.DataFrame({t: D[t]["Close"] for t in lv})
    V = pd.DataFrame({t: D[t]["Volume"] for t in lv})
    C = C.dropna(how="all")
    # use completed sessions only
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date()
    C = C[C.index.date < today]
    return C, V.reindex(C.index)


def main(snap_path, out_path):
    snap = json.load(open(snap_path))
    state = json.load(open(STATE)) if os.path.exists(STATE) else {}
    actual, broker_cost = {}, {}
    for p in snap["positions"]:
        if p.get("symbol") and (p.get("units") or 0) > 0:
            actual[from_broker(p["symbol"])] = int(math.floor(p["units"]))
            broker_cost[from_broker(p["symbol"])] = p.get("avg_cost")
    # Ledger: the bot only manages shares IT bought. Everything else in the account is ignored.
    ledger = {t: int(u) for t, u in state.get("ledger", {}).items()}
    open_now = {from_broker(o.get("symbol")) for o in snap.get("open_orders", []) if o.get("symbol")}
    carry = {}  # buy orders still open (e.g. morning order seen by the afternoon run): keep tracking them
    for t, pend in state.get("pending", {}).items():  # credit fills from last run's buys
        filled = min(max(0, actual.get(t, 0) - int(pend["pre_units"])), int(pend["units"]))
        ledger[t] = ledger.get(t, 0) + filled
        if t in open_now and int(pend["units"]) - filled > 0:
            carry[t] = {"units": int(pend["units"]) - filled, "pre_units": actual.get(t, 0)}
    ledger = {t: min(u, actual.get(t, 0)) for t, u in ledger.items()}  # sells/fills reconcile
    for t in ADOPT:  # hand these manual holdings to the bot (sell rules apply)
        if actual.get(t, 0) > 0:
            ledger[t] = actual[t]
    ledger = {t: u for t, u in ledger.items() if u > 0 and t not in PROTECTED and t != FUND_TICKER and t != PARK_TICKER}
    print("account holdings:", actual, "| bot manages:", ledger)
    held = ledger
    tick = sorted(set(universe()) | set(held) | {XIU} | ({FUND_TICKER} if FUND_TICKER else set()) | ({PARK_TICKER} if PARK_TICKER else set()))
    C, V = prices(tick)
    today_d = dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date()
    if stale(C.index[-1].date(), today_d):
        raise SystemExit(f"STALE DATA: newest close is {C.index[-1].date()}, today {today_d}. No trading.")
    alerts = []  # sent to the phone at high priority by report.py
    if PROFIT_ON and MODE != "index":
        C, V, no_price = retry_missing(C, V, [t for t in held if t != XIU])
        if no_price:
            alerts.append(f"No price for {', '.join(sorted(no_price))} after retries: sell rules could not be checked")
    last = C.index[-1]
    close = C.iloc[-1]
    sma = C.rolling(200).mean().iloc[-1]
    xiu_ok = bool(close[XIU] > sma[XIU])
    r12 = C.iloc[-1] / C.iloc[-253] - 1
    dv = (C * V).rolling(20).median().iloc[-1]
    hist = C.notna().sum()
    elig = close.between(1, 100) & (dv >= 300_000) & (hist >= 253)
    elig[XIU] = False
    if FUND_TICKER in elig.index:
        elig[FUND_TICKER] = False
    if PARK_TICKER in elig.index:
        elig[PARK_TICKER] = False
    elig[elig.index.isin(PROTECTED)] = False  # protected tickers are never ranked or bought
    r = r12[elig].dropna()
    top10, top40 = r.quantile(0.9), r.quantile(0.6)
    ranked = r[(r >= top10) & (close[r.index] > sma[r.index])].sort_values(ascending=False)
    if CALM:
        n0 = len(ranked); ranked = calm_filter(C, ranked)
        print(f"calm filter on: {n0} -> {len(ranked)} buy candidates")

    mom_held = {t: u for t, u in held.items() if t != XIU}
    value = {t: u * float(close.get(t, np.nan)) for t, u in held.items()}
    held_val = sum(v for v in value.values() if v == v)
    # open orders from an earlier run today: never place a second order for the same stock
    open_syms = {from_broker(o.get("symbol")) for o in snap.get("open_orders", []) if o.get("symbol")}
    cash_avail = float(snap.get("buying_power_cad") or snap["cash_cad"]) if open_syms else float(snap["cash_cad"])
    if BUDGET > 0:
        cash_avail = max(0.0, min(cash_avail, BUDGET - held_val))
    # Money in open BUY orders has left buying power but is not a position yet. Count it at the last close,
    # otherwise an unfilled buy looks like a loss and trips a false LOSS HALT (RRSP, 30 Nov 2026: $108 vs $350).
    open_buy_val = 0.0
    for o in snap.get("open_orders", []):
        if str(o.get("action", "")).upper().startswith("BUY"):
            px = float(close.get(from_broker(o.get("symbol")), np.nan))
            if px == px:
                open_buy_val += float(o.get("units") or 0) * px
    equity = held_val + cash_avail + open_buy_val
    order_cap = max(MAX_ORDER, MAX_ORDER_PCT * equity)

    orders, notes, sells = [], [], set()
    guard = market_guard()
    eq_hist = {d: v for d, v in state.get("equity_hist", {}).items()
               if (today_d - dt.date.fromisoformat(d)).days <= 10}
    # Loss-halt equity must include VEQT (park/fund ETF): parking cash in VEQT or selling VEQT for cash
    # is a transfer, not a gain or loss. Without this, every VEQT park looked like a drop in the account.
    halt_equity = equity
    for t in {PARK_TICKER, FUND_TICKER} - {"", None}:
        px = float(close.get(t, np.nan))
        if actual.get(t, 0) > 0 and px == px:
            halt_equity += actual[t] * px
    halted, eq_peak = loss_halt(eq_hist, halt_equity, today_d)
    if halted:
        guard.append(f"LOSS HALT: account ${halt_equity:,.0f} is {(1-halt_equity/eq_peak)*100:.0f}% below its 7-day high ${eq_peak:,.0f}")
    eq_hist[today_d.isoformat()] = round(halt_equity, 2)
    if guard:
        notes.append("GUARD MODE: " + "; ".join(guard) + " -> no new buys, no VEQT selling (sell rules still active)")
    if open_syms:
        notes.append(f"Open orders already waiting: {sorted(open_syms)} (no duplicates placed)")
    # highest close since tracking began (recent closes included so missed run days still count)
    old_peaks = state.get("peaks", {})
    peaks = {}
    for t in mom_held:
        recent = C[t].iloc[-5:].dropna() if t in C else pd.Series(dtype=float)
        cands_ = [float(x) for x in recent] if t in old_peaks else ([float(close[t])] if t in close and np.isfinite(close[t]) else [])
        if t in old_peaks: cands_.append(float(old_peaks[t]))
        if cands_: peaks[t] = round(max(cands_), 4)
    blocks = {t: v for t, v in state.get("rebuy_blocks", {}).items()}
    today_s = dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date()
    month_now = last.strftime("%Y-%m")
    review = MODE != "slow" or (state.get("last_review_month") != month_now
                                and (not REVIEW_MONTHS or last.month in REVIEW_MONTHS))
    entry = {t: state.get("entry", {}).get(t, today_s.isoformat()) for t in mom_held}
    # average buy prices: from the broker, saved in state (used by the profit exit and shown in the report)
    costs, avg_cost = {}, {}
    for t, u in (mom_held.items() if MODE != "index" else []):
        saved = state.get("avg_cost", {}).get(t)
        costs[t], bad = buy_price(t, broker_cost.get(t), actual.get(t, 0), saved, C, entry[t])
        if costs[t]:
            avg_cost[t] = {"cost": round(costs[t], 4), "units": actual.get(t, 0)}
        else:
            if saved: avg_cost[t] = saved
            if PROFIT_ON: alerts.append(f"{t}: profit exit skipped, {bad}")
    profit_blocks = dict(state.get("profit_blocks", {}))  # sold at a profit: never bought back
    if MODE == "slow":
        notes.append("Slow mode: " + (("QUARTERLY" if REVIEW_MONTHS else "MONTHLY") + " REVIEW today" if review else "no review today (only the 28% emergency sell" + (" and the profit exit)" if PROFIT_ON else ")")))
    # 1) sell rules for momentum holdings
    for t, u in (mom_held.items() if MODE != "index" else []):
        c, s, rr = close.get(t), sma.get(t), r12.get(t)
        if c is None or not np.isfinite(c):
            notes.append(f"{t}: no price data, left alone"); continue
        why = []
        trail_hit = profit_hit = False
        if PROFIT_ON and costs.get(t) and c >= costs[t] * (1 + PROFIT_PCT / 100):
            why.append(f"profit exit: close {c:.2f} is {(c / costs[t] - 1) * 100:.0f}% above buy price {costs[t]:.2f}"); profit_hit = True
        if TRAIL_PCT > 0 and t in peaks and c <= peaks[t] * (1 - TRAIL_PCT / 100):
            why.append(f"close {c:.2f} is {TRAIL_PCT:.0f}%+ below its high {peaks[t]:.2f}"); trail_hit = True
        if np.isfinite(s) and c < s: why.append(f"close {c:.2f} < 200d {s:.2f}")
        if np.isfinite(rr) and rr < top40: why.append(f"12m {rr*100:.0f}% < top-40% cut {top40*100:.0f}%")
        if MODE == "slow" and why and not (trail_hit or profit_hit):
            held_days = (today_s - dt.date.fromisoformat(entry[t])).days
            if not review or held_days < MIN_HOLD_DAYS:
                notes.append(f"{t}: sell signal ({'; '.join(why)}) waits: " +
                             ("held only %d days" % held_days if review else "not a review day"))
                why = []
        if why and t in open_syms:
            notes.append(f"{t}: sell signal but an order is already open"); continue
        if why:
            sells.add(t)
            if trail_hit and REBUY_DROP > 0:
                blocks[t] = round(float(c), 4)  # re-buy only once it's REBUY_DROP% below this
            if profit_hit:
                profit_blocks[t] = {"date": today_s.isoformat(), "close": round(float(c), 4)}
            orders.append({"action": "SELL", "ticker": t, "broker_symbol": to_broker(t), "units": u,
                           "limit": round(c * SELL_LIMIT_DN, 2), "reason": "; ".join(why)})

    # 2) monthly split
    month = last.strftime("%Y-%m")
    rebalance = state.get("last_rebalance_month") != month
    share = state.get("mom_share", 0.5)
    if rebalance:
        picks = list(ranked.index[:MAX_SLOTS])
        rets = C[picks].pct_change().iloc[-60:].mean(axis=1) if picks else pd.Series(dtype=float)
        xr = C[XIU].pct_change().iloc[-60:]
        if len(picks) and rets.std() > 0:
            share = float(min(1.0, xr.std() / rets.std()))
        if INDEX_LEG:
            notes.append(f"Monthly split {month}: momentum share {share*100:.0f}%")
    if not INDEX_LEG:  # momentum only: all of the bot's money (its holdings + free cash) goes to momentum
        share = 1.0
    mom_budget = share * equity
    xiu_target = (1 - share) * equity

    # 3) XIU leg: full rebalance (buy or sell) at month start; on other days only top up
    #    with spare cash when XIU is $100+ under target (e.g. after a mid-month deposit)
    if INDEX_LEG and (rebalance or (xiu_target - value.get(XIU, 0.0) >= 100 and cash_avail >= 100)):
        xiu_val = value.get(XIU, 0.0)
        diff = xiu_target - xiu_val
        px = float(close[XIU])
        if abs(diff) >= 100:
            u = int(abs(diff) // px)
            act = "BUY" if diff > 0 else "SELL"
            if act == "SELL" and not rebalance:
                u = 0
            if act == "BUY":
                lim0 = round(px * BUY_LIMIT_UP, 2)
                u = min(u, int(cash_avail // lim0), int(order_cap // lim0))  # cash and per-order cap
            if u > 0:
                orders.append({"action": act, "ticker": XIU, "broker_symbol": to_broker(XIU), "units": u,
                               "limit": round(px * (BUY_LIMIT_UP if act == "BUY" else SELL_LIMIT_DN), 2),
                               "reason": f"monthly split: XIU target ${xiu_target:,.0f}"})

    # 4) momentum buys
    keep = [t for t in mom_held if t not in sells]
    if MODE == "index":
        notes.append(f"Index mode (FHSA): no stock trading; new cash goes into {PARK_TICKER}")
    elif guard:
        pass
    elif MODE == "slow" and not review and cash_avail < DEPOSIT_BUY_CAD:
        notes.append("Slow mode: buys wait for the " + ("quarterly" if REVIEW_MONTHS else "monthly") + " review or a deposit")
    elif not xiu_ok:
        notes.append("XIU below its 200-day: no new momentum buys")
    elif mom_budget < MIN_MOM:
        notes.append(f"Momentum budget ${mom_budget:,.0f} < ${MIN_MOM:,.0f}: no new momentum buys (small-account rule)")
    else:
        slots = int(min(MAX_SLOTS, max(MIN_SLOTS, mom_budget // SLOT_DOLLARS)))
        per = mom_budget / slots
        cash = cash_avail
        cash -= sum(o["units"] * o["limit"] for o in orders if o["action"] == "BUY")
        free = MAX_SLOTS - len(keep)  # keep buying the next-ranked stocks until free cash is used (max 20 stocks)
        for t in ranked.index:
            if free <= 0: break
            if t in keep or t in sells or t in EXCLUDE or t in open_syms or t in profit_blocks: continue
            if t in blocks:
                if float(close[t]) > blocks[t] * (1 - REBUY_DROP / 100):
                    continue  # sold by the 28% rule; wait for a further dip before buying back
                del blocks[t]
            if actual.get(t, 0) > 0:  # already held manually in this account: don't double up
                notes.append(f"{t}: skipped, already held outside the bot"); continue
            px = float(close[t]); lim = round(px * BUY_LIMIT_UP, 2)
            if len(orders) >= MAX_ORDERS - 1: notes.append("order limit per run reached"); break
            if lim > cash or lim > order_cap:  # can't afford one share: try the next-ranked stock
                continue
            u = max(1, int(min(per, cash, order_cap) // lim))
            orders.append({"action": "BUY", "ticker": t, "broker_symbol": to_broker(t), "units": u, "limit": lim,
                           "reason": f"rank {list(ranked.index).index(t)+1}, 12m {r12[t]*100:.0f}%, sell line {sma[t]:.2f}"})
            cash -= u * lim; free -= 1

        # 5) not enough cash for the remaining picks: sell VEQT to raise it (buys happen next run)
        funded = float(state.get("funded_cad", 0.0))
        want = [t for t in ranked.index if t not in keep and t not in sells and t not in EXCLUDE and t not in profit_blocks
                and t not in open_syms and actual.get(t, 0) == 0
                and t not in {o["ticker"] for o in orders}][:max(0, free)]
        fpx = float(close.get(FUND_TICKER, np.nan)) if FUND_TICKER else float("nan")
        f_units = actual.get(FUND_TICKER, 0)
        if FUND_TICKER and FUND_MAX > 0 and want and f_units > 0 and np.isfinite(fpx) \
                and FUND_TICKER not in open_syms and not open_syms \
                and state.get("fund_date") != dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date().isoformat():
            need = min(len(want), 5) * SLOT_DOLLARS - max(cash, 0)
            room = min(FUND_MAX - funded, f_units * fpx - FUND_KEEP, order_cap)
            raise_amt = min(need, room)
            u = int(math.ceil(raise_amt / (fpx * SELL_LIMIT_DN))) if raise_amt > 0 else 0
            u = min(u, f_units, int(max(0, f_units * fpx - FUND_KEEP) // fpx))
            if u > 0:
                orders.append({"action": "SELL", "ticker": FUND_TICKER, "broker_symbol": to_broker(FUND_TICKER),
                               "units": u, "limit": round(fpx * SELL_LIMIT_DN, 2),
                               "reason": f"raise cash for {len(want)} unaffordable pick(s) ({', '.join(want[:5])}); "
                                         f"VEQT used so far ${funded:,.0f} of ${FUND_MAX:,.0f}"})
                notes.append(f"Selling {u} {FUND_TICKER} to fund buys; picks get bought on the next run")
            elif FUND_MAX - funded <= 0:
                notes.append(f"VEQT funding cap ${FUND_MAX:,.0f} used up")

    # 6) park leftover cash in the long-term ETF (never sold by the bot's momentum rules)
    left = cash_avail - sum(o["units"] * o["limit"] for o in orders if o["action"] == "BUY") - PARK_KEEP
    ppx = float(close.get(PARK_TICKER, np.nan)) if PARK_TICKER else float("nan")
    if PARK_TICKER and left >= PARK_MIN and np.isfinite(ppx) and PARK_TICKER not in open_syms \
            and not any(o["ticker"] == PARK_TICKER for o in orders) and PARK_TICKER not in PROTECTED:
        plim = round(ppx * BUY_LIMIT_UP, 2)
        pu = int(min(left, order_cap) // plim)
        if pu > 0:
            orders.append({"action": "BUY", "ticker": PARK_TICKER, "broker_symbol": to_broker(PARK_TICKER), "units": pu,
                           "limit": plim, "reason": f"park idle cash ${left:,.0f} long-term (no momentum slot/pick for it)"})
            notes.append(f"Parking ${pu * plim:,.0f} of idle cash in {PARK_TICKER}")

    watch = [{"ticker": t, "close": round(float(close[t]), 2), "sell_line": round(float(sma[t]), 2),
              "pct_above": round((float(close[t]) / float(sma[t]) - 1) * 100, 1), "r12_pct": round(float(r12[t]) * 100)}
             for t in mom_held if t in close and np.isfinite(close[t])]
    for w in watch:
        if w["ticker"] in peaks:
            w["high"] = round(peaks[w["ticker"]], 2); w["trail_line"] = round(peaks[w["ticker"]] * (1 - TRAIL_PCT / 100), 2)
        if costs.get(w["ticker"]):
            b = costs[w["ticker"]]
            w["buy"] = round(b, 2); w["gain_pct"] = round((float(close[w["ticker"]]) / b - 1) * 100, 1)
            w["profit_line"] = round(b * (1 + PROFIT_PCT / 100), 2)
    fund_sold = sum(o["units"] * o["limit"] for o in orders if o["ticker"] == FUND_TICKER)
    idle = max(0.0, cash_avail - sum(o["units"] * o["limit"] for o in orders if o["action"] == "BUY"))
    plan = {"guard": guard, "alerts": alerts, "profit_exit": PROFIT_PCT if PROFIT_ON else 0, "idle_cash": round(idle, 2), "run_slot": RUN_SLOT, "signal_date": str(last.date()), "equity_cad": round(equity, 2), "cash_cad": snap["cash_cad"],
            "xiu_ok": xiu_ok, "mom_share": round(share, 3), "top40_cut_pct": round(float(top40) * 100, 1),
            "orders": orders, "holdings": watch, "notes": notes,
            "budget_cad": BUDGET, "order_cap": round(order_cap, 2), "bot_ledger": ledger,
            "new_state": {"last_rebalance_month": month if rebalance else state.get("last_rebalance_month"),
                          "mom_share": share, "ledger": ledger,
                          "last_run_date": dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date().isoformat(),
                          "run_slots": {"date": dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date().isoformat(),
                                        "slots": sorted(set((state.get("run_slots", {}).get("slots", [])
                                                             if state.get("run_slots", {}).get("date") == dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date().isoformat() else []) + [RUN_SLOT]))},
                          "fund_date": (dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date().isoformat() if fund_sold > 0 else state.get("fund_date")),
                          # keep peak + entry for sells too: if the sell does not fill (limit gapped past),
                          # the stock stays in the ledger and must keep its old high, so the 28% sell retries
                          # next run instead of restarting as a "new" holding. Sold stocks drop out on their own
                          # (peaks/entry are only built for tickers still in the ledger).
                          "peaks": dict(peaks),
                          "rebuy_blocks": blocks,
                          "profit_blocks": profit_blocks,
                          "avg_cost": avg_cost,
                          "equity_hist": eq_hist,
                          "entry": {**entry,
                                    **{o["ticker"]: today_s.isoformat() for o in orders if o["action"] == "BUY"}},
                          "last_review_month": month_now if review else state.get("last_review_month"),
                          "funded_cad": round(float(state.get("funded_cad", 0.0)) + fund_sold, 2),
                          "pending": {**carry, **{o["ticker"]: {"units": o["units"], "pre_units": actual.get(o["ticker"], 0)}
                                      for o in orders if o["action"] == "BUY"}}}}
    bad = [o for o in orders if o["ticker"] in PROTECTED or o["broker_symbol"].upper() in PROTECTED]
    if bad:
        raise SystemExit(f"refusing: protected ticker in orders {bad}")
    json.dump(plan, open(out_path, "w"), indent=2)
    print(json.dumps({k: plan[k] for k in ("signal_date", "equity_cad", "xiu_ok", "mom_share")}))
    for o in orders: print(o["action"], o["units"], o["ticker"], "@", o["limit"], "-", o["reason"])
    for n in notes: print("note:", n)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
