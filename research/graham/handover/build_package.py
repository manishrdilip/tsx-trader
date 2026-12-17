"""Build the research handover package (runs in GitHub Actions).

Two outputs in $OUT (default /tmp/handover):
  handover_public.zip   - code, configs, results, logs, schema, manifest. No licensed EODHD data.
  handover_licensed.7z  - AES-256 encrypted (password = secret HANDOVER_ZIP_PASSWORD) with the
                          EODHD-derived datasets. Skipped entirely if the password is not set.
The API key is read from env only and is never written to any file."""
import hashlib, io, json, os, shutil, subprocess, sys, time, zipfile
from concurrent.futures import ThreadPoolExecutor
import numpy as np, pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__)); G = os.path.dirname(HERE)
sys.path.insert(0, G)
OUT = os.environ.get("OUT", "/tmp/handover"); LIC = f"{OUT}/licensed"; PUB = f"{OUT}/public"
DC = os.path.join(G, "data_cache")
LOG = []


def log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"; print(line, flush=True); LOG.append(line)


def eod_get(path, params):
    import eodhd
    return eodhd.get(path, params, cache=False)


# ---------------- 1. full re-download (all OHLCV columns, splits, divs, raw fundamentals) ----------
def full_symbol(sym):
    out = {"sym": sym}
    st, p = eod_get(f"eod/{sym}", {"from": "1990-01-01"})
    out["eod"] = p if st == 200 and isinstance(p, list) else []
    out["eod_status"] = st
    st, s = eod_get(f"splits/{sym}", {"from": "1990-01-01"})
    out["splits"] = s if st == 200 and isinstance(s, list) else []
    st, d = eod_get(f"div/{sym}", {"from": "1990-01-01"})
    out["divs"] = d if st == 200 and isinstance(d, list) else []
    st, f = eod_get(f"fundamentals/{sym}", {})
    out["fund"] = f if st == 200 and isinstance(f, dict) else None
    out["fund_status"] = st
    return out


def statements_long(sym, f):
    rows = []
    fin = (f or {}).get("Financials") or {}
    for stmt in ("Balance_Sheet", "Income_Statement", "Cash_Flow"):
        for freq in ("yearly", "quarterly"):
            for per, vals in ((fin.get(stmt) or {}).get(freq) or {}).items():
                if not isinstance(vals, dict): continue
                for k, v in vals.items():
                    if k in ("date",): continue
                    rows.append((sym, stmt, freq, per, vals.get("filing_date"), vals.get("currency_symbol"), k,
                                 None if v is None else str(v)))
    return rows


def download_market(mkt):
    u = pd.read_parquet(f"{DC}/universe_{mkt}.parquet")   # same universe the backtests used
    suf = (lambda r: f"{r.code}.{'V' if r.exch in ('V', 'TSXV') else 'TO'}") if mkt == "CA" else (lambda r: f"{r.code}.US")
    syms = [suf(r) for r in u.itertuples()]
    log(f"{mkt}: re-downloading {len(syms)} symbols (full OHLCV, splits, dividends, raw fundamentals)")
    os.makedirs(f"{LIC}/raw/{mkt}", exist_ok=True)
    P, S, D, ST, META, STAT = [], [], [], [], [], []
    zf = zipfile.ZipFile(f"{LIC}/raw/{mkt}/fundamentals_raw_json_{mkt}.zip", "w", zipfile.ZIP_DEFLATED)
    t0 = time.time()
    with ThreadPoolExecutor(8) as ex:
        for n, o in enumerate(ex.map(full_symbol, syms)):
            s = o["sym"]
            if o["eod"]:
                df = pd.DataFrame(o["eod"]); df.insert(0, "sym", s); P.append(df)
            for r in o["splits"]: S.append({"sym": s, **r})
            for r in o["divs"]: D.append({"sym": s, **r})
            if o["fund"] is not None:
                zf.writestr(f"{s}.json", json.dumps(o["fund"]))
                ST += statements_long(s, o["fund"])
                g = o["fund"].get("General") or {}
                META.append({"sym": s, **{k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in g.items()}})
            STAT.append({"sym": s, "eod_status": o["eod_status"], "eod_rows": len(o["eod"]), "fund_status": o["fund_status"],
                         "n_splits": len(o["splits"]), "n_divs": len(o["divs"])})
            if n % 500 == 0: log(f"  {mkt} {n}/{len(syms)} {time.time()-t0:.0f}s")
    zf.close()
    w = lambda df, name: df.to_parquet(f"{LIC}/raw/{mkt}/{name}_{mkt}.parquet", compression="zstd", index=False)
    w(pd.concat(P, ignore_index=True), "ohlcv_raw")
    w(pd.DataFrame(S), "splits"); w(pd.DataFrame(D).astype(str), "dividends")
    w(pd.DataFrame(ST, columns=["sym", "statement", "freq", "period", "filing_date", "currency", "field", "value"]), "fundamentals_long")
    w(pd.DataFrame(META).astype(str), "company_metadata")
    w(pd.DataFrame(STAT), "download_status")
    # full exchange symbol lists incl delisted, every field
    for ex_ in (["TO", "V"] if mkt == "CA" else ["US"]):
        for dl in ("0", "1"):
            st, d = eod_get(f"exchange-symbol-list/{ex_}", {"delisted": dl})
            if st == 200 and isinstance(d, list):
                pd.DataFrame(d).astype(str).assign(delisted_list=dl).to_parquet(
                    f"{LIC}/raw/{mkt}/symbols_{ex_}_{'delisted' if dl=='1' else 'active'}.parquet", compression="zstd", index=False)
    u.to_parquet(f"{LIC}/raw/{mkt}/universe_used_in_backtests_{mkt}.parquet", index=False)


