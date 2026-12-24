"""Collect paired, sealed Kronos and momentum-only forecasts on the fixed TSX basket."""
from argparse import ArgumentParser
from contextlib import closing
from datetime import datetime, time, timedelta
from hashlib import file_digest, sha256
from pathlib import Path
from statistics import median
from tempfile import NamedTemporaryFile
import gzip
import json
import math
import sqlite3
import subprocess
import sys

import exchange_calendars as xc
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
PROTOCOL = json.loads((HERE / "protocol.json").read_text())
SEAL = sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest()
COLUMNS = ["open", "high", "low", "close", "volume"]


def render(data):
    return json.dumps(data, sort_keys=True, allow_nan=False)


def publish(path, data):
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf8", delete=False) as file:
        temp = Path(file.name)
        json.dump(data, file, indent=2, allow_nan=False)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def digest(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def archive(lab, symbols):
    root = lab / "data-vault"
    result = {}
    with closing(sqlite3.connect((root / "manifest.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        for symbol in symbols:
            stored = db.execute("select file,sha256 from files where id=? and status='saved'",
                                ("daily_TO_active/" + symbol,)).fetchone()
            if not stored:
                raise ValueError("missing_verified_archive_" + symbol)
            body = (root / stored[0]).read_bytes()
            if sha256(body).hexdigest() != stored[1]:
                raise ValueError("archive_hash_mismatch_" + symbol)
            result[symbol] = json.loads(gzip.decompress(body))["data"]
    return result


def clean(rows, dates):
    records = {row["date"]: row for row in rows if row["date"] in dates}
    if set(records) != set(dates):
        raise ValueError("missing_session_bar")
    frame = pd.DataFrame([records[date] for date in dates], columns=COLUMNS, dtype=float)
    low = frame.low
    high = frame.high
    if (not np.isfinite(frame).all().all() or (frame <= 0).any().any()
            or (low > frame[["open", "close"]].min(axis=1)).any()
            or (high < frame[["open", "close"]].max(axis=1)).any()
            or not frame.close.pct_change().dropna().between(-0.45, 0.75).all()):
        raise ValueError("invalid_bar_or_unresolved_price_discontinuity")
    return frame


def fetch(feed, route, start, end):
    status, _, data, error, receipt = feed.call(route, {"from": start, "to": end})
    if status != 200 or not isinstance(data, list):
        raise ValueError(f"feed_{route}_{status}_{error}")
    return data, receipt


def rank(scores):
    return {symbol: i for i, symbol in enumerate(sorted(scores, key=lambda s: (-scores[s], s)))}


def fit_snapshot(feed, home, data, history, future, deadline, smoke):
    import torch

    source = home / "upstream"
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if revision != PROTOCOL["model_repository_commit"] or subprocess.check_output(
            ["git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"], text=True).strip():
        raise ValueError("upstream_checkout_changed")
    sys.path.insert(0, str(source))
    from model import Kronos, KronosPredictor, KronosTokenizer

    snapshots = {}
    frames = {}
    private_inputs = {}
    for symbol, saved in data.items():
        new = []
        if not smoke:
            new, receipt = fetch(feed, "eod/" + symbol, history[0], history[-1])
            if receipt >= deadline or not any(bar["date"] == history[-1] for bar in new):
                raise ValueError("missing_or_late_origin_bar_" + symbol)
        combined = {bar["date"]: bar for bar in saved + new if history[0] <= bar["date"] <= history[-1]}
        frames[symbol] = clean(list(combined.values()), history)
        snapshots[symbol] = sha256(render(combined).encode()).hexdigest()
        private_inputs[symbol] = {"bars": combined, "eod_receipt_utc": receipt.isoformat() if not smoke else None}
    local_model = home / "Kronos-small"
    local_tokenizer = home / "Kronos-Tokenizer-base"
    weights = {p.parent.name + "/" + p.name: digest(p)
               for directory in (local_model, local_tokenizer)
               for p in (directory / "config.json", directory / "model.safetensors")}
    if weights != json.loads((HERE / "MODEL_LOCK.json").read_text(encoding="utf-8-sig")):
        raise ValueError("frozen_weights_changed")
    device = "cuda:0" if torch.cuda.is_available() else "cpu"
    torch.set_num_threads(2)
    torch.manual_seed(20261223 + int(history[-1].replace("-", "")))
    start = feed.now()
    tokenizer = KronosTokenizer.from_pretrained(str(local_tokenizer), local_files_only=True).eval()
    model = Kronos.from_pretrained(str(local_model), local_files_only=True).eval()
    predictor = KronosPredictor(model, tokenizer, device=device, max_context=PROTOCOL["context_sessions"])
    symbols = list(frames)
    with torch.inference_mode():
        predicted = predictor.predict_batch(list(frames.values()), [pd.Series(pd.to_datetime(history))] * len(symbols),
            [pd.Series(pd.to_datetime(future))] * len(symbols), len(future), T=PROTOCOL["temperature"],
            top_p=PROTOCOL["top_p"], sample_count=PROTOCOL["paths"], verbose=False)
    stop = feed.now()
    if not smoke and stop >= deadline:
        raise ValueError("prediction_finished_after_deadline")
    momentum = {symbol: float(frame.close.iloc[-1] / frame.close.iloc[-1 - PROTOCOL["lookback_sessions"]] - 1)
                for symbol, frame in frames.items()}
    forecast = {symbol: float(path.open.iloc[-1] / path.open.iloc[0] - 1)
                for symbol, path in zip(symbols, predicted, strict=True)}
    if (not all(math.isfinite(value) for value in forecast.values())
            or any((path.open <= 0).any() for path in predicted)):
        raise ValueError("invalid_model_output")
    base, overlay = rank(momentum), rank(forecast)
    positions = PROTOCOL["positions"]
    return {"mode": "engineering_smoke" if smoke else "forward_daily_bar_proxy", "signal": history[-1],
            "sessions": future, "created_utc": stop.isoformat(), "deadline_utc": deadline.isoformat(),
            "torch": torch.__version__, "device": device, "seconds": (stop - start).total_seconds(),
            "snapshot_sha256": snapshots, "local_inputs": private_inputs,
            "model_sha256": weights, "control": sorted(base, key=base.get)[:positions],
            "kronos": sorted(base, key=lambda s: (base[s] + overlay[s], s))[:positions],
            "signal_statistics": {"momentum": momentum, "forecast": forecast},
            "prior_turnover": {s: float(median(f.close.tail(20) * f.volume.tail(20))) for s, f in frames.items()}}


def outcome(feed, signal, opening):
    dates = signal["sessions"]
    fee = PROTOCOL["fee_cad_per_fill"]
    rate = PROTOCOL["cost_fraction_per_side"]
    books = {}
    for symbol in set(signal["control"] + signal["kronos"]):
        daily, _ = fetch(feed, "eod/" + symbol, dates[0], dates[-1])
        split, _ = fetch(feed, "splits/" + symbol, dates[0], dates[-1])
        dividends, _ = fetch(feed, "div/" + symbol, dates[0], dates[-1])
        if split:
            raise ValueError("split_requires_settlement_" + symbol)
        income = []
        for action in dividends:
            if action.get("date") not in dates[1:]:
                continue
            value = action.get("unadjustedValue")
            if action.get("currency") != "CAD" or not isinstance(value, (int, float)) or value < 0:
                raise ValueError("dividend_requires_entitlement_and_currency_" + symbol)
            paid_date = action.get("paymentDate")
            if not isinstance(paid_date, str) or paid_date < action["date"]:
                raise ValueError("dividend_missing_payment_date_" + symbol)
            datetime.fromisoformat(paid_date)
            income.append((action["date"], paid_date, value))
        prices = clean(daily, dates)
        books[symbol] = (prices, income)
    result = {}
    for arm, cash in opening.items():
        slot = cash / PROTOCOL["positions"]
        trade_log = []
        receivables = []
        equity = np.full(len(dates), cash, dtype=float)
        for symbol in signal[arm]:
            prices, dividends = books[symbol]
            entry, exit_price = prices.open.iloc[[0, -1]]
            cap = signal["prior_turnover"][symbol] * PROTOCOL["max_order_fraction_of_prior_20d_traded_value"]
            quantity = max(0, min(math.floor((slot - fee) / (entry * (1 + rate))), math.floor(cap / entry)))
            if quantity <= 0:
                trade_log.append({"symbol": symbol, "state": "unaffordable_or_capped"})
                continue
            cost = quantity * entry * (1 + rate) + fee
            proceeds = quantity * exit_price * (1 - rate) - fee
            claims = np.array([quantity * sum(value for ex, _, value in dividends if ex <= date) for date in dates])
            receivables.extend({"date": paid, "amount": quantity * value}
                               for _, paid, value in dividends if paid > dates[-1])
            equity += quantity * prices.close.to_numpy() + claims - cost
            equity[-1] += proceeds - quantity * prices.close.iloc[-1]
            trade_log.append({"symbol": symbol, "state": "daily_bar_proxy", "shares": quantity,
                              "entry_cash": cost, "sale_cash": proceeds, "dividend_receivable": float(claims[-1])})
        receivable = sum(claim["amount"] for claim in receivables)
        result[arm] = {"equity": equity.tolist(), "closing_cash": float(equity[-1] - receivable),
                       "receivables": receivables, "trades": trade_log}
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--lab", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    lab = args.lab.resolve()
    home = lab / "kronos-research-v1"
    sys.path.insert(0, str(lab / "prospective-canada-v1" / "data-ops"))
    import eodhd as feed

    cal = xc.get_calendar(PROTOCOL["calendar"], start="2020-01-01", end="2035-12-31")
    date = feed.now().astimezone(feed.ET).date().isoformat()
    first = PROTOCOL["first_signal_session"]
    sessions = cal.sessions.strftime("%Y-%m-%d").tolist()
    n = sessions.index(first)
    context = PROTOCOL["context_sessions"]
    horizon = PROTOCOL["forecast_sessions"]
    funds = {"control": PROTOCOL["start_cad_per_arm"], "kronos": PROTOCOL["start_cad_per_arm"]}
    if args.smoke:
        marks = archive(lab, PROTOCOL["universe"])
        cutoff = min(max(r["date"] for r in rows) for rows in marks.values())
        at = max(i for i, session in enumerate(sessions) if session <= cutoff)
        result = fit_snapshot(feed, home, marks, sessions[at-context+1:at+1], sessions[at+1:at+horizon+1], feed.now(), True)
        publish(home / "LOCAL_SMOKE.json", result)
        print(render({k: result[k] for k in ("mode", "signal", "device", "seconds", "torch")}))
        return
    with closing(sqlite3.connect(home / "LOCAL_FORWARD.sqlite3", timeout=15)) as db:
        db.executescript("""pragma journal_mode=WAL; pragma synchronous=FULL;
            create table if not exists ledger(day text, kind text, payload text, primary key(day, kind));
            create trigger if not exists no_edit before update on ledger begin select raise(abort,'append-only'); end;
            create trigger if not exists no_delete before delete on ledger begin select raise(abort,'append-only'); end;""")
        db.execute("insert or ignore into ledger values ('protocol','seal',?)", (SEAL,))
        db.commit()
        if db.execute("select payload from ledger where kind='seal'").fetchone()[0] != SEAL:
            raise ValueError("changed_protocol")
        counts = {"predictions": 0, "missed": 0, "settled_pairs": 0, "waiting": 0}
        pending = []
        paired = []
        curves = {arm: [cash] for arm, cash in funds.items()}
        claims = {arm: [] for arm in funds}
        last_settled = None
        settlement_blocked = False
        for i in range(n, len(sessions) - horizon, PROTOCOL["signal_stride_sessions"]):
            origin = sessions[i]
            if origin > date:
                break
            future = sessions[i+1:i+horizon+1]
            deadline = datetime.combine(datetime.fromisoformat(future[0]).date(), time(9), feed.ET)
            records = {kind: json.loads(payload) for kind, payload in db.execute(
                       "select kind,payload from ledger where day=?", (origin,))}
            if "signal" not in records and "missed" not in records:
                now = feed.now()
                if now >= deadline:
                    records["missed"] = {"reason": "no_complete_sealed_prediction_by_deadline"}
                    db.execute("insert or ignore into ledger values (?,?,?)", (origin, "missed", render(records["missed"])))
                    db.commit()
                elif now >= cal.session_close(origin).to_pydatetime() + timedelta(minutes=120):
                    try:
                        payload = fit_snapshot(feed, home, archive(lab, PROTOCOL["universe"]),
                            sessions[i-context+1:i+1], future, deadline, False)
                        if feed.now() >= deadline:
                            raise ValueError("prediction_not_ready_for_commit_before_entry_deadline")
                        db.execute("insert or ignore into ledger values (?,?,?)", (origin, "signal", render(payload)))
                        db.commit()
                        records["signal"] = json.loads(db.execute(
                            "select payload from ledger where day=? and kind='signal'", (origin,)).fetchone()[0])
                    except ValueError as exc:
                        pending.append({"signal": origin, "state": "input_retry", "reason": str(exc)})
            if "missed" in records:
                counts["missed"] += 1
                continue
            if "signal" not in records:
                continue
            counts["predictions"] += 1
            prior_nav = {arm: funds[arm] + sum(c["amount"] for c in claims[arm]) for arm in funds}
            if not settlement_blocked:
                for arm in funds:
                    funds[arm] += sum(c["amount"] for c in claims[arm] if c["date"] <= future[0])
                    claims[arm] = [c for c in claims[arm] if c["date"] > future[0]]
            if not settlement_blocked and "outcome" not in records and feed.now() >= cal.session_close(future[-1]).to_pydatetime() + timedelta(hours=2):
                try:
                    payload = outcome(feed, records["signal"], funds)
                    db.execute("insert or ignore into ledger values (?,?,?)", (origin, "outcome", render(payload)))
                    db.commit()
                    records["outcome"] = json.loads(db.execute(
                        "select payload from ledger where day=? and kind='outcome'", (origin,)).fetchone()[0])
                except ValueError as exc:
                    pending.append({"signal": origin, "state": "outcome_unresolved", "reason": str(exc)})
            if "outcome" in records:
                counts["settled_pairs"] += 1
                last_settled = future[-1]
                book = records["outcome"]
                for arm in funds:
                    previous_claims = sum(c["amount"] for c in claims[arm])
                    funds[arm] = book[arm]["closing_cash"] + sum(
                        c["amount"] for c in claims[arm] if c["date"] <= future[-1])
                    claims[arm] = [c for c in claims[arm] if c["date"] > future[-1]] + book[arm]["receivables"]
                    curves[arm].extend(value + previous_claims for value in book[arm]["equity"])
                paired.append(math.log(curves["kronos"][-1] / prior_nav["kronos"])
                              - math.log(curves["control"][-1] / prior_nav["control"]))
            else:
                counts["waiting"] += 1
                settlement_blocked = True
        stats = {}
        interval = None
        admitted = False
        if paired:
            elapsed = sessions.index(last_settled) - n
            for arm, cash in funds.items():
                curve = np.array(curves[arm])
                stats[arm] = {"nav_cad": float(curve[-1]),
                              "max_observed_drawdown": float(1 - np.min(curve / np.maximum.accumulate(curve))),
                              "geometric_per_session": (curve[-1] / PROTOCOL["start_cad_per_arm"])**(1 / elapsed) - 1}
            if (len(paired) >= PROTOCOL["minimum_resolved_pairs"] and
                    datetime.fromisoformat(last_settled).date() >= datetime.fromisoformat(first).date() + timedelta(days=365)
                    and not pending and counts["waiting"] == 0 and
                    len(paired) / (len(paired) + counts["missed"]) >= PROTOCOL["minimum_observed_pair_fraction"]):
                rng = np.random.default_rng(20261223)
                starts = rng.integers(len(paired), size=(10000, math.ceil(len(paired)/6), 1))
                indices = ((starts + np.arange(6)) % len(paired)).reshape(10000, -1)[:, :len(paired)]
                interval = float(np.quantile(np.asarray(paired)[indices].mean(axis=1), 0.05))
                admitted = interval > 0 and stats["kronos"]["geometric_per_session"] >= PROTOCOL["daily_geometric_target"]
        result = {"status": "DAILY_BAR_PROXY_PASS" if admitted else "INCONCLUSIVE", "protocol_sha256": SEAL,
                  "recorded_utc": feed.now().isoformat(), "counts": counts, "unresolved": pending,
                  "settled_pairs_metrics": stats, "incremental_log_return_lower_95": interval,
                  "no_broker_integration": True}
        publish(home / "STATUS.json", result)
        if sys.stdout is not None:
            print(render(result))


if __name__ == "__main__":
    main()
