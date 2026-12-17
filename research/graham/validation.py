"""Statistical checks: chronological splits, block bootstrap vs VMM, random-entry controls,
deflated Sharpe ratio (Bailey & Lopez de Prado 2014), PBO via CSCV (Bailey et al. 2015)."""
import itertools, math
import numpy as np, pandas as pd
from scipy.stats import norm

TRAIN_END, VAL_END = "2012-12-31", "2018-12-31"   # TEST = 2019-01-01 .. end, never used for choosing
SEED = 20261216


def seg_stats(r):
    r = r.dropna()
    if len(r) < 60: return {}
    yrs = len(r) / 252
    tw = float((1 + r).prod())
    e = (1 + r).cumprod(); mdd = float((e / e.cummax() - 1).min())
    sd = r.std() * np.sqrt(252)
    return {"cagr": round(tw ** (1 / yrs) - 1, 4), "sharpe": round(r.mean() * 252 / sd, 3) if sd > 0 else np.nan,
            "mdd": round(mdd, 4), "profit_on_5000": round(5000 * (tw - 1), 0)}


def splits(r):
    return {"train": seg_stats(r[:TRAIN_END]), "validation": seg_stats(r[TRAIN_END:VAL_END][1:]),
            "test": seg_stats(r[VAL_END:][1:])}


def block_bootstrap_p(diff, n=2000, block=21, seed=SEED):
    """P(mean daily excess <= 0) under stationary block bootstrap."""
    x = diff.dropna().values
    if len(x) < 252: return np.nan
    rng = np.random.default_rng(seed); T = len(x); means = np.empty(n)
    for k in range(n):
        idx = []
        while len(idx) < T:
            s = rng.integers(0, T); L = rng.geometric(1 / block)
            idx.extend(((s + np.arange(L)) % T).tolist())
        means[k] = x[idx[:T]].mean()
    return float((means <= 0).mean())


def deflated_sharpe(r, n_trials, sr_var):
    r = r.dropna(); T = len(r)
    if T < 252 or n_trials < 1: return np.nan
    sr = r.mean() / r.std()
    g3 = float(((r - r.mean()) ** 3).mean() / r.std() ** 3); g4 = float(((r - r.mean()) ** 4).mean() / r.std() ** 4)
    emc = 0.5772156649
    sr0 = math.sqrt(max(sr_var, 1e-12)) * ((1 - emc) * norm.ppf(1 - 1 / n_trials) + emc * norm.ppf(1 - 1 / (n_trials * math.e)))
    z = (sr - sr0) * math.sqrt(T - 1) / math.sqrt(max(1 - g3 * sr + (g4 - 1) / 4 * sr ** 2, 1e-12))
    return float(norm.cdf(z))


def pbo(R, S=10):
    """R: DataFrame daily returns, columns = strategy configs. Probability of backtest overfitting."""
    R = R.dropna(how="all").fillna(0)
    if R.shape[1] < 4 or len(R) < S * 60: return np.nan
    blocks = np.array_split(np.arange(len(R)), S)
    logits = []
    for comb in itertools.combinations(range(S), S // 2):
        tr = np.concatenate([blocks[i] for i in comb]); te = np.concatenate([blocks[i] for i in range(S) if i not in comb])
        sr_tr = R.iloc[tr].mean() / R.iloc[tr].std().replace(0, np.nan)
        sr_te = R.iloc[te].mean() / R.iloc[te].std().replace(0, np.nan)
        best = sr_tr.idxmax()
        w = sr_te.rank(pct=True)[best]
        w = min(max(w, 1e-6), 1 - 1e-6)
        logits.append(math.log(w / (1 - w)))
    return float((np.array(logits) <= 0).mean())
