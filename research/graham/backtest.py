"""Common portfolio engine used for EVERY strategy, including the VMM benchmark.

Rules (identical for all): start cash 5,000; whole shares; 0.5% fee per executed buy and sell;
plus slippage by liquidity; decisions use data up to the close of day t, orders fill at the OPEN of
day t+1; no negative cash; no leverage; adjusted prices (dividends counted once, via total-return
prices); a holding whose price stops for 10+ trading days is closed at last close x (1 - haircut)."""
from dataclasses import dataclass, field
import numpy as np, pandas as pd


@dataclass
class Cfg:
    capital: float = 5000.0
    fee: float = 0.005
    max_pos: int = 20
    min_dvol: float = 20_000.0        # 20-day median dollar volume needed to buy
    max_pct_dvol: float = 0.05        # position must be <= 5% of 20d median dollar volume
    min_price: float = 0.20
    delist_haircut: float = 0.30
    min_slot: float = 0.0
    contributions: dict = field(default_factory=dict)   # date -> cash added (G12)


def slippage(dv):
    if not np.isfinite(dv): return 0.01
    if dv >= 5e6: return 0.0005
    if dv >= 1e6: return 0.001
    if dv >= 2e5: return 0.0025
    return 0.006


class Strategy:
    """decide(d, held) -> ordered list of tickers wanted (best first) or None to skip.
    exit_now(d, sym, info) -> True to sell outside decision days (checked daily, optional)."""
    name = "base"
    daily_exits = False

    def decision_days(self, dates):
        return set(pd.Series(dates, index=dates).groupby([dates.year, dates.month]).max())

    def decide(self, d, held):
        raise NotImplementedError

    def exit_now(self, d, sym, info):
        return False


