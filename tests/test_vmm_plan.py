"""Offline tests for vmm_bot/plan.py: fake account, fake prices, no network.
Run: python -m pytest tests -q"""
import datetime as dt, importlib, json, os, sys
import numpy as np, pandas as pd, pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "vmm_bot"))
TODAY = dt.datetime.now(dt.timezone(dt.timedelta(hours=-5))).date()


def make_prices(n_stocks=30, crash=None, end=None):
    """300 business days ending the business day before today. Stock i trends up at a different speed."""
    end = end or (pd.Timestamp(TODAY) - pd.tseries.offsets.BDay(1))
    idx = pd.bdate_range(end=end, periods=300)
    cols = {}
    for i in range(n_stocks):
        cols[f"S{i:02d}.TO"] = 10 * np.exp(np.linspace(0, 0.02 * i, 300))
    cols["XIU.TO"] = 30 * np.exp(np.linspace(0, 0.2, 300))
    C = pd.DataFrame(cols, index=idx)
    if crash:
        for t, f in crash.items():
            C.loc[C.index[-1], t] = C[t].iloc[-2] * f
    V = pd.DataFrame(1_000_000, index=idx, columns=C.columns)
    return C, V


@pytest.fixture
def plan(monkeypatch, tmp_path):
    def load(env=None, prices=None, state=None, guard=None):
        for k in [k for k in os.environ if k.startswith("VMM_")]:  # workflow env must not leak into tests
            monkeypatch.delenv(k, raising=False)
        for k, v in {"VMM_MODE": "daily", "VMM_MAX_SLOTS": "20", "VMM_ADOPT": "", "VMM_EXCLUDE": "",
                     "VMM_FUND_MAX_CAD": "0", "VMM_REVIEW_MONTHS": "", "VMM_STATE_DIR": str(tmp_path), "RUN_SLOT": "AM", **(env or {})}.items():
            monkeypatch.setenv(k, v)
        sys.modules.pop("plan", None)
        p = importlib.import_module("plan")
        C, V = prices or make_prices()
        monkeypatch.setattr(p, "universe", lambda: [c for c in C.columns if c != "XIU.TO"])
        monkeypatch.setattr(p, "prices", lambda tick: (C, V))
        monkeypatch.setattr(p, "market_guard", lambda: list(guard or []))
        if state is not None:
            json.dump(state, open(tmp_path / "state.json", "w"))
        def run(positions, cash, open_orders=None, buying_power=None, costs=None):
            snap = {"positions": [{"symbol": t.replace(".TO", ""), "units": u, "avg_cost": (costs or {}).get(t)} for t, u in positions.items()],
                    "cash_cad": cash, "open_orders": open_orders or []}
            if buying_power is not None:
                snap["buying_power_cad"] = buying_power
            json.dump(snap, open(tmp_path / "snap.json", "w"))
            p.main(str(tmp_path / "snap.json"), str(tmp_path / "plan.json"))
            return json.load(open(tmp_path / "plan.json"))
        return p, run
    return load


def buys(out): return [o for o in out["orders"] if o["action"] == "BUY"]
def sells(out): return {o["ticker"] for o in out["orders"] if o["action"] == "SELL"}


def test_buys_top_momentum_with_cash(plan):
    _, run = plan()
    out = run({}, 2000)
    assert buys(out) and all(o["ticker"] in {"S29.TO", "S28.TO", "S27.TO", "S26.TO", "S25.TO"} for o in buys(out)[:3])
    assert sum(o["units"] * o["limit"] for o in buys(out)) <= 2000 + 1


def test_never_touches_shares_it_did_not_buy(plan):
    _, run = plan()
    out = run({"S00.TO": 100, "VEQT.TO": 50}, 0)  # not in ledger, not adopted
    assert not sells(out)


def test_daily_sells_crashed_holding(plan):
    _, run = plan(prices=make_prices(crash={"S29.TO": 0.5}), state={"ledger": {"S29.TO": 10}})
    out = run({"S29.TO": 10}, 0)
    assert "S29.TO" in sells(out)


def test_slow_mode_trail_sells_even_in_min_hold(plan):
    st = {"ledger": {"S29.TO": 10}, "entry": {"S29.TO": TODAY.isoformat()}, "peaks": {"S29.TO": 1000.0}}
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8"}, state=st)
    assert "S29.TO" in sells(run({"S29.TO": 10}, 0))  # far below its 1000 peak -> 28% emergency sell


