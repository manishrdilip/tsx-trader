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
        def run(positions, cash, open_orders=None, buying_power=None):
            snap = {"positions": [{"symbol": t.replace(".TO", ""), "units": u} for t, u in positions.items()],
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


def test_stale_skips_tsx_holidays(plan):
    p, _ = plan()
    # 24 Dec 2026 close, run on 29 Dec: 25 Dec and 28 Dec are TSX holidays -> only 1 trading day gap
    assert not p.stale(dt.date(2026, 12, 24), dt.date(2026, 12, 29))
    assert p.stale(dt.date(2026, 12, 21), dt.date(2026, 12, 29))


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


TFSA_NO_NEW = {"VMM_MODE": "slow", "VMM_MAX_SLOTS": "8", "VMM_NEW_STOCKS": "false", "VMM_PARK_TICKER": "VFV.TO"}


@pytest.mark.parametrize("review", [True, False])
def test_no_new_stocks_all_cash_goes_to_park_etf(plan, review):
    """Review day or not, deposit-sized cash and 8 free slots: only the long-term ETF is bought."""
    C, _ = _with_park()
    month = C.index[-1].month if review else C.index[-1].month % 12 + 1
    env = {**TFSA_NO_NEW, "VMM_REVIEW_MONTHS": str(month)}
    _, run = plan(env={**env, "VMM_NEW_STOCKS": "true"}, prices=_with_park())
    assert any(o["ticker"] != "VFV.TO" for o in buys(run({}, 700)))  # same setup buys stocks when allowed
    _, run = plan(env=env, prices=_with_park(), state={})
    out = run({}, 700)
    assert [o["ticker"] for o in buys(out)] == ["VFV.TO"]


def test_no_new_stocks_keeps_sell_rules(plan):
    st = {"ledger": {"S29.TO": 10, "S28.TO": 10}, "peaks": {"S29.TO": 1000.0}}
    _, run = plan(env=TFSA_NO_NEW, prices=_with_park(), state=st)
    out = run({"S29.TO": 10, "S28.TO": 10}, 0)
    assert sells(out) == {"S29.TO"} and not buys(out)
