"""
Edge Finder v1 — find setups that make money after costs (long only).

Idea: every trading day, for every stock, compute features known BEFORE entry
(using only data up to yesterday's close, plus today's open gap). A "setup" is
one condition or a pair of conditions. For each setup we simulate:

  enter at today's OPEN -> exit at +target (win) / -stop (loss) / time exit
  hold = 1 day (intraday) or 5 days (short swing)

Daily bars can't tell whether high or low came first, so if BOTH target and
stop are touched on the same bar we assume the STOP hit first (pessimistic).

Costs (round trip, % of price): TSX large caps 0.10%, US large caps 0.10%
(assumes a USD account; with CAD->USD conversion add ~3% and almost nothing
short-term survives).

Walk-forward honesty:
  TRAIN  <= 2022   pick setups here only
  VALID  2023-2024 must stay profitable
  TEST   2025-2026 never used for selection; this is the real score

Run:  python lab/edge_finder.py            (downloads via yfinance)
      python lab/edge_finder.py --synthetic (code check with random data)
"""
import argparse, itertools, json, os, sys, time
import numpy as np
import pandas as pd

OUT = os.path.join(os.path.dirname(__file__), "..", "results", "edge_finder")

TSX = """RY TD BMO BNS CM NA ENB TRP CNQ SU CVE IMO TOU ARX CP CNR SHOP CSU BN BAM
MFC SLF GWO IFC POW FFH TRI ATD L MRU DOL WN QSR ABX AEM FNV WPM K NTR TECK-B
FM CCO BCE T RCI-B FTS EMA H AQN WCN GFL TIH CAE BB OTEX GIB-A DSG SAP WSP STN
CCL-B MG CTC-A PPL KEY IPL CU XIU XIC ZEB XEG XFN XGD ZSP HXT""".split()
US = """AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO JPM V MA UNH XOM LLY JNJ PG HD COST
ABBV MRK PEP KO WMT BAC CVX ORCL CRM AMD NFLX ADBE INTC CSCO QCOM TXN DIS MCD
NKE BA CAT GS SPY QQQ IWM DIA XLF XLE XLK""".split()

TARGETS = [0.001, 0.0025, 0.005, 0.01, 0.02, 0.03, 0.05]
STOPS = [0.005, 0.01, 0.02, 0.03, 0.05]
HOLDS = [1, 5]
COST = 0.0010
MIN_TRADES_TRAIN = 150
MIN_TRADES_VALID = 30


# ---------------------------------------------------------------- data
def download(tickers, start="2010-01-01"):
    import yfinance as yf
    frames = {}
    for i in range(0, len(tickers), 25):
        chunk = tickers[i:i + 25]
        for attempt in range(3):
            try:
                df = yf.download(chunk, start=start, auto_adjust=True,
                                 group_by="ticker", progress=False, threads=True)
                break
            except Exception as e:  # noqa
                print("retry", e); time.sleep(10)
        for t in chunk:
            try:
                d = df[t].dropna() if len(chunk) > 1 else df.dropna()
                if len(d) > 500:
                    frames[t] = d[["Open", "High", "Low", "Close", "Volume"]]
            except Exception:
                pass
        time.sleep(2)
    print(f"downloaded {len(frames)}/{len(tickers)}")
    return frames


def synthetic(tickers, n=4000):
    rng = np.random.default_rng(0)
    idx = pd.bdate_range("2010-01-01", periods=n)
    out = {}
    for t in tickers:
        r = rng.normal(0.0003, 0.015, n)
        c = 100 * np.exp(np.cumsum(r))
        o = c * np.exp(rng.normal(0, 0.004, n))
        h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.006, n)))
        l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.006, n)))
        out[t] = pd.DataFrame({"Open": o, "High": h, "Low": l, "Close": c,
                               "Volume": rng.integers(1e5, 1e6, n)}, index=idx)
    return out


# ------------------------------------------------------------ features
def rsi(c, n):
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def features(d, mkt_ret1, vix):
    """All columns are known at today's open (yesterday's data + today's gap)."""
    c, h, l, o, v = d.Close, d.High, d.Low, d.Open, d.Volume
    f = pd.DataFrame(index=d.index)
    pc = c.shift(1)
    rng_ = (h - l).replace(0, np.nan)
    f["ret1"] = (c / c.shift(1) - 1).shift(1)
    f["ret5"] = (c / c.shift(5) - 1).shift(1)
    f["ret20"] = (c / c.shift(20) - 1).shift(1)
    f["clv"] = ((c - l) / rng_).shift(1)              # 0 = closed at low (fade)
    f["sma20"] = (c / c.rolling(20).mean() - 1).shift(1)
    f["sma50"] = (c / c.rolling(50).mean() - 1).shift(1)
    f["sma200"] = (c / c.rolling(200).mean() - 1).shift(1)
    f["rsi2"] = rsi(c, 2).shift(1)
    f["rsi14"] = rsi(c, 14).shift(1)
    f["vol_ratio"] = (v / v.rolling(20).mean()).shift(1)
    atr = (h - l).rolling(14).mean() / c
    f["atr"] = atr.shift(1)
    f["gap"] = o / pc - 1
    f["mkt_ret1"] = mkt_ret1.reindex(d.index).shift(1)
    f["vix"] = vix.reindex(d.index).ffill().shift(1)
    f["dow"] = d.index.dayofweek
    f["month_end"] = (d.index.to_series().dt.month !=
                      d.index.to_series().shift(-1).dt.month).astype(int).values
    return f