def test_slow_mode_waits_for_min_hold(plan):
    C, V = make_prices()
    C["S29.TO"] = C["S29.TO"].iloc[::-1].values  # falling stock: below its 200-day line, no trail (peak = today)
    st = {"ledger": {"S29.TO": 10}, "entry": {"S29.TO": TODAY.isoformat()}}
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8"}, prices=(C, V), state=st)
    out = run({"S29.TO": 10}, 0)
    assert "S29.TO" not in sells(out) and any("waits" in n for n in out["notes"])


def test_slow_mode_sells_after_min_hold_on_review(plan):
    C, V = make_prices()
    C["S29.TO"] = C["S29.TO"].iloc[::-1].values
    st = {"ledger": {"S29.TO": 10}, "entry": {"S29.TO": (TODAY - dt.timedelta(days=120)).isoformat()}}
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8"}, prices=(C, V), state=st)
    assert "S29.TO" in sells(run({"S29.TO": 10}, 0))


def test_slow_mode_no_buys_between_reviews_without_deposit(plan):
    month = make_prices()[0].index[-1].strftime("%Y-%m")
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8"}, state={"last_review_month": month})
    assert not buys(run({}, 100))
    assert buys(run({}, 2000))  # a deposit day still buys


def test_slow_mode_max_8_stocks(plan):
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8"})
    assert len(buys(run({}, 50_000))) <= 8


def test_market_below_200d_no_buys(plan):
    C, V = make_prices()
    C["XIU.TO"] = C["XIU.TO"].iloc[::-1].values
    _, run = plan(prices=(C, V))
    assert not buys(run({}, 5000))


def test_guard_mode_no_buys(plan):
    _, run = plan(guard=["XIU -3% today"])
    assert not buys(run({}, 5000))


def test_loss_halt_blocks_buys(plan):
    yday = (TODAY - dt.timedelta(days=1)).isoformat()
    _, run = plan(state={"equity_hist": {yday: 10_000}})
    out = run({}, 5000)  # equity 5,000 vs 10,000 high -> 50% down
    assert not buys(out) and any("LOSS HALT" in g for g in out["guard"])


def test_loss_halt_helper(plan):
    p, _ = plan()
    d = TODAY.isoformat()
    assert p.loss_halt({d: 100}, 84, TODAY, 15)[0]
    assert not p.loss_halt({d: 100}, 90, TODAY, 15)[0]
    old = (TODAY - dt.timedelta(days=30)).isoformat()
    assert not p.loss_halt({old: 1000}, 90, TODAY, 15)[0]  # old highs ignored


def test_stale_data_stops_run(plan):
    _, run = plan(prices=make_prices(end=pd.Timestamp(TODAY) - pd.Timedelta(days=14)))
    with pytest.raises(SystemExit, match="STALE"):
        run({}, 1000)


def test_protected_ticker_never_traded(plan):
    _, run = plan(env={"VMM_PROTECTED": "S29.TO,S28.TO"}, prices=make_prices(crash={"S29.TO": 0.5}),
                  state={"ledger": {"S29.TO": 10}})
    out = run({"S29.TO": 10}, 5000)
    assert not ({"S29.TO", "S28.TO"} & ({o["ticker"] for o in out["orders"]}))


def test_state_records_entry_and_equity(plan):
    _, run = plan()
    out = run({}, 2000)
    ns = out["new_state"]
    assert set(ns["entry"]) >= {o["ticker"] for o in buys(out)}
    assert TODAY.isoformat() in ns["equity_hist"]


def test_idle_cash_parked_in_veqt_when_slots_full(plan):
    C, V = make_prices()
    C["VEQT.TO"] = 40.0; V["VEQT.TO"] = 1_000_000
    held = {f"S{i:02d}.TO": 10 for i in range(29, 26, -1)}  # 3 held, slot limit 3 -> nothing free
    _, run = plan(env={"VMM_MAX_SLOTS": "3", "VMM_PARK_TICKER": "VEQT.TO"}, prices=(C, V), state={"ledger": held})
    out = run(held, 900)
    park = [o for o in buys(out) if o["ticker"] == "VEQT.TO"]
    assert len(park) == 1 and park[0]["units"] * park[0]["limit"] <= 900 - 20
    assert out["idle_cash"] < 150  # per-order cap ($800) leaves a little; next run parks it


def test_momentum_buys_come_before_parking(plan):
    C, V = make_prices()
    C["VEQT.TO"] = 40.0; V["VEQT.TO"] = 1_000_000
    _, run = plan(prices=(C, V))
    out = run({}, 2000)
    assert buys(out)[0]["ticker"] != "VEQT.TO"
    assert sum(o["units"] * o["limit"] for o in buys(out)) <= 2000 + 1