def run(panel, strat, cfg=None, start=None, end=None):
    cfg = cfg or Cfg()
    P, O, DV = panel.adj, panel.adj_open, panel.dvol20
    dates = P.index
    if start: dates = dates[dates >= pd.Timestamp(start)]
    if end: dates = dates[dates <= pd.Timestamp(end)]
    dset = strat.decision_days(dates)
    cash = cfg.capital
    pos = {}       # sym -> dict(sh, cost, entry_date, entry_px)
    trades, eq = [], []
    pending = None
    fees = 0.0
    last_seen = {}
    contrib = {pd.Timestamp(k): v for k, v in cfg.contributions.items()}
    invested_total = cfg.capital
    Pv, Ov, DVv = P.values, O.values, DV.values
    col = {s: j for j, s in enumerate(P.columns)}
    idx = {d: i for i, d in enumerate(P.index)}

    def sell(sym, px, d, why, slip):
        nonlocal cash, fees
        p = pos.pop(sym)
        gross = p["sh"] * px * (1 - slip)
        fee = gross * cfg.fee
        cash += gross - fee; fees += fee
        trades.append({"sym": sym, "entry": p["entry_date"], "exit": d, "ret": (gross - fee) / p["cost"] - 1,
                       "pnl": gross - fee - p["cost"], "why": why, "days": (d - p["entry_date"]).days})

    for d in dates:
        i = idx[d]
        if d in contrib:
            cash += contrib[d]; invested_total += contrib[d]
        # 1) execute yesterday's orders at today's open
        if pending is not None:
            sells, buys = pending
            for s in sells:
                if s in pos:
                    j = col[s]; px = Ov[i, j]
                    if np.isfinite(px) and px > 0:
                        sell(s, px, d, "rule", slippage(DVv[i - 1, j]))
            if buys:
                eqv = cash + sum(p["sh"] * last_seen.get(s, (0, 0))[1] for s, p in pos.items())
                free = cfg.max_pos - len(pos)
                slot = max(eqv / cfg.max_pos, cfg.min_slot)
                for s in buys:
                    if free <= 0: break
                    if s in pos or s not in col: continue
                    j = col[s]; px = Ov[i, j]; dv = DVv[i - 1, j]
                    if not (np.isfinite(px) and px > 0): continue
                    rawpx = panel.close.values[i - 1, j]
                    if not np.isfinite(dv) or dv < cfg.min_dvol or rawpx < cfg.min_price: continue
                    budget = min(slot, cash, cfg.max_pct_dvol * dv)
                    sl = slippage(dv); unit = px * (1 + sl) * (1 + cfg.fee)
                    sh = int(budget // unit)
                    if sh < 1: continue
                    cost = sh * unit
                    if cost > cash: continue
                    cash -= cost; fees += sh * px * (1 + sl) * cfg.fee; free -= 1
                    pos[s] = {"sh": sh, "cost": cost, "entry_date": d, "entry_px": px}
            pending = None
        # 2) mark to market, delisting handling
        for s in list(pos):
            j = col[s]; c = Pv[i, j]
            if np.isfinite(c):
                last_seen[s] = (i, c)
            else:
                li, lc = last_seen.get(s, (i, pos[s]["entry_px"]))
                if i - li >= 10:
                    sell(s, lc * (1 - cfg.delist_haircut) / (1 - slippage(1e9)), d, "delisted", slippage(1e9))
        mv = sum(p["sh"] * last_seen.get(s, (0, p["entry_px"]))[1] for s, p in pos.items())
        eq.append((d, cash + mv, mv, invested_total))
        if d == dates[-1]:
            break
        # 3) decide (using info up to today's close) -> orders for tomorrow's open
        sells, buys = [], []
        if strat.daily_exits:
            for s in pos:
                if strat.exit_now(d, s, pos[s]): sells.append(s)
        if d in dset:
            want = strat.decide(d, set(pos))
            if want is not None:
                wset = set(want)
                sells += [s for s in pos if s not in wset and s not in sells and not getattr(strat, "keep_until_exit", False)]
                if getattr(strat, "keep_until_exit", False):
                    sells += [s for s in pos if strat.exit_now(d, s, pos[s]) and s not in sells]
                buys = [s for s in want if s not in pos]
        if sells or buys:
            pending = (sells, buys)
    # close everything at the end for trade stats (equity already marked)
    E = pd.DataFrame(eq, columns=["date", "equity", "invested", "contributed"]).set_index("date")
    for s in list(pos):
        sell(s, last_seen[s][1], E.index[-1], "end", 0.0) if s in last_seen else None
    return E, pd.DataFrame(trades), fees


def metrics(E, T, fees, bench=None):
    e = E.equity; contrib = E.contributed
    start, final = float(contrib.iloc[0]), float(e.iloc[-1])
    net = final - float(contrib.iloc[-1])
    flows = contrib.diff().fillna(0)
    r = ((e - flows) / e.shift(1) - 1).dropna()
    yrs = max((e.index[-1] - e.index[0]).days / 365.25, 1e-9)
    tw = float((1 + r).prod())
    cagr = tw ** (1 / yrs) - 1
    dd = e / e.cummax() - 1
    mdd = float(dd.min())
    # longest recovery (days below previous peak)
    under = (dd < 0).astype(int)
    rec = int((under.groupby((under == 0).cumsum()).cumsum()).max()) if len(under) else 0
    sd = r.std() * np.sqrt(252); dn = r[r < 0].std() * np.sqrt(252)
    m = (1 + r).groupby([r.index.year, r.index.month]).prod() - 1
    y = (1 + r).groupby(r.index.year).prod() - 1
    out = {"start_capital": start, "contributed": float(contrib.iloc[-1]), "final_capital": round(final, 2),
           "net_profit": round(net, 2), "total_return_twr": round(tw - 1, 4), "cagr": round(cagr, 4),
           "max_drawdown": round(mdd, 4), "longest_underwater_days": rec,
           "sharpe": round(r.mean() * 252 / sd, 3) if sd > 0 else np.nan,
           "sortino": round(r.mean() * 252 / dn, 3) if dn > 0 else np.nan,
           "calmar": round(cagr / abs(mdd), 3) if mdd < 0 else np.nan,
           "worst_month": round(float(m.min()), 4) if len(m) else np.nan,
           "worst_year": round(float(y.min()), 4) if len(y) else np.nan,
           "capital_utilization": round(float((E.invested / e).mean()), 3),
           "transaction_costs": round(fees, 2), "years": round(yrs, 2),
           "profit_per_trading_day": round(net / max(len(e), 1), 2)}
    if len(T):
        w, l = T[T.pnl > 0], T[T.pnl <= 0]
        streak = mx = 0
        for v in T.sort_values("exit").pnl:
            streak = streak + 1 if v <= 0 else 0; mx = max(mx, streak)
        out.update({"trades": len(T), "win_rate": round(len(w) / len(T), 3),
                    "avg_win": round(w.ret.mean(), 4) if len(w) else 0, "avg_loss": round(l.ret.mean(), 4) if len(l) else 0,
                    "profit_factor": round(w.pnl.sum() / -l.pnl.sum(), 3) if l.pnl.sum() < 0 else np.inf,
                    "expectancy_per_trade": round(T.pnl.mean(), 2), "avg_hold_days": round(T.days.mean(), 1),
                    "worst_trade": round(T.ret.min(), 4), "max_consec_losses": mx,
                    "delisted_exits": int((T.why == "delisted").sum())})
    else:
        out.update({"trades": 0})
    out["annual_returns"] = {int(k): round(float(v), 4) for k, v in y.items()}
    return out, r