CONDITIONS = {
    "fade_close (closed near low)":     lambda f: f.clv < 0.2,
    "strong_close (closed near high)":  lambda f: f.clv > 0.8,
    "down_day_1pct":                    lambda f: f.ret1 < -0.01,
    "up_day_1pct":                      lambda f: f.ret1 > 0.01,
    "down_3_of_5 (ret5<-3%)":           lambda f: f.ret5 < -0.03,
    "up_strong_5d (ret5>+3%)":          lambda f: f.ret5 > 0.03,
    "rsi2_oversold (<10)":              lambda f: f.rsi2 < 10,
    "rsi2_overbought (>90)":            lambda f: f.rsi2 > 90,
    "above_sma200":                     lambda f: f.sma200 > 0,
    "below_sma200":                     lambda f: f.sma200 < 0,
    "above_sma50":                      lambda f: f.sma50 > 0,
    "stretched_below_sma20 (<-5%)":     lambda f: f.sma20 < -0.05,
    "momentum_20d (>+5%)":              lambda f: f.ret20 > 0.05,
    "gap_down (<-0.5%)":                lambda f: f.gap < -0.005,
    "gap_up (>+0.5%)":                  lambda f: f.gap > 0.005,
    "flat_open (|gap|<0.2%)":           lambda f: f.gap.abs() < 0.002,
    "volume_spike (>2x)":               lambda f: f.vol_ratio > 2,
    "market_down_yday (<-1%)":          lambda f: f.mkt_ret1 < -0.01,
    "market_up_yday (>+1%)":            lambda f: f.mkt_ret1 > 0.01,
    "vix_high (>25)":                   lambda f: f.vix > 25,
    "vix_low (<15)":                    lambda f: f.vix < 15,
    "monday":                           lambda f: f.dow == 0,
    "friday":                           lambda f: f.dow == 4,
    "month_end":                        lambda f: f.month_end == 1,
    "high_volatility (atr>3%)":         lambda f: f.atr > 0.03,
}


# ------------------------------------------------------------ outcomes
def outcomes(d, hold, target, stop):
    """Return per-entry-day % result (before costs) entering at open."""
    o = d.Open.values; h = d.High.values; l = d.Low.values; c = d.Close.values
    n = len(o)
    res = np.full(n, np.nan)
    # vectorised walk over the hold window
    done = np.zeros(n, bool)
    tgt = o * (1 + target); stp = o * (1 - stop)
    for k in range(hold):
        hk = np.roll(h, -k); lk = np.roll(l, -k)
        valid = np.arange(n) + k < n
        hit_s = (lk <= stp) & ~done & valid
        hit_t = (hk >= tgt) & ~done & valid & ~hit_s        # stop first if both
        res[hit_s] = -stop
        res[hit_t] = target
        done |= hit_s | hit_t
    ck = np.roll(c, -(hold - 1))
    last = ~done & (np.arange(n) + hold - 1 < n)
    res[last] = ck[last] / o[last] - 1
    return res


# ------------------------------------------------------------- engine
def build_panel(frames, mkt, vix):
    mret = mkt.Close.pct_change()
    rows = []
    for t, d in frames.items():
        f = features(d, mret, vix)
        f["ticker"] = t
        for hold in HOLDS:
            for tg in TARGETS:
                for st in STOPS:
                    f[f"r_{hold}_{tg}_{st}"] = outcomes(d, hold, tg, st)
        rows.append(f.iloc[210:])  # warm-up for sma200
    p = pd.concat(rows)
    p["year"] = p.index.year
    p["split"] = np.where(p.year <= 2022, "train",
                          np.where(p.year <= 2024, "valid", "test"))
    return p


