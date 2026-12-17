"""Turn the raw EODHD downloads into point-in-time panels.

Point-in-time rule: an annual statement becomes usable on its EODHD `filing_date`; when that is
missing or earlier than period end + 30 days, we use period end + 120 days (conservative).
Values are EODHD's latest (possibly restated) numbers -> restatement bias is disclosed, not removed.
Valuation uses RAW prices and statement share counts, corrected for later splits (detected from the
raw/adjusted price ratio). Returns use ADJUSTED prices (total return, dividends included once)."""
import os
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DC = os.environ.get("GRAHAM_DATA", os.path.join(HERE, "data_cache"))
LISTING_CUR = {"CA": "CAD", "US": "USD"}


class Panel:
    def __init__(self, mkt, min_date="1995-01-01"):
        self.mkt = mkt
        p = pd.read_parquet(f"{DC}/prices_{mkt}.parquet")
        p["date"] = pd.to_datetime(p["date"])
        p = p[p.date >= min_date]
        for c in ("open", "close", "adjusted_close", "volume"):
            p[c] = pd.to_numeric(p[c], errors="coerce")
        p = p[(p.close > 0) & (p.adjusted_close > 0)]
        f = (p.adjusted_close / p.close)
        p["adj_open"] = p.open.where(p.open > 0, p.close) * f
        self.close = p.pivot_table(index="date", columns="sym", values="close")
        self.adj = p.pivot_table(index="date", columns="sym", values="adjusted_close")
        self.adj_open = p.pivot_table(index="date", columns="sym", values="adj_open").reindex_like(self.adj)
        dv = (p.close * p.volume)
        self.dvol = p.assign(dv=dv).pivot_table(index="date", columns="sym", values="dv").reindex_like(self.adj)
        self.dvol20 = self.dvol.rolling(20, min_periods=10).median()
        # keep only dates where a decent share of the market traded (drops holiday noise rows)
        cnt = self.adj.notna().sum(1)
        keep = (cnt >= cnt.rolling(60, min_periods=1).median() * 0.5) & (cnt > 0)
        for a in ("close", "adj", "adj_open", "dvol", "dvol20"):
            setattr(self, a, getattr(self, a).loc[keep])
        self._clean()
        self.dates = self.adj.index
        self.last_date = self.adj.apply(lambda s: s.last_valid_index())
        # split index g: raw/adj ratio changes by split ratios only (|jump| > 30%)
        ratio = (self.close / self.adj).ffill()
        r = (ratio / ratio.shift(1))
        r = r.where((r > 1.3) | (r < 1 / 1.3), 1.0).fillna(1.0)
        self.g = r.cumprod()
        self.fund = self._fund()
        self.divyears = self._divs()
        meta = f"{DC}/meta_{mkt}.parquet"
        self.sector = pd.read_parquet(meta).set_index("sym")["sector"] if os.path.exists(meta) else pd.Series(dtype=object)

    def _clean(self):
        """Remove bad ticks (found in audit: e.g. RHC.V +167,900% in 3 days). A day is bad when the
        adjusted price jumps >150% or falls >60% and is back within 50% of the prior level inside 5 days
        (a spike), or jumps >300% in one day (adjustment error) -> that symbol is cut from that day on."""
        A = self.adj
        r = A / A.ffill().shift(1) - 1
        prev = A.ffill().shift(1)
        fwd_min = A[::-1].rolling(5, min_periods=1).min()[::-1].shift(-1)
        fwd_max = A[::-1].rolling(5, min_periods=1).max()[::-1].shift(-1)
        spike_up = (r > 1.5) & (fwd_min < prev * 1.5)
        spike_dn = (r < -0.6) & (fwd_max > prev * 0.5)
        bad = spike_up | spike_dn
        cut = (r > 3.0) & ~spike_up
        cutmask = cut.cumsum() > 0
        self.audit = {"spike_days": int(bad.values.sum()), "symbols_cut_after_jump": int(cut.any().sum()),
                      "cut_symbols": list(cut.columns[cut.any()])[:200]}
        m = bad | cutmask
        for a in ("close", "adj", "adj_open", "dvol", "dvol20"):
            setattr(self, a, getattr(self, a).mask(m))

    # ---------- fundamentals ----------
    def _fund(self):
        f = pd.read_parquet(f"{DC}/fund_{self.mkt}.parquet")
        f = f[f.freq == "y"].copy()
        f["period"] = pd.to_datetime(f.period, errors="coerce")
        f["filing_date"] = pd.to_datetime(f.filing_date, errors="coerce")
        f = f.dropna(subset=["period"])
        lag = f.period + pd.Timedelta(days=120)
        ok = f.filing_date.notna() & (f.filing_date >= f.period + pd.Timedelta(days=30)) & (f.filing_date <= f.period + pd.Timedelta(days=400))
        f["avail"] = f.filing_date.where(ok, lag)
        cur = LISTING_CUR[self.mkt]
        f["cur_ok"] = f.cur.fillna(cur).str.upper().eq(cur)
        f = f.sort_values(["sym", "period"]).drop_duplicates(["sym", "period"], keep="last")
        ni = f.netIncomeApplicableToCommonShares.fillna(f.netIncome)
        sh = f.commonStockSharesOutstanding.where(f.commonStockSharesOutstanding > 0)
        f["shares"] = sh.groupby(f.sym).ffill()
        f["eps"] = ni / f.shares
        f["pref"] = f.preferredStockTotalEquity.fillna(0).clip(lower=0)
        f["ncav"] = f.totalCurrentAssets - f.totalLiab - f.pref
        f["nca"] = f.totalCurrentAssets - f.totalCurrentLiabilities          # net current assets (working capital)
        f["cr"] = f.totalCurrentAssets / f.totalCurrentLiabilities
        f["ltd"] = f.longTermDebt.fillna(0)
        f["equity"] = f.totalStockholderEquity - f.pref
        f["tang"] = f.equity - f.intangibleAssets.fillna(0) - f.goodWill.fillna(0)
        f["fcf"] = f.totalCashFromOperatingActivities + f.capitalExpenditures.fillna(0).where(f.capitalExpenditures.fillna(0) < 0, -f.capitalExpenditures.fillna(0))
        f["divpaid"] = -f.dividendsPaid.fillna(0).clip(upper=0)
        f["accruals"] = (ni - f.totalCashFromOperatingActivities) / f.totalAssets
        f["roe"] = ni / f.equity.where(f.equity > 0)
        g = f.groupby("sym")
        f["nyears"] = g.cumcount() + 1
        f["eps3"] = g.eps.transform(lambda s: s.rolling(3, min_periods=3).mean())
        f["eps3_lag9"] = g.eps3.shift(9)          # 3-yr avg ending 9 years earlier -> 10-year span
        f["eps_lag4"] = g.eps.shift(4)
        f["eps_lag6"] = g.eps.shift(6)
        f["pos10"] = g.eps.transform(lambda s: (s > 0).astype(float).rolling(10, min_periods=10).sum())
        f["pos5"] = g.eps.transform(lambda s: (s > 0).astype(float).rolling(5, min_periods=5).sum())
        f["eps7"] = g.eps.transform(lambda s: s.rolling(7, min_periods=7).mean())
        f["roe5min"] = g.roe.transform(lambda s: s.rolling(5, min_periods=5).min())
        f["sh_lag3"] = g.shares.shift(3)
        f["rev"] = f.totalRevenue
        f["ta"] = f.totalAssets
        f["tl"] = f.totalLiab
        f["re_proxy"] = f.totalStockholderEquity  # retained earnings not in feed -> Altman uses equity proxy
        f["ebit_"] = f.ebit.fillna(f.incomeBeforeTax)
        return f[f.cur_ok]

    def _divs(self):
        fp = f"{DC}/divs_{self.mkt}.parquet"
        if not os.path.exists(fp):
            return pd.DataFrame(columns=["sym", "year", "consec"])
        d = pd.read_parquet(fp)
        d["year"] = pd.to_datetime(d.date, errors="coerce").dt.year
        d = d[d.value > 0].groupby(["sym", "year"]).size().reset_index()[["sym", "year"]]
        out = []
        for s, grp in d.groupby("sym"):
            yrs = set(grp.year)
            lo, hi = min(yrs), max(yrs) + 2
            c = 0
            for y in range(lo, hi):
                c = c + 1 if y in yrs else 0
                out.append((s, y, c))
        return pd.DataFrame(out, columns=["sym", "year", "consec"])

    # ---------- cross-section at a decision date ----------
    def xs(self, d):
        """Everything knowable at the close of date d (one row per sym)."""
        i = self.dates.get_loc(d)
        px = self.close.iloc[i]
        alive = px.dropna().index
        fa = self.fund[self.fund.avail <= d]
        last = fa.groupby("sym").tail(1).set_index("sym")
        last = last[last.index.isin(alive)]
        last = last[(d - last.period).dt.days <= 550]      # stale statements (>18 months) dropped
        x = last.copy()
        x["price"] = px.reindex(x.index)
        gp = self.g.iloc[i].reindex(x.index)
        g_at_p = pd.Series({s: self.g[s].asof(p) if s in self.g else np.nan for s, p in x.period.items()})
        x["sh_now"] = x.shares * (g_at_p / gp)
        x["mcap"] = x.price * x.sh_now
        x["pe3"] = x.price / (x.eps3 * x.shares / x.sh_now)
        x["pe1"] = x.price / (x.eps * x.shares / x.sh_now)
        x["bvps"] = x.equity / x.sh_now
        x["tbvps"] = x.tang / x.sh_now
        x["pb"] = x.price / x.bvps
        x["ncavps"] = x.ncav / x.sh_now
        x["eps3_now"] = x.eps3 * x.shares / x.sh_now
        x["eps7_now"] = x.eps7 * x.shares / x.sh_now
        dy = self.divyears[self.divyears.year == d.year - 1].set_index("sym").consec
        x["div_years"] = dy.reindex(x.index).fillna(0)
        x["div_ttm"] = 0.0  # filled by caller if needed
        x["dvol20"] = self.dvol20.iloc[i].reindex(x.index)
        a = self.adj
        x["mom12"] = (a.iloc[i] / a.iloc[max(0, i - 252)] - 1).reindex(x.index)
        x["sma200_ok"] = (a.iloc[i] > a.iloc[max(0, i - 199):i + 1].mean()).reindex(x.index)
        x["sector"] = self.sector.reindex(x.index)
        return x