def test_unfilled_trail_sell_keeps_peak_and_retries(plan):
    """A 28% sell that does not fill (limit gapped past) must keep the old high and entry date, so the
    next run sells again instead of treating the stock as a fresh buy with a lower high."""
    st = {"ledger": {"S29.TO": 10}, "entry": {"S29.TO": "2026-01-02"}, "peaks": {"S29.TO": 1000.0}}
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8"}, state=st)
    out = run({"S29.TO": 10}, 0)
    assert "S29.TO" in sells(out)
    ns = out["new_state"]
    assert ns["peaks"]["S29.TO"] == 1000.0 and ns["entry"]["S29.TO"] == "2026-01-02"
    _, run2 = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8"}, state=ns)
    assert "S29.TO" in sells(run2({"S29.TO": 10}, 0))  # still held -> sell retried


def _with_park(t="VFV.TO"):
    C, V = make_prices()
    C[t] = 150.0; V[t] = 1_000_000
    return C, V


def test_index_mode_fhsa_only_buys_park_etf(plan):
    _, run = plan(env={"VMM_MODE": "index", "VMM_PARK_TICKER": "VFV.TO"}, prices=_with_park())
    out = run({}, 600)
    assert [o["ticker"] for o in out["orders"]] == ["VFV.TO"]
    assert out["orders"][0]["units"] == 3


def test_index_mode_never_sells(plan):
    _, run = plan(env={"VMM_MODE": "index", "VMM_PARK_TICKER": "VFV.TO"},
                  prices=_with_park(), state={"ledger": {"VFV.TO": 4}})
    out = run({"VFV.TO": 4}, 0)
    assert not sells(out) and "VFV.TO" not in out["bot_ledger"]


def test_slow_quarterly_no_review_outside_review_months(plan):
    C, V = make_prices()
    C["S29.TO"] = C["S29.TO"].iloc[::-1].values  # falling stock: sell signal
    other = str((C.index[-1].month % 12) + 1)      # a month that is not the signal month
    st = {"ledger": {"S29.TO": 10}, "entry": {"S29.TO": (TODAY - dt.timedelta(days=400)).isoformat()}}
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8", "VMM_REVIEW_MONTHS": other}, prices=(C, V), state=st)
    out = run({"S29.TO": 10}, 100)
    assert "S29.TO" not in sells(out) and not buys(out)
    assert any("no review today" in n for n in out["notes"])


def test_slow_quarterly_reviews_in_review_month(plan):
    C, V = make_prices()
    C["S29.TO"] = C["S29.TO"].iloc[::-1].values
    st = {"ledger": {"S29.TO": 10}, "entry": {"S29.TO": (TODAY - dt.timedelta(days=400)).isoformat()}}
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8", "VMM_REVIEW_MONTHS": str(C.index[-1].month)},
                  prices=(C, V), state=st)
    out = run({"S29.TO": 10}, 100)
    assert "S29.TO" in sells(out) and any("QUARTERLY REVIEW" in n for n in out["notes"])


def test_slow_quarterly_deposit_still_buys(plan):
    other = str((make_prices()[0].index[-1].month % 12) + 1)
    _, run = plan(env={"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8", "VMM_REVIEW_MONTHS": other})
    assert buys(run({}, 2000))   # a deposit is invested even between reviews


def test_open_buy_orders_count_in_equity_no_false_loss_halt(plan):
    # morning: $350 in cash. afternoon: $240 sits in unfilled buy orders, buying power $110 -> not a loss
    C, V = make_prices()
    _, run = plan(prices=(C, V))
    run({}, 350)
    px = float(C["S29.TO"].iloc[-1])
    q = int(240 / px)
    out = run({}, 350, open_orders=[{"symbol": "S29", "action": "BUY", "units": q, "status": "OPEN"}],
              buying_power=350 - q * px)
    assert not any("LOSS HALT" in n for n in out["notes"])
    assert abs(out["equity_cad"] - 350) < px + 1


def test_calm_filter_keeps_calm_strong_names():
    import numpy as np, pandas as pd, importlib, sys, os
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "vmm_bot"))
    import plan
    rng = np.random.default_rng(0); n = 300
    idx = pd.bdate_range("2024-01-01", periods=n)
    x = 100 * np.cumprod(1 + rng.normal(0.0003, 0.01, n))
    cols = {"XIU.TO": x}
    for i in range(8):
        noise = 0.005 if i < 4 else 0.04
        cols[f"S{i}.TO"] = 50 * np.cumprod(1 + rng.normal(0.002, noise, n))
    C = pd.DataFrame(cols, index=idx)
    ranked = pd.Series(np.arange(8, 0, -1), index=[f"S{i}.TO" for i in range(8)], dtype=float)
    out = plan.calm_filter(C, ranked)
    assert 0 < len(out) <= 4
    assert all(t in {"S0.TO", "S1.TO", "S2.TO", "S3.TO"} for t in out.index)
    assert list(out.index) == [t for t in ranked.index if t in out.index]


