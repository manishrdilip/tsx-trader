"""Mega search of stock rule sets on TSX stocks incl. delisted (research only: no broker, no orders).
Random rule sets, each run 2006 to today with strict fills: signal on the close, next open, 0.5%/side + slippage for thin stocks,
sale cash usable next day, delisted: 0 if collapsed (under half its 1-year high) else 95% of the last price.
Writes only portfolio-level monthly returns and yearly drawdown inputs (no prices). Picking is done in lab/mega_pick.py by
walk-forward: choose with past years only, trade the next year."""
import os, sys, time
import numpy as np, pandas as pd, numba as nb
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import profit_exit_test as P
D = P.D
SCORES = ["r12", "r6", "r12_1", "r9", "avg3612", "r12/vol", "r6/vol", "mix/vol", "hi52", "resid", "r12*updays", "r12_1/vol"]
F = ["score", "q", "keep", "hold", "trail", "slots", "review", "near", "volf", "r1cap", "gate", "sma", "dvmin", "profit", "reblock", "invvol", "refill", "cap", "idle", "seed"]
GRID = dict(score=list(range(12)), q=[.03, .05, .1, .15, .2], keep=[.3, .4, .5, .6, .7, .85], hold=[0, 30, 91, 182, 270], trail=[0, .15, .2, .28, .35, .45],
            slots=[5, 8, 10, 15, 20, 30], review=[0, 1, 2], near=[0, .75, .85, .9, .95], volf=[0, 1, 2], r1cap=[9, .15, .3], gate=[0, 1, 2],
            sma=[0, 1, 2], dvmin=[3e5, 1e6, 3e6], profit=[0, .25, .5, 1.0], reblock=[1, 60, 100000], invvol=[0, 1], refill=[0, 1], cap=[0], idle=[0], seed=[0])
LIVE = {"TFSA live": dict(score=0, q=.1, keep=.4, hold=182, trail=.28, slots=8, review=2, near=0, volf=0, r1cap=9, gate=1, sma=1, dvmin=3e5, profit=0, reblock=100000, invvol=0, refill=1, cap=1, idle=0, seed=0),
        "RRSP live": dict(score=0, q=.1, keep=.4, hold=0, trail=.28, slots=20, review=0, near=0, volf=2, r1cap=9, gate=1, sma=1, dvmin=3e5, profit=0, reblock=100000, invvol=0, refill=1, cap=1, idle=0, seed=0)}


@nb.njit(cache=True, error_model="numpy")
def slipf(dv):
    if not np.isfinite(dv): return .01
    return .0005 if dv >= 5e6 else .001 if dv >= 1e6 else .0025 if dv >= 2e5 else .006