# ---------------- 2. data exactly as the backtests used it + cleaned panels ----------------
def backtest_inputs():
    os.makedirs(f"{LIC}/as_used_by_backtests", exist_ok=True)
    for f in sorted(os.listdir(DC)):
        if f.endswith(".parquet"):
            shutil.copy(f"{DC}/{f}", f"{LIC}/as_used_by_backtests/{f}")
    from panel import Panel
    for mkt in ("CA", "US"):
        if not os.path.exists(f"{DC}/prices_{mkt}.parquet"): continue
        log(f"{mkt}: building cleaned panels with current panel.py")
        p = Panel(mkt)
        d = f"{LIC}/cleaned/{mkt}"; os.makedirs(d, exist_ok=True)
        for a in ("close", "adj", "adj_open", "dvol20"):
            getattr(p, a).astype("float32").to_parquet(f"{d}/{a}_wide_{mkt}.parquet", compression="zstd")
        p.fund.to_parquet(f"{d}/fundamentals_pit_annual_{mkt}.parquet", compression="zstd")
        json.dump(p.audit, open(f"{d}/clean_audit_{mkt}.json", "w"), indent=1)


# ---------------- 3. public part: code, results, docs ----------------
def public_part():
    os.makedirs(PUB, exist_ok=True)
    root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, cwd=G).stdout.strip()
    sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=G).stdout.strip()
    subprocess.run(["git", "archive", "--format=zip", "-o", f"{PUB}/source_research_graham_{sha[:10]}.zip", "HEAD",
                    "research/graham", ".github/workflows/graham_research.yml", ".github/workflows/graham_handover.yml",
                    "vmm_bot/plan.py"], cwd=root, check=True)
    shutil.copytree(f"{G}/results", f"{PUB}/results", dirs_exist_ok=True)
    for f in os.listdir(G):
        if f.endswith(".md"): shutil.copy(f"{G}/{f}", f"{PUB}/{f}")
    for f in ("SCHEMA.md", "HANDOVER.md", "KNOWN_ISSUES.md"):
        if os.path.exists(f"{HERE}/{f}"): shutil.copy(f"{HERE}/{f}", f"{PUB}/{f}")
    json.dump({"commit": sha, "built_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, open(f"{PUB}/COMMIT.json", "w"))


# ---------------- 4. manifest: rows, date ranges, missing values, sha256 ----------------
def sha256(fp):
    h = hashlib.sha256()
    with open(fp, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()


def manifest(base):
    rows = []
    for dp, _, fs in os.walk(base):
        for f in sorted(fs):
            fp = os.path.join(dp, f); r = {"file": os.path.relpath(fp, base), "bytes": os.path.getsize(fp), "sha256": sha256(fp)}
            if f.endswith(".parquet"):
                try:
                    df = pd.read_parquet(fp)
                    r["rows"], r["cols"] = len(df), df.shape[1]
                    r["missing_cells"] = int(df.isna().sum().sum())
                    dc = next((c for c in ("date", "period") if c in df.columns), None)
                    if dc: dd = pd.to_datetime(df[dc], errors="coerce"); r["date_min"], r["date_max"] = str(dd.min())[:10], str(dd.max())[:10]
                    elif isinstance(df.index, pd.DatetimeIndex) and len(df): r["date_min"], r["date_max"] = str(df.index.min())[:10], str(df.index.max())[:10]
                    if "sym" in df.columns: r["symbols"] = int(df.sym.nunique())
                    r["missing_by_column"] = {c: int(v) for c, v in df.isna().sum().items() if v}  if df.shape[1] <= 60 else "wide table"
                except Exception as e:
                    r["error"] = repr(e)
            rows.append(r)
    json.dump(rows, open(f"{base}/MANIFEST.json", "w"), indent=1, default=str)
    pd.DataFrame([{k: v for k, v in r.items() if k != "missing_by_column"} for r in rows]).to_csv(f"{base}/MANIFEST.csv", index=False)


def main():
    os.makedirs(LIC, exist_ok=True); os.makedirs(PUB, exist_ok=True)
    have_key = bool(os.environ.get("EODHD_API_KEY")); pw = os.environ.get("HANDOVER_ZIP_PASSWORD", "")
    public_part()
    if pw:
        if have_key and os.environ.get("SKIP_REDOWNLOAD") != "1":
            for m in ("CA", "US"):
                try: download_market(m)
                except Exception as e: log(f"{m} download FAILED: {e!r}")
        backtest_inputs()
        for f in os.listdir(DC):
            if f.startswith("bench_"):
                os.makedirs(f"{LIC}/benchmarks", exist_ok=True); shutil.copy(f"{DC}/{f}", f"{LIC}/benchmarks/{f}")
        open(f"{LIC}/acquisition_and_cleaning_log.txt", "w").write("\n".join(LOG) + "\n")
        manifest(LIC)
        shutil.copy(f"{LIC}/MANIFEST.csv", f"{PUB}/MANIFEST_licensed_data.csv")
        subprocess.run(["7z", "a", "-t7z", "-mhe=on", "-mx=5", f"-p{pw}", f"{OUT}/handover_licensed.7z", f"{LIC}/*"],
                       check=True, stdout=subprocess.DEVNULL)
        log("licensed archive built (AES-256, encrypted file names)")
    else:
        log("HANDOVER_ZIP_PASSWORD not set -> licensed EODHD data NOT packaged (repo is public).")
    open(f"{PUB}/build_log.txt", "w").write("\n".join(LOG) + "\n")
    manifest(PUB)
    shutil.make_archive(f"{OUT}/handover_public", "zip", PUB)
    log("done")


if __name__ == "__main__":
    main()