def evaluate(panel, market_name):
    masks = {k: fn(panel).fillna(False).values for k, fn in CONDITIONS.items()}
    keys = list(masks)
    combos = [(k,) for k in keys] + list(itertools.combinations(keys, 2))
    split = panel.split.values
    rcols = [c for c in panel.columns if c.startswith("r_")]
    R = panel[rcols].values - COST
    sp = {s: split == s for s in ("train", "valid", "test")}
    base = {s: np.nanmean(R[sp[s]], axis=0) for s in sp}   # buy-every-day
    out = []
    for combo in combos:
        m = masks[combo[0]].copy()
        for k in combo[1:]:
            m &= masks[k]
        if m[sp["train"]].sum() < MIN_TRADES_TRAIN:
            continue
        for j, col in enumerate(rcols):
            r = R[:, j]
            row = {"setup": " + ".join(combo), "rule": col}
            ok = True
            for s in ("train", "valid", "test"):
                sel = m & sp[s] & ~np.isnan(r)
                x = r[sel]
                row[f"{s}_n"] = len(x)
                row[f"{s}_avg%"] = x.mean() * 100 if len(x) else np.nan
                row[f"{s}_win%"] = (x > 0).mean() * 100 if len(x) else np.nan
                row[f"{s}_edge%"] = row[f"{s}_avg%"] - base[s][j] * 100
            out.append(row)
    df = pd.DataFrame(out)
    _, hold, tg, st = zip(*df.rule.str.split("_")) if len(df) else ([], [], [], [])
    df["hold_days"] = pd.to_numeric(pd.Series(hold, index=df.index))
    df["target%"] = pd.to_numeric(pd.Series(tg, index=df.index)) * 100
    df["stop%"] = pd.to_numeric(pd.Series(st, index=df.index)) * 100
    df["market"] = market_name
    # selection uses TRAIN + VALID only
    # must make money AND beat buying every day, in both TRAIN and VALID
    picked = df[(df["train_avg%"] > 0.05) & (df["valid_avg%"] > 0.05) &
                (df["train_edge%"] > 0.05) & (df["valid_edge%"] > 0.05) &
                (df["valid_n"] >= MIN_TRADES_VALID)]
    picked = picked.sort_values("train_edge%", ascending=False)
    # baseline: buy every day with same rules (is the setup better than random?)
    return df, picked


def baseline(panel):
    rcols = [c for c in panel.columns if c.startswith("r_")]
    b = panel.groupby("split")[rcols].mean().T - COST
    return (b * 100).round(3)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--synthetic", action="store_true")
    a = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    report = ["# Edge Finder v1 report\n",
              f"Run: {pd.Timestamp.now('UTC'):%Y-%m-%d %H:%M} UTC  "
              f"{'(SYNTHETIC DATA - code check only)' if a.synthetic else ''}\n",
              f"Long only. Entry at open. Round-trip cost {COST*100:.2f}%. "
              "If target and stop both touched on one bar, stop counts first.\n",
              "Selection used TRAIN (<=2022) and VALID (2023-24) only. "
              "TEST (2025-26) is the honest score.\n"]
    for name, tickers, suffix, mkt_t in (("TSX", TSX, ".TO", "XIU.TO"),
                                         ("US", US, "", "SPY")):
        syms = [t + suffix for t in tickers]
        if a.synthetic:
            frames = synthetic(syms[:12] + [mkt_t, "^VIX"])
        else:
            frames = download(sorted(set(syms + [mkt_t, "^VIX"])))
        vix = frames.pop("^VIX").Close
        mkt = frames[mkt_t]
        panel = build_panel(frames, mkt, vix)
        df, picked = evaluate(panel, name)
        df.to_csv(os.path.join(OUT, f"all_{name}.csv.gz"), index=False)
        picked.to_csv(os.path.join(OUT, f"picked_{name}.csv"), index=False)
        base = baseline(panel)
        cols = ["setup", "hold_days", "target%", "stop%",
                "train_n", "train_avg%", "valid_n", "valid_avg%",
                "test_n", "test_avg%", "test_edge%", "test_win%"]
        report.append(f"\n## {name}: {len(frames)} symbols, "
                      f"{panel.index.min():%Y-%m-%d} to {panel.index.max():%Y-%m-%d}\n")
        report.append(f"Setups passing TRAIN+VALID filter: {len(picked)}. "
                      f"Still profitable in TEST: {(picked['test_avg%'] > 0).sum()}; "
                      f"profitable AND beating baseline in TEST: "
                      f"{((picked['test_avg%'] > 0) & (picked['test_edge%'] > 0)).sum()}. "
                      f"(Tested {df.setup.nunique()} setups x {df.rule.nunique()} exit rules "
                      f"= {len(df)} combos, so some passes are luck.)\n")
        report.append("\n### Top 25 picked (ranked by TRAIN, judged by TEST)\n")
        report.append(picked[cols].head(25).round(3).to_markdown(index=False))
        report.append("\n\n### Baseline: buy every stock every day, same exits "
                      "(avg % per trade after cost)\n")
        report.append(base.sort_values("test").tail(10).to_markdown())
        report.append("\n")
    with open(os.path.join(OUT, "REPORT.md"), "w") as fh:
        fh.write("\n".join(report))
    print("done ->", OUT)


if __name__ == "__main__":
    main()