@nb.njit(cache=True, error_model="numpy")
def book(p, i0, O, C, C5, SMA, BAR, LB, DV, J, REC, XOK, GEX, HI, R1, VOL, VMED, CALM, ORD, NEL, PR, DAYS, MON, YM, cost, G, W):
    T, N = C.shape; sc = int(p[0]); slots = int(p[5]); rev = int(p[6]); hold = p[3]; trail = p[4]
    cash = 1.0; due = 0.0; np_ = 0; last_ym = -1; ntr = 0
    t_ = np.zeros(slots, np.int64); u = np.zeros(slots); co = np.zeros(slots); pk = np.zeros(slots); en = np.zeros(slots, np.int64); la = np.zeros(slots)
    block = np.zeros(N, np.int64); ig = int(p[18]); seed = int(p[19]); c0 = cash
    if seed > 0:
        for t in range(N):
            if ((t * 7919 + 13) * (seed * 104729 + 7)) % 1000 < 150: block[t] = 1 << 41
    for i in range(i0, T):
        s = i - 1
        if ig > 0 and i > i0: cash *= G[ig, i] / G[ig, s]; due *= G[ig, i] / G[ig, s]
        c0 = cash + due; cash += due; due = 0.0; k = 0
        while k < np_:
            t = t_[k]
            if J[i, t] or i - LB[i, t] > 20:
                cash += u[k] * la[k] * (1 - cost) * (1.0 if J[i, t] else REC[t]); block[t] = 1 << 40
                np_ -= 1; t_[k] = t_[np_]; u[k] = u[np_]; co[k] = co[np_]; pk[k] = pk[np_]; en[k] = en[np_]; la[k] = la[np_]; continue
            if np.isfinite(C5[s, t]): la[k] = C5[s, t]
            if BAR[s, t] and s >= en[k] and C[s, t] > pk[k]: pk[k] = C[s, t]
            k += 1
        eq = cash
        for k in range(np_): eq += u[k] * la[k]
        review = rev == 0 or (YM[s] != last_ym and (rev == 1 or MON[s] % 3 == 1))
        if review: last_ym = YM[s]
        soldn = 0; back = 0.0; k = 0; allout = p[10] == 2 and not GEX[s]; blockday = i
        while k < np_:
            t = t_[k]; c = C[s, t]
            if not np.isfinite(c): k += 1; continue
            tr = trail > 0 and c <= pk[k] * (1 - trail); pr = p[13] > 0 and c >= co[k] * (1 + p[13])
            weak = review and DAYS[i] - DAYS[en[k]] >= hold and ((p[11] == 1 and c < SMA[s, t]) or (p[11] == 2 and c < SMA[s, t] * .95) or PR[sc, s, t] < 1 - p[2])
            if tr or pr or weak or allout:
                if tr or pr: block[t] = i + int(p[14])
                else: block[t] = max(block[t], i + 1)
                if BAR[i, t]:
                    back += u[k] * O[i, t] * (1 - slipf(DV[s, t])) * (1 - cost); ntr += 1
                    np_ -= 1; t_[k] = t_[np_]; u[k] = u[np_]; co[k] = co[np_]; pk[k] = pk[np_]; en[k] = en[np_]; la[k] = la[np_]; continue
            k += 1
        if (review or p[16] == 1) and np_ < slots and cash > .02 * eq and (p[10] == 0 or XOK[s]):
            lim = min(int(np.ceil(p[1] * NEL[s])), ORD.shape[2])
            for z in range(lim):
                if np_ >= slots or cash <= .02 * eq: break
                t = ORD[sc, s, z]
                if t < 0: break
                if block[t] >= i or not BAR[i, t] or J[i, t]: continue
                c = C5[s, t]
                if p[11] > 0 and not c > SMA[s, t]: continue
                if p[7] > 0 and not c >= p[7] * HI[s, t]: continue
                if p[8] == 1 and not VOL[s, t] <= VMED[s]: continue
                if p[8] == 2 and not CALM[s, t]: continue
                if R1[s, t] > p[9] or not DV[s, t] >= p[12]: continue
                held = False
                for k in range(np_):
                    if t_[k] == t: held = True; break
                if held: continue
                a = O[i, t]
                if a > c * 1.05 or a < c * .85: continue
                per = eq / slots
                if p[15] == 1: per *= min(1.6, max(.5, VMED[s] / max(VOL[s, t], 1e-6)))
                if p[17] == 1: per = min(per, .10 * eq)
                pay = min(per, cash); px = a * (1 + slipf(DV[s, t])) * (1 + cost)
                t_[np_] = t; u[np_] = pay / px; co[np_] = a; pk[np_] = C[i, t]; en[np_] = i; la[np_] = C[i, t]; np_ += 1; cash -= pay; ntr += 1
        due = back
        if ig > 0: cash -= min(cash, .001 * abs(cash + due - c0))
        v = cash + due
        for k in range(np_): v += u[k] * (C[i, t_[k]] if np.isfinite(C[i, t_[k]]) else la[k])
        W[i] = v
    return ntr


