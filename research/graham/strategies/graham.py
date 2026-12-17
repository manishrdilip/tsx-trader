"""Original Graham methods (G01-G08, G13-G15) as screens. Thresholds marked ORIGINAL come from the
book; anything marked ADAPT is our modern adaptation and is reported separately."""
import numpy as np, pandas as pd
from strategies.common import ScreenStrategy

FIN = {"Financial Services", "Financial", "Real Estate"}


def liquid(x, min_dvol=20_000):
    return x[(x.dvol20 >= min_dvol) & (x.price >= 0.2)]


# ---------------- G01 Net-net (ORIGINAL: buy <= 2/3 NCAV; Graham-Newman exit at NCAV or ~2y) ------
def g01(xs, k=2 / 3, n=20):
    def pick(x):
        x = liquid(x)
        x = x[(x.ncavps > 0) & (x.price <= k * x.ncavps) & (x.eps.notna())]
        return x.assign(r=x.price / x.ncavps).sort_values("r")
    def ex(row, p):
        return row.price >= row.ncavps if np.isfinite(row.ncavps) and row.ncavps > 0 else False
    return ScreenStrategy(xs, f"G01_NCAV_{int(round(k*100))}", pick, ex, "M", 730, n)


def g01_safer(xs, k=2 / 3, n=20):
    """ADAPT: net-net + positive earnings + no heavy dilution (bankruptcy/cash-burn proxy)."""
    def pick(x):
        x = liquid(x)
        x = x[(x.ncavps > 0) & (x.price <= k * x.ncavps) & (x.eps > 0) & ((x.shares / x.sh_lag3).fillna(1) < 1.15)]
        return x.assign(r=x.price / x.ncavps).sort_values("r")
    return ScreenStrategy(xs, f"G01b_NCAV_profitable_{int(round(k*100))}", pick,
                          lambda r, p: r.price >= r.ncavps, "M", 730, n)


# ---------------- G02 Defensive investor (Ch 14) ----------------
def size_floor(d_year, base=100e6, base_year=1972, infl=0.04):
    return base * (1 + infl) ** (d_year - base_year)   # ORIGINAL $100M sales (1972 $), inflation-scaled


def g02(xs, strict=True, n=20):
    def pick(x):
        x = liquid(x, 100_000)
        x = x[~x.sector.isin(FIN)]
        yr = x.period.dt.year.max() if len(x) else 2000
        big = x.rev >= size_floor(yr)
        fin = (x.cr >= 2) & (x.ltd <= x.nca)
        if strict:
            stab = x.pos10 >= 10
            div = x.div_years >= 20
            growth = x.eps3 >= x.eps3_lag9 * (4 / 3)
            val = (x.pe3 <= 15) & (x.pe3 > 0) & ((x.pb <= 1.5) | (x.pe3 * x.pb <= 22.5))
        else:  # ADAPT: 5-yr histories (data starts 1990), same valuation caps
            stab = x.pos5 >= 5
            div = x.div_years >= 5
            growth = x.eps3 >= x.eps_lag4.where(x.eps_lag4 > 0) * 1.0
            val = (x.pe3 > 0) & (x.pe3 * x.pb <= 22.5)
        c = x[big & fin & stab & div & growth & val]
        return c.assign(s=c.pe3 * c.pb).sort_values("s")
    return ScreenStrategy(xs, "G02_defensive_" + ("strict" if strict else "relaxed"), pick, None, "A", 10**6, n, keep=False)


# ---------------- G03 Enterprising (Ch 15 criteria) ----------------
def g03(xs, n=20, max_pe=9):
    """ORIGINAL Ch15 list: CR>=1.5; debt <= 110% of net current assets; no deficit in 5 yrs; some
    current dividend; last EPS > EPS of ~5 yrs earlier; price < 120% net tangible assets; P/E <= 9."""
    def pick(x):
        x = liquid(x)
        x = x[~x.sector.isin(FIN)]
        c = x[(x.cr >= 1.5) & (x.ltd <= 1.1 * x.nca) & (x.pos5 >= 5) & (x.div_years >= 1)
              & (x.eps > x.eps_lag4) & (x.price < 1.2 * x.tbvps) & (x.pe1 > 0) & (x.pe1 <= max_pe)]
        return c.sort_values("pe1")
    return ScreenStrategy(xs, f"G03_enterprising_pe{max_pe}", pick, None, "A", 10**6, n, keep=False)


# ---------------- G04 Graham Number ----------------
def g04(xs, mos=0.25, n=20):
    def pick(x):
        x = liquid(x)
        gn = np.sqrt(22.5 * x.eps3_now.clip(lower=0) * x.bvps.clip(lower=0))
        x = x.assign(gn=gn)
        c = x[(x.eps3_now > 0) & (x.bvps > 0) & (x.price <= (1 - mos) * x.gn)]
        return c.assign(r=c.price / c.gn).sort_values("r")
    def ex(row, p):
        gn = np.sqrt(22.5 * max(row.eps3_now, 0) * max(row.bvps, 0))
        return gn <= 0 or row.price >= gn
    return ScreenStrategy(xs, f"G04_grahamnum_mos{int(mos*100)}", pick, ex, "M", 730, n)


