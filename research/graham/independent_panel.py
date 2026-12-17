"""Session panel for the independent, offline Graham audit."""
from collections import Counter, OrderedDict
from pathlib import Path

import numpy as np
import pandas as pd

from independent_engine import Actions, Dividend, Split, Terminal

INDEX = {"CA": "XIU.TO", "US": "SPY.US"}
BOND = {"CA": "XBB.TO", "US": "IEF.US"}
FIELDS = (
    "totalCurrentAssets totalCurrentLiabilities totalLiab totalAssets longTermDebt "
    "totalStockholderEquity intangibleAssets goodWill preferredStockTotalEquity "
    "commonStockSharesOutstanding totalRevenue netIncome netIncomeApplicableToCommonShares "
    "ebit incomeBeforeTax totalCashFromOperatingActivities capitalExpenditures dividendsPaid"
).split()


def clean_bars(bars):
    """Reject inconsistent OHLC; quarantine an unverified >4x adjusted jump causally."""
    if bars.empty:
        return bars, 0, 0
    bars = bars.sort_index().copy()
    values = bars[["open", "high", "low", "close", "adjusted_close"]]
    bars[values.columns] = values.where(np.isfinite(values) & values.gt(0))
    high, low, close = bars["high"], bars["low"], bars["close"]
    bad_close = high.lt(low) | close.lt(low * .999) | close.gt(high * 1.001)
    bad_open = bars.open.lt(low * .999) | bars.open.gt(high * 1.001)
    bars.loc[bad_close, ["close", "adjusted_close", "open"]] = np.nan
    bars.loc[bad_open, "open"] = np.nan
    a = bars.adjusted_close
    jumps = a.gt(4 * a.ffill().shift())
    bars.loc[jumps.cummax(), ["close", "adjusted_close", "open"]] = np.nan
    return bars, int((bad_close | bad_open).sum()), int(jumps.any())