@nb.njit(parallel=True, error_model="numpy")
def many(PM, i0, me, ye, O, C, C5, SMA, BAR, LB, DV, J, REC, XOK, GEX, HI, R1, VOL, VMED, CALM, ORD, NEL, PR, DAYS, MON, YM, cost, G, M, DDn, NT):
    for b in nb.prange(len(PM)):
        W = np.ones(len(C)); NT[b] = book(PM[b], i0, O, C, C5, SMA, BAR, LB, DV, J, REC, XOK, GEX, HI, R1, VOL, VMED, CALM, ORD, NEL, PR, DAYS, MON, YM, cost, G, W)
        prev = 1.0; lo = 0; mn = 1.0; j = 0
        for i in range(i0, len(C)):                       # month-end value and the lowest daily value inside each month
            mn = min(mn, W[i])
            if me[i]: M[b, j] = W[i] / prev; DDn[b, j] = mn / prev; prev = W[i]; mn = W[i]; j += 1


def prep(dev=None):
    P.load_parquet(dev) if dev else P.load_eodhd()
    idx = D["idx"]; f = lambda a: pd.DataFrame(a); C5 = f(D["C5"]); T, N = C5.shape; ret = f(D["RET"])
    with np.errstate(all="ignore"):
        r = lambda n: (C5 / C5.shift(n) - 1).values.astype(np.float32)
        r12, r6, r3, r9, r1 = r(252), r(126), r(63), r(189), r(21); v126 = ret.rolling(126, min_periods=100).std().values; v60 = ret.rolling(60, min_periods=50).std().values
        r121 = (C5.shift(21) / C5.shift(252) - 1).values; hi = C5.rolling(252, min_periods=200).max().values
        x = pd.Series(D["XR"]); m = x.rolling(252); cov = ret.mul(x, axis=0).rolling(252, min_periods=230).mean().values - ret.rolling(252, min_periods=230).mean().values * m.mean().values[:, None]
        beta = cov / m.var(ddof=0).values[:, None]; e = np.log1p(ret.clip(lower=-.95)); lx = np.log1p(x)
        res = (e.rolling(231, min_periods=200).sum().shift(21).values - beta * lx.rolling(231, min_periods=200).sum().shift(21).values[:, None]) / ret.shift(21).rolling(231, min_periods=200).std().values
        up = (ret > 0).astype(np.float32).rolling(252, min_periods=230).mean().values
        EL = D["EL"] & np.isfinite(r12) & np.isfinite(r6) & np.isfinite(v126) & np.isfinite(r121)
        rk = lambda a: f(np.where(EL, a, np.nan)).rank(axis=1, pct=True).values
        S = [r12, r6, r121, r9, (r3 + r6 + r12) / 3, r12 / v126, r6 / v126, rk(r12 / v126) + rk(r6 / v126), C5.values / hi, res, r12 * up, r121 / v126]
    NEL = EL.sum(1); L = max(20, int(np.ceil(.2 * NEL.max())) + 1); ORD = np.full((12, T, L), -1, np.int32); PR = np.zeros((12, T, N), np.float32); CALM = np.zeros((T, N), bool)
    for k, a in enumerate(S):
        a = np.where(EL, a, np.nan); held = np.where(np.isfinite(S[k]), S[k], np.nan)
        for i in range(253, T):
            z = np.flatnonzero(np.isfinite(a[i]))
            if len(z) < 10: continue
            o = z[np.argsort(-a[i, z], kind="stable")]; ORD[k, i, :min(L, len(o))] = o[:L]
            PR[k, i] = np.where(np.isfinite(held[i]), np.searchsorted(np.sort(a[i, z]), np.nan_to_num(held[i], nan=-9e9), side="right") / len(z), 0)
    calm = P.signals()[1]
    for i, c in enumerate(calm):
        if len(c): CALM[i, list(c)] = True
    vm = np.array([np.median(v60[i, EL[i]]) if EL[i].any() else np.nan for i in range(T)])
    REC = np.full(N, .95); C = D["C"]
    for t in range(N):
        b = np.flatnonzero(D["bar"][:, t])
        if len(b) and C[b[-1], t] < .5 * C[b[-252:], t].max(): REC[t] = 0
    ym = idx.year.values * 12 + idx.month.values; i0 = int(idx.searchsorted(pd.Timestamp("2006-01-01"))); me = np.r_[ym[1:] != ym[:-1], True]
    A = (D["O"], C, D["C5"], D["SMA"], D["bar"], D["LASTBAR"], D["DV"], D["JUMP"], REC, D["XOK"], D["XOK"], hi, r1, v60, vm, CALM, ORD, NEL, PR,
         idx.values.astype("datetime64[D]").astype(np.int64), idx.month.values.astype(np.int64), ym.astype(np.int64))
    return idx, i0, me, A