# ---------------- G05 growth formula V = EPS(8.5 + 2g) ----------------
def g05(xs, scen=1.0, mos=0.3, n=20):
    """g = trailing 6-yr EPS CAGR (known at the time) x scenario, capped 0..15%. Graham's own caveats
    apply (ch 11 footnotes): formula overstates value for high g."""
    def pick(x):
        x = liquid(x)
        base = x.eps_lag6.where(x.eps_lag6 > 0)
        g = ((x.eps.where(x.eps > 0) / base) ** (1 / 6) - 1).clip(0, 0.15) * 100 * scen
        v = x.eps7_now.clip(lower=0) * (8.5 + 2 * g)
        x = x.assign(v=v)
        c = x[(x.v > 0) & (x.price <= (1 - mos) * x.v) & (x.pos5 >= 5)]
        return c.assign(r=c.price / c.v).sort_values("r")
    def ex(row, p):
        return False
    return ScreenStrategy(xs, f"G05_growthval_s{scen}_mos{int(mos*100)}", pick, None, "Q", 10**6, n, keep=False)


# ---------------- G06 Margin of safety composite (ADAPT) ----------------
def g06(xs, n=20):
    def pick(x):
        x = liquid(x)
        x = x[~x.sector.isin(FIN)]
        ey = x.eps7_now / x.price; ty = x.tbvps / x.price; ny = x.ncavps / x.price
        fy = (x.fcf / x.sh_now) / x.price
        c = x[(ey > 0) & (ty > 0) & (fy > 0) & (x.cr >= 1.5)].copy()
        sc = sum(v.reindex(c.index).rank(pct=True) for v in (ey, ty, ny, fy))
        c["s"] = sc
        return c[c.s.rank(pct=True) >= 0.8].sort_values("s", ascending=False)
    return ScreenStrategy(xs, "G06_mos_composite", pick, None, "Q", 10**6, n, keep=False)


# ---------------- G07 Unpopular large companies (Ch 7, Dow low-P/E method) ----------------
def g07(xs, big=30, n=10):
    def pick(x):
        x = liquid(x, 500_000)
        top = x.dropna(subset=["mcap"]).nlargest(big, "mcap")
        c = top[top.pe1 > 0]
        return c.sort_values("pe1")
    return ScreenStrategy(xs, f"G07_lowPE_large_{n}of{big}", pick, None, "A", 10**6, n, keep=False)


# ---------------- G08 Bargain secondary companies (ADAPT of Ch 7) ----------------
def g08(xs, n=20):
    def pick(x):
        x = liquid(x)
        x = x[~x.sector.isin(FIN)]
        x = x.dropna(subset=["mcap"])
        sec = x[x.mcap < x.mcap.quantile(0.7)]
        mpe = x.pe1[x.pe1 > 0].median()
        c = sec[(sec.pe1 > 0) & (sec.pe1 <= mpe * 2 / 3) & (sec.price <= sec.tbvps) & (sec.cr >= 1.5) & (sec.pos5 >= 5)]
        return c.sort_values("pe1")
    return ScreenStrategy(xs, "G08_bargain_secondary", pick, None, "Q", 10**6, n, keep=False)


# ---------------- G13 Dividend & earnings quality (ADAPT of Ch 12/19) ----------------
def g13(xs, n=20):
    def pick(x):
        x = liquid(x, 100_000)
        pay = x.divpaid / (x.eps * x.shares)
        c = x[(x.pos5 >= 5) & (x.divpaid > 0) & (pay <= 0.6) & (x.divpaid <= x.fcf)
              & (x.accruals < 0.05) & ((x.shares / x.sh_lag3).fillna(1) < 1.06) & (x.pe3 > 0) & (x.pe3 <= 20)]
        y = c.divpaid / c.mcap
        return c.assign(y=y).sort_values("y", ascending=False)
    return ScreenStrategy(xs, "G13_div_quality", pick, None, "A", 10**6, n, keep=False)


# ---------------- G15 Superinvestor-style (ADAPT; Appendix 1) ----------------
def g15_schloss(xs, n=20):
    def pick(x):
        x = liquid(x)
        c = x[(x.pb > 0) & (x.pb < 1.0) & (x.ltd < 0.5 * x.equity) & (x.pos5 >= 4)]
        return c.sort_values("pb")
    return ScreenStrategy(xs, "G15_schloss_lowPB", pick, lambda r, p: r.pb >= 1.5, "Q", 1095, n)


def g15_buffett(xs, n=15):
    def pick(x):
        x = liquid(x, 200_000)
        c = x[(x.roe5min >= 0.15) & (x.ltd < 2 * x.fcf.clip(lower=0) + 1) & (x.pe3 > 0) & (x.pe3 <= 20)]
        return c.sort_values("pe3")
    return ScreenStrategy(xs, "G15_quality_fairprice", pick, None, "A", 10**6, n, keep=False)


def all_originals(xs):
    S = [g01(xs, k) for k in (0.4, 0.5, 0.6, 2 / 3, 0.75, 0.9)]
    S += [g01_safer(xs, 2 / 3)]
    S += [g02(xs, True), g02(xs, False)]
    S += [g03(xs, max_pe=p) for p in (7, 9, 12)]
    S += [g04(xs, m) for m in (0.1, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6)]
    S += [g05(xs, s) for s in (0.5, 1.0, 1.5)]
    S += [g06(xs), g07(xs), g07(xs, 30, 5), g08(xs), g13(xs), g15_schloss(xs), g15_buffett(xs)]
    return S