class Panel:
    def __init__(self, source, market, start, cutoff, us_sample=3000):
        self.mkt = market
        self.dates = source.bars(INDEX[market], start, cutoff).dropna(subset=["close"]).index
        if self.dates.empty:
            raise ValueError(f"No archived market calendar for {market}")
        currency = "CAD" if market == "CA" else "USD"
        info = {r["symbol"]: r for r in source.universe(market)
                if str(r.get("currency", "")).upper() == currency
                and str(r.get("type", "")).lower() == "common stock"}
        candidates = sorted(info)
        if market == "US" and us_sample and len(candidates) > us_sample:
            candidates = sorted(np.random.default_rng(20261216).choice(candidates, us_sample, replace=False))
        self.stock_symbols = tuple(candidates)
        syms = sorted(set(candidates) | {INDEX[market], BOND[market]})
        self.security_meta = {s: info[s] for s in candidates}
        self.delisted_symbols = {s for s in candidates if info[s].get("delisted")}
        self.sector = {}
        audit = Counter(sampled_common_symbols=len(candidates), sampled_delisted=len(self.delisted_symbols))
        split_events, divid_events, terminal_events, fundamentals = [], [], [], []
        self.splits_by_symbol, self.div_history = {}, {}
        matrices = {col: np.full((len(self.dates), len(syms)), np.nan, dtype=np.float32)
                    for col in ("raw_open", "raw_close", "adj", "dvol20")}
        for col, sym in enumerate(syms):
            if col % 1000 == 0:
                print(f"{market} input validation {col}/{len(syms)} symbols", flush=True)
            bars, bad, jump = clean_bars(source.bars(sym, start, cutoff))
            audit.update(ohlc_invalid_bars=bad, causal_jump_quarantine_symbols=jump)
            if bars.empty:
                continue
            audit.update(symbols_with_prices=1, delisted_with_prices=int(sym in self.delisted_symbols))
            audit["missing_valid_opens"] += int((bars.close.notna() & bars.open.isna()).sum())
            audit["price_bars"] += int(bars.close.notna().sum())
            acts = source.actions(sym)
            for action_type in ("splits", "dividends"):
                status = str(acts.get("coverage", {}).get(action_type, {}).get("status", "missing"))
                audit[f"{action_type}_coverage_{status}"] += 1
            timeline, valid_divs = [], []
            for row in acts.get("splits", []):
                date, ratio = pd.Timestamp(row["date"]), float(row["ratio"])
                if not np.isfinite(ratio) or ratio <= 0:
                    continue
                timeline.append((date, ratio))
                if self.dates[0] <= date <= self.dates[-1]:
                    split_events.append(Split(date, sym, ratio))
                    audit["replayed_split_events"] += 1
            self.splits_by_symbol[sym] = sorted(timeline)
            for row in acts.get("dividends", []):
                date = pd.Timestamp(row["date"])
                amount = row.get("amount")
                row_currency = str(row.get("currency") or "").upper()
                if amount is None or not np.isfinite(amount) or amount <= 0 or row_currency not in ("", currency):
                    audit["dividends_missing_amount_or_mismatched_currency"] += 1
                    continue
                valid_divs.append((date, float(amount)))
                if self.dates[0] <= date <= self.dates[-1]:
                    pay = row.get("payment_date")
                    if pay is not None and pd.Timestamp(pay) < date:
                        pay = None
                    divid_events.append(Dividend(date, sym, f"{sym}:{date.date()}:{len(divid_events)}", float(amount), pay))
                    audit["replayed_dividend_ex_events"] += 1
                    audit["dividends_without_payment_dates"] += int(not pay)
            self.div_history[sym] = sorted(valid_divs)
            b = bars.reindex(self.dates)
            matrices["raw_open"][:, col] = b.open
            matrices["raw_close"][:, col] = b.close
            matrices["adj"][:, col] = b.adjusted_close
            # EODHD stores volume in post-split share units. Undo its unit
            # conversion before multiplying by raw as-traded OHLC.
            scale = np.ones(len(b))
            for split_date, ratio in timeline:
                scale[self.dates < split_date] *= ratio
            volume = b.volume.where(b.volume.gt(0)) / scale
            matrices["dvol20"][:, col] = (b.close * volume).rolling(20, min_periods=10).median()
            records = source.fundamentals(sym) if sym in info else []
            annual = [r for r in records if r.get("freq") == "y"]
            fundamentals.extend(annual)
            audit["symbols_with_annual_fundamentals"] += int(bool(annual))
            audit["delisted_with_annual_fundamentals"] += int(bool(annual) and sym in self.delisted_symbols)
            if annual:
                self.sector[sym] = annual[-1].get("sector")
        for name, matrix in matrices.items():
            setattr(self, name, pd.DataFrame(matrix, index=self.dates, columns=syms, copy=False))
        self.close = self.raw_close
        if market == "US":
            fx = source.fx(self.dates)
            self.fx_open = fx
            self.fx_close = fx
            audit["fx_days_missing_prior_rate"] = int(self.fx_open.isna().sum())
        # Only evidence-backed cash events are supplied here. Any documented
        # cessation without a price is represented with an unknown amount.
        if hasattr(source, "settlements"):
            terminal_symbols = set(syms)
            for row in source.settlements(market):
                if row["symbol"] not in terminal_symbols or not row["date"]:
                    continue
                cash = row.get("cash")
                if row.get("successor") or row.get("status") not in {"confirmed", "resolved", "verified"}:
                    cash = None
                terminal_events.append(Terminal(row.get("credit_date") or row["date"], row["symbol"], cash, row.get("source") or "local issuer evidence"))
        self.actions = Actions(tuple(split_events), tuple(divid_events), tuple(terminal_events))
        audit["dated_terminal_events"] = len(terminal_events)
        self.fund = self._fund(fundamentals, currency)
        audit["annual_vendor_statement_rows"] = len(fundamentals)
        audit["annual_rows_with_usable_dated_currency_and_shares"] = len(self.fund)
        audit["symbols_with_usable_filing_dates"] = self.fund.sym.nunique()
        audit["delisted_with_usable_filing_dates"] = self.fund[self.fund.sym.isin(self.delisted_symbols)].sym.nunique()
        self.audit = dict(audit)
        self.dated_fundamentals_are_true_vintages = False

    def _fund(self, records, currency):
        f = pd.DataFrame(records).reindex(columns=["sym", "period", "filing_date", "cur", *FIELDS])
        for col in ("period", "filing_date"):
            f[col] = pd.to_datetime(f[col], errors="coerce")
        for col in FIELDS:
            f[col] = pd.to_numeric(f[col], errors="coerce")
        f = f[
            f.cur.astype(str).str.upper().eq(currency) & f.period.notna()
            & f.filing_date.ge(f.period) & f.filing_date.le(f.period + pd.Timedelta(days=550))
            & f.commonStockSharesOutstanding.gt(0)
        ].sort_values(["sym", "period", "filing_date"], kind="stable").copy()
        f["eq_pref"] = f.preferredStockTotalEquity.clip(lower=0)
        f["ni"] = f.netIncomeApplicableToCommonShares.fillna(f.netIncome)
        f["eps0"] = f.ni / f.commonStockSharesOutstanding
        # Normalization only sets common units. Multipliers cancel in as-of
        # cross-sections. Listing split records between period and signal are used.
        f["period_scale"] = [self.split_scale(s, d) for s, d in zip(f.sym, f.period)]
        f["eps_unit"] = f.eps0 * f.period_scale
        f["shares_unit"] = f.commonStockSharesOutstanding / f.period_scale
        return f

    def split_scale(self, sym, d):
        return np.prod([ratio for date, ratio in self.splits_by_symbol.get(sym, ()) if date <= d])

    def xs(self, d):
        """Cross-section using rows with observed filing dates no later than d."""
        f = self.fund
        f = f[
            f.filing_date.le(d) & f.period.gt(d - pd.Timedelta(days=5500))
            & f.sym.isin(self.raw_close.loc[d].dropna().index)
        ].drop_duplicates(["sym", "period"], keep="last").copy()
        grp = f.groupby("sym", sort=False)
        f["run"] = (grp.period.diff().dt.days.between(300, 430) == False).groupby(f.sym).cumsum()
        g = f.groupby(["sym", "run"], sort=False)
        for years in (3, 7):
            f[f"eps{years}_unit"] = g.eps_unit.rolling(years).mean().droplevel([0, 1]).reindex(f.index)
        f["positive"] = f.eps_unit.gt(0).astype(float).where(f.eps_unit.notna())
        g = f.groupby(["sym", "run"], sort=False)
        for years in (5, 10):
            f[f"pos{years}"] = g.positive.rolling(years).sum().droplevel([0, 1]).reindex(f.index)
        f["eq"] = f.totalStockholderEquity - f.eq_pref.fillna(0)
        f["roe"] = f.ni / f["eq"].where(f["eq"].gt(0))
        g = f.groupby(["sym", "run"], sort=False)
        f["roe5min"] = g.roe.rolling(5).min().droplevel([0, 1]).reindex(f.index)
        f["eps3_lag9_unit"] = g.eps3_unit.shift(9)
        f["eps_lag4_unit"] = g.eps_unit.shift(4)
        f["eps_lag6_unit"] = g.eps_unit.shift(6)
        f["sh_lag3_unit"] = g.shares_unit.shift(3)
        x = f.groupby("sym", sort=False).tail(1).set_index("sym").copy()
        x = x[x.period.ge(d - pd.Timedelta(days=550))]
        scale = np.array([self.split_scale(s, d) for s in x.index])
        x["price"] = self.raw_close.loc[d].reindex(x.index)
        x["shares"] = x["sh_now"] = x.shares_unit * scale
        x["sh_lag3"] = x.sh_lag3_unit * scale
        for name in ("eps", "eps3", "eps7", "eps3_lag9", "eps_lag4", "eps_lag6"):
            x[name] = x[f"{name}_unit"] / scale
        x["eps3_now"], x["eps7_now"] = x.eps3, x.eps7
        x["mcap"] = x.price * x.sh_now
        x["equity"] = x["eq"]
        x["bvps"] = x.equity / x.sh_now
        x["tang"] = x.equity - x.intangibleAssets.fillna(0) - x.goodWill.fillna(0)
        x["tbvps"] = x.tang / x.sh_now
        x["ncav"] = x.totalCurrentAssets - x.totalLiab - x.eq_pref.fillna(0)
        x["ncavps"] = x.ncav / x.sh_now
        x["nca"] = x.totalCurrentAssets - x.totalCurrentLiabilities
        x["cr"] = x.totalCurrentAssets / x.totalCurrentLiabilities.where(x.totalCurrentLiabilities.gt(0))
        x["pe1"], x["pe3"], x["pb"] = x.price / x.eps, x.price / x.eps3, x.price / x.bvps
        x["fcf"] = x.totalCashFromOperatingActivities - x.capitalExpenditures.abs()
        x["accruals"] = (x.ni - x.totalCashFromOperatingActivities) / x.totalAssets.where(x.totalAssets.gt(0))
        x["ltd"] = x.longTermDebt
        x["divpaid"] = x.dividendsPaid.abs()
        x["rev"], x["ta"], x["tl"] = x.totalRevenue, x.totalAssets, x.totalLiab
        x["ebit_"] = x.ebit.fillna(x.incomeBeforeTax)
        x["div_years"], x["div_ttm"] = self._div_features(d, x.index, x.price)
        x["dvol20"] = self.dvol20.loc[d].reindex(x.index)
        a, i = self.adj, self.dates.get_loc(d)
        a0 = a.loc[d].reindex(x.index)
        x["mom12"] = a0 / a.iloc[i - 252].reindex(x.index) - 1 if i >= 252 else np.nan
        hist = a.iloc[max(0, i - 199):i + 1].reindex(columns=x.index)
        x["sma200_ok"] = a0.gt(hist.mean().where(hist.count().ge(200)))
        x["sector"] = pd.Series(self.sector, dtype=object).reindex(x.index)
        num = x.select_dtypes(include="number").columns
        x[num] = x[num].where(np.isfinite(x[num]))
        return x

    def _div_features(self, date, syms, prices):
        streaks, yields = [], []
        for s in syms:
            divs = [(d, amt) for d, amt in self.div_history.get(s, ()) if d <= date]
            years = {d.year for d, _ in divs}
            y = date.year - 1
            while y in years:
                y -= 1
            streaks.append(date.year - 1 - y)
            ttm = [amt * self.split_scale(s, d) / self.split_scale(s, date)
                   for d, amt in divs if d > date - pd.Timedelta(days=365)]
            yields.append(sum(ttm) if divs else np.nan)
        return pd.Series(streaks, index=syms, dtype=float), pd.Series(yields, index=syms, dtype=float) / prices


class CrossSections:
    """Bound working memory and keep reusable, licensed features on the laptop."""
    def __init__(self, panel, directory, max_cached=32):
        self.panel, self.directory, self.max_cached = panel, Path(directory), max_cached
        self.directory.mkdir(parents=True, exist_ok=True)
        self.cache = OrderedDict()

    def __call__(self, d):
        if d not in self.cache:
            path = self.directory / (d.strftime("%Y-%m-%d") + ".parquet")
            if path.exists():
                x = pd.read_parquet(path)
            else:
                x = self.panel.xs(d)
                tmp = path.with_suffix(".tmp")
                x.to_parquet(tmp, compression="zstd")
                tmp.replace(path)
            self.cache[d] = x
            if len(self.cache) > self.max_cached:
                self.cache.popitem(last=False)
        else:
            self.cache.move_to_end(d)
        return self.cache[d]