def sample(n, seed=1):
    g = np.random.default_rng(seed); X = np.column_stack([g.choice(np.array(GRID[c], float), n) for c in F])
    live = np.array([[LIVE[a][c] for c in F] for a in LIVE], float); return np.vstack([live, X])


def main():
    dev = sys.argv[sys.argv.index("--parquet") + 1] if "--parquet" in sys.argv else None
    n = int(os.environ.get("BOOKS", "60000")); idx, i0, me, A = prep(dev); print("prep done", flush=True)
    PM = sample(n); nm = int(me[i0:].sum()); M, DDn, NT = (np.ones((len(PM), nm)), np.ones((len(PM), nm)), np.zeros(len(PM)))
    t = time.time(); many(PM, i0, me, me, *A, .005, np.ones((1, len(idx))), M, DDn, NT); print(len(PM), "books in", round(time.time() - t), "s", flush=True)
    mi = [str(d.date())[:7] for d in idx[i0:][me[i0:]]]; et = {}
    lv = lambda s: pd.Series(s, index=idx)
    def add(k, s):
        s = lv(s).iloc[i0 - 1:]; e = s.iloc[1:][me[i0:]].values; b = np.r_[s.iloc[0], e[:-1]]; et[k] = e / b
        g = np.cumsum(np.r_[0, me[i0:][:-1]]).astype(int); et[k + "_lo"] = np.minimum(1, pd.Series(s.iloc[1:].values).groupby(g).min().values / b)
    add("XIU", D["XC"]); add("SP", D["PARK"]["TFSA"]); add("WORLD", D["PARK"]["RRSP"])
    if not dev:
        fx = P._frame("USDCAD.FOREX").close.astype(float).reindex(idx, method="ffill")
        for k, s in (("GOLD", "GLD.US"), ("QQQ", "QQQ.US"), ("IEF", "IEF.US"), ("TLT", "TLT.US"), ("EFA", "EFA.US"), ("EEM", "EEM.US"), ("SHY", "SHY.US"), ("XBB", "XBB.TO")):
            z = P._frame(s)
            if z is not None: add(k, (z.adjusted_close.astype(float).reindex(idx, method="ffill") * (fx if s.endswith("US") else 1)).bfill().values)
    y = 12
    for a, k in zip(LIVE, range(2)): c = np.cumprod(M[k]); print(a, "CAGR %.1f" % ((c[-1] ** (y / nm) - 1) * 100), "month-end DD %.1f" % ((c / np.maximum.accumulate(np.r_[1, c])[1:] - 1).min() * 100), "trades/yr %.0f" % (NT[k] / nm * 12))
    np.savez_compressed(os.environ.get("OUT", "/tmp/mega.npz"), PM=PM.astype(np.float32), M=M.astype(np.float32), LO=DDn.astype(np.float32), NT=NT.astype(np.float32), months=np.array(mi), F=np.array(F), **{"et_" + k: v for k, v in et.items()})
    print("saved", nm, "months", list(et), flush=True)


if __name__ == "__main__": main()