# ---------- profit exit ----------
ON = {"VMM_PROFIT_EXIT": "true"}
SLOW = {"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8", "VMM_MIN_HOLD_DAYS": "182"}
OLD = "2020-01-01"  # held since before the price history starts


def held(u=10, **extra):
    return {"ledger": {"S29.TO": u}, "entry": {"S29.TO": OLD}, **extra}


def last_close(C, t="S29.TO"):
    return float(C[t].iloc[-1])


def test_profit_exit_is_off_by_default(plan):
    C, V = make_prices()
    p, run = plan(prices=(C, V), state=held())
    out = run({"S29.TO": 10}, 0, costs={"S29.TO": last_close(C) / 1.6})
    assert p.PROFIT_ON is False and not sells(out) and not out["alerts"]
    assert out["holdings"][0]["gain_pct"] == 60.0  # still shown in the report


def test_profit_exit_sells_everything_at_target_not_before(plan):
    C, V = make_prices()
    _, run = plan(env=ON, prices=(C, V), state=held())
    out = run({"S29.TO": 10}, 0, costs={"S29.TO": last_close(C) / 1.2501})
    s = [o for o in out["orders"] if o["action"] == "SELL"]
    assert len(s) == 1 and s[0]["units"] == 10 and "profit exit" in s[0]["reason"]
    _, run = plan(env=ON, prices=(C, V), state=held())
    assert not sells(run({"S29.TO": 10}, 0, costs={"S29.TO": last_close(C) / 1.249}))


def test_profit_exit_works_with_one_share(plan):
    C, V = make_prices()
    _, run = plan(env=ON, prices=(C, V), state=held(1))
    out = run({"S29.TO": 1}, 0, costs={"S29.TO": last_close(C) / 1.3})
    assert [o["units"] for o in out["orders"] if o["action"] == "SELL"] == [1]


def test_profit_exit_runs_in_slow_mode_inside_min_hold_and_between_reviews(plan):
    C, V = make_prices(); C.loc[C.index[-3:], "S29.TO"] *= 1.4  # jumped 40% just after the purchase
    st = {"ledger": {"S29.TO": 10}, "entry": {"S29.TO": (TODAY - dt.timedelta(days=10)).isoformat()},
          "last_review_month": C.index[-1].strftime("%Y-%m")}
    cost = {"S29.TO": float(C["S29.TO"].iloc[-4])}
    _, run = plan(env={**SLOW, **ON}, prices=(C, V), state=st)
    assert "S29.TO" in sells(run({"S29.TO": 10}, 0, costs=cost))
    _, run = plan(env=SLOW, prices=(C, V), state=st)
    assert not sells(run({"S29.TO": 10}, 0, costs=cost))  # rule off: today's behaviour


def test_profit_exit_never_buys_the_stock_back(plan):
    C, V = make_prices(); cost = {"S29.TO": last_close(C) / 1.3}
    _, run = plan(env=ON, prices=(C, V), state=held())
    out = run({"S29.TO": 10}, 5000, costs=cost)
    assert "S29.TO" in sells(out) and buys(out) and "S29.TO" not in {o["ticker"] for o in buys(out)}
    _, run2 = plan(env=ON, prices=(C, V), state=out["new_state"])  # sold; next run has cash, S29 is still rank 1
    out2 = run2({}, 5000)
    assert buys(out2) and "S29.TO" not in {o["ticker"] for o in buys(out2)}
    assert "S29.TO" in out2["new_state"]["profit_blocks"]


def test_profit_exit_missing_buy_price_skips_and_warns_but_other_rules_run(plan):
    C, V = make_prices()
    _, run = plan(env=ON, prices=(C, V), state=held())
    out = run({"S29.TO": 10}, 0)
    assert not sells(out) and any("S29.TO" in a and "no average buy price" in a for a in out["alerts"])
    _, run = plan(env=ON, prices=make_prices(crash={"S29.TO": 0.5}), state=held())
    assert "S29.TO" in sells(run({"S29.TO": 10}, 0))


def test_profit_exit_saves_buy_price_and_uses_it_only_for_the_same_share_count(plan):
    C, V = make_prices(); cost = round(last_close(C) / 1.3, 4)
    _, run = plan(prices=(C, V), state=held())
    ns = run({"S29.TO": 10}, 0, costs={"S29.TO": cost})["new_state"]
    assert ns["avg_cost"]["S29.TO"] == {"cost": cost, "units": 10}
    _, run = plan(env=ON, prices=(C, V), state=ns)
    assert "S29.TO" in sells(run({"S29.TO": 10}, 0))  # broker blank today: saved price used
    _, run = plan(env=ON, prices=(C, V), state=ns)
    out = run({"S29.TO": 12}, 0)                       # share count changed: do not guess
    assert not sells(out) and out["alerts"]


def test_profit_exit_ignores_a_fake_gain_from_a_split(plan):
    C, V = make_prices()  # 1:10 share consolidation: price x10, broker still shows the old buy price
    _, run = plan(env=ON, prices=(C, V), state=held())
    out = run({"S29.TO": 10}, 0, costs={"S29.TO": last_close(C) / 10})
    assert not sells(out) and any("split" in a for a in out["alerts"])


def test_profit_exit_no_second_order_when_one_is_open(plan):
    C, V = make_prices()
    _, run = plan(env=ON, prices=(C, V), state=held())
    out = run({"S29.TO": 10}, 0, costs={"S29.TO": last_close(C) / 1.3},
              open_orders=[{"symbol": "S29", "action": "SELL", "units": 10}])
    assert not sells(out)


def test_profit_exit_retries_missing_price_then_alerts(plan, monkeypatch):
    C, V = make_prices(); good = C.copy(); C.loc[C.index[-1], "S29.TO"] = np.nan
    cost = {"S29.TO": last_close(good) / 1.3}
    for fixed in (True, False):
        p, run = plan(env=ON, prices=(C, V), state=held())
        monkeypatch.setattr(p, "RETRY_WAIT", 0)
        calls = []
        def fake(tick):
            calls.append(tick)
            return (C, V) if len(calls) < 3 or not fixed else (good, V)  # first try and first retry fail
        monkeypatch.setattr(p, "prices", fake)
        out = run({"S29.TO": 10}, 0, costs=cost)
        if fixed: assert "S29.TO" in sells(out) and not out["alerts"] and calls[1:] == [["S29.TO"]] * 2
        else: assert not sells(out) and any("No price for S29.TO" in a for a in out["alerts"]) and len(calls) == 4


def test_profit_exit_never_in_index_mode(plan):
    _, run = plan(env={"VMM_MODE": "index", "VMM_PARK_TICKER": "VFV.TO", **ON}, prices=_with_park(), state=held())
    assert not sells(run({"S29.TO": 10}, 0, costs={"S29.TO": 1.0}))


def test_switched_off_orders_match_a_run_without_buy_prices(plan):
    C, V = make_prices(crash={"S20.TO": 0.5}); st = {"ledger": {"S29.TO": 10, "S20.TO": 5}, "entry": {"S29.TO": OLD, "S20.TO": OLD}}
    _, run = plan(prices=(C, V), state=st); a = run({"S29.TO": 10, "S20.TO": 5}, 3000)
    _, run = plan(prices=(C, V), state=st); b = run({"S29.TO": 10, "S20.TO": 5}, 3000, costs={"S29.TO": 1.0, "S20.TO": 1.0})
    assert a["orders"] == b["orders"] and sells(a) == {"S20.TO"}


def test_report_shows_buy_price_gain_and_profit_price(plan, tmp_path, monkeypatch):
    C, V = make_prices(); c = last_close(C)
    _, run = plan(env=ON, prices=(C, V), state=held())
    out = run({"S29.TO": 10}, 0, costs={"S29.TO": c / 1.1})
    out["alerts"] = ["test alert"]; json.dump(out, open(tmp_path / "plan.json", "w"))
    sys.modules.pop("report", None); r = importlib.import_module("report")
    sent = []
    monkeypatch.setattr(r, "OUT", str(tmp_path)); monkeypatch.setattr(r, "send_telegram", lambda m: None)
    monkeypatch.setattr(r, "push", lambda *a, **k: sent.append(a))
    r.main(str(tmp_path / "plan.json"), str(tmp_path / "none.json"))
    md = (tmp_path / "report.md").read_text()
    assert "Profit sell (+25%)" in md and f"| {round(c / 1.1, 2)} | 10.0 | {round(c / 1.1 * 1.25, 2)} |" in md
    assert "ALERT: test alert" in md and "ALERT: test alert" in sent[0][1] and sent[0][2] == "high"
