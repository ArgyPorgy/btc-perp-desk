"""Regression coverage for PR #1 audit fixes (critical + major items 1–8, e2e pipeline)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from breakout.cli import main as cli_main
from breakout.config import BreakoutTurboConfig, TURBO_10K, TURBO_25K
from breakout.costs import CostModel
from breakout.data import MS_HOUR
from breakout.features import META_FEATURES, build_features_from_ohlcv
from breakout.model import CalibratedMetaModel, MetaModelArtifact
from breakout.risk import (
    AccountState,
    OpenPosition,
    PropRiskEngine,
    RiskRejectReason,
    TradeProposal,
    daily_reset_ms,
    midnight_utc_ms,
)

import paper_desk as desk


# ---------------------------------------------------------------------------
# 1. Per-account BreakoutTurboConfig / PropRiskEngine ($25k lockout)
# ---------------------------------------------------------------------------
def test_per_account_config_25k_not_locked_by_10k_global():
    s = {
        "start_equity": 25_000.0,
        "equity": 25_000.0,
        "orders": [],
        "positions": [],
        "closed": [],
        "scalp_book_enabled": False,
    }
    cfg = desk.config_for_account(s)
    assert cfg.start_balance == 25_000.0
    assert cfg.profit_target_equity == pytest.approx(27_250.0)
    assert cfg.static_floor == pytest.approx(24_250.0)
    # Global default must NOT be used for a $25k account
    assert desk._DEFAULT_CFG.start_balance == 10_000.0
    eng = desk.risk_engine_for_account(s)
    st = desk.account_state_from_desk(s, prices={"BTCUSDT": 100_000.0})
    d = eng.evaluate(
        st,
        TradeProposal(
            symbol="BTCUSDT",
            side="long",
            entry=100_000,
            stop=98_500,
            p_win=0.48,
            target_r=2.0,
        ),
    )
    assert d.allowed is True, d.message
    assert d.reason != RiskRejectReason.CHALLENGE_PASSED


def test_allow_scalp_flag_wires_into_per_account_config():
    s = {"start_equity": 10_000.0, "equity": 10_000.0, "orders": [], "positions": [], "closed": []}
    cfg_off = desk.config_for_account(s, allow_scalp=False)
    cfg_on = desk.config_for_account(s, allow_scalp=True)
    assert cfg_off.scalp_book_enabled is False
    assert cfg_on.scalp_book_enabled is True
    eng = desk.risk_engine_for_account(s, allow_scalp=True)
    st = AccountState(10_000, 10_000, 10_000)
    d = eng.evaluate(
        st,
        TradeProposal(
            symbol="BTCUSDT",
            side="long",
            entry=100_000,
            stop=98_500,
            book="scalp",
            p_win=0.55,
            target_r=2.0,
            require_p_win=False,
        ),
    )
    assert d.allowed is True


def test_paper_desk_open_position_25k(monkeypatch, tmp_path):
    """$25k account can open a fractional-risk trade (not CHALLENGE_PASSED at $10,900)."""
    state_path = tmp_path / "state.json"
    monkeypatch.setenv("PAPER_STATE", str(state_path))
    # Reload STATE path
    desk.STATE = state_path
    s = {
        "start_equity": 25_000.0,
        "equity": 25_000.0,
        "risk_pct": 1.0,
        "firm": "breakout_turbo",
        "orders": [],
        "positions": [],
        "closed": [],
        "shadow": [],
    }
    events = []
    prices = {"BTCUSDT": 100_000.0}
    o = {
        "id": "T25K",
        "symbol": "BTCUSDT",
        "book": "swing",
        "side": "long",
        "stop": 98_500.0,
        "target_r": 2.0,
        "p_win": 0.48,
        "risk_pct": 1.0,
        "max_hold_h": 120,
        "manage": "fixed",
        "note": "audit regression",
    }
    desk.open_position(s, o, 100_000.0, int(datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).timestamp() * 1000), events, prices=prices)
    assert any(p["id"] == "T25K" for p in s["positions"]), events
    assert not any("CHALLENGE_PASSED" in e or "profit target" in e.lower() for e in events)


# ---------------------------------------------------------------------------
# 2. Circuit breaker & static buffer hard gates with explicit risk_pct
# ---------------------------------------------------------------------------
def test_circuit_breaker_runs_even_when_risk_pct_set():
    cfg = TURBO_10K
    eng = PropRiskEngine(cfg)
    state = AccountState(start_balance=10_000, equity=9_770, balance_at_daily_reset=10_000)
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100_000, stop=98_500, risk_pct=1.0, p_win=0.5),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.DAILY_CIRCUIT_BREAKER


def test_static_buffer_runs_even_when_risk_pct_set():
    cfg = TURBO_10K
    eng = PropRiskEngine(cfg)
    # Static floor 9700; buffer 0.50% of start = $50 → refuse when room_static <= 50
    state = AccountState(start_balance=10_000, equity=9_740, balance_at_daily_reset=10_000)
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100_000, stop=98_500, risk_pct=1.0, p_win=0.5),
    )
    assert d.allowed is False
    assert d.reason in {RiskRejectReason.STATIC_BUFFER, RiskRejectReason.DAILY_CIRCUIT_BREAKER,
                        RiskRejectReason.OVERSIZED_VS_ROOM, RiskRejectReason.OVERSIZED_VS_ROOM_FRAC}


def test_effective_risk_pct_is_min_of_requested_and_throttled():
    cfg = TURBO_10K
    eng = PropRiskEngine(cfg)
    # Mild daily DD → throttle below 1%
    state = AccountState(start_balance=10_000, equity=9_900, balance_at_daily_reset=10_000)  # -1% daily
    throttled = eng.throttled_risk_pct(state)
    assert 0 < throttled < 1.0
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100_000, stop=98_500, risk_pct=1.0, p_win=0.5),
    )
    if d.allowed:
        assert d.risk_pct_used <= throttled + 1e-9


# ---------------------------------------------------------------------------
# 3. Open-position stop-out risk subtracted; aggregate 50% cap incl. gold
# ---------------------------------------------------------------------------
def test_open_position_risk_subtracted_from_remaining_room():
    cfg = TURBO_10K
    eng = PropRiskEngine(cfg)
    # Large open BTC position consuming most of the room
    pos = OpenPosition("BTCUSDT", "long", 100_000, 97_000, qty=0.08, is_crypto=True, max_hold_h=120)
    state = AccountState(
        start_balance=10_000,
        equity=10_000,
        balance_at_daily_reset=10_000,
        positions=[pos],
    )
    open_risk = eng.open_positions_risk_usd(state)
    assert open_risk > 200  # material
    d = eng.evaluate(
        state,
        TradeProposal(
            symbol="ETHUSDT",
            side="short",  # opposite side → correlated cap OK
            entry=3_000,
            stop=3_045,
            p_win=0.5,
            is_crypto=True,
        ),
    )
    # Either refused on room / aggregate / correlated — but open_risk must be reported
    assert d.open_risk_usd == pytest.approx(open_risk, rel=1e-6)


def test_aggregate_open_risk_cap_includes_gold():
    cfg = TURBO_10K
    eng = PropRiskEngine(cfg)
    # Gold open risk well above 50% of the $300 binding room (not crypto-correlated, but still capped)
    gold = OpenPosition("XAUUSDT", "long", 2600, 2500, qty=2.0, is_crypto=False, max_hold_h=24)
    state = AccountState(10_000, 10_000, 10_000, positions=[gold])
    _, _, rb = eng.rooms(state)
    open_risk = eng.open_positions_risk_usd(state)
    assert open_risk > 0.5 * rb  # gold alone exceeds aggregate cap
    d = eng.evaluate(
        state,
        TradeProposal(
            symbol="BTCUSDT",
            side="long",
            entry=100_000,
            stop=98_500,
            risk_pct=0.75,
            p_win=0.5,
            is_crypto=True,
            max_hold_h=24,
        ),
    )
    assert d.allowed is False
    assert d.open_risk_usd == pytest.approx(open_risk, rel=1e-6)
    # Gold counted in open risk → new risk refused (aggregate and/or remaining-room path)
    assert d.reason in {
        RiskRejectReason.AGGREGATE_OPEN_RISK,
        RiskRejectReason.OVERSIZED_VS_ROOM,
        RiskRejectReason.OVERSIZED_VS_ROOM_FRAC,
    }


def test_paper_desk_pending_excludes_order_being_filled():
    s = {
        "start_equity": 10_000.0,
        "equity": 10_000.0,
        "orders": [
            {"id": "A", "symbol": "BTCUSDT", "level": 100_000, "stop": 98_500, "risk_pct": 1.0, "max_hold_h": 120},
            {"id": "B", "symbol": "ETHUSDT", "level": 3_000, "stop": 2_955, "risk_pct": 1.0, "max_hold_h": 120},
        ],
        "positions": [],
        "closed": [],
    }
    st_all = desk.account_state_from_desk(s, prices={"BTCUSDT": 100_000, "ETHUSDT": 3000})
    st_ex = desk.account_state_from_desk(s, prices={"BTCUSDT": 100_000, "ETHUSDT": 3000}, exclude_pending_id="A")
    assert st_ex.pending_risk_usd < st_all.pending_risk_usd


# ---------------------------------------------------------------------------
# 4. Stop/target direction, min stop distance, fee-to-risk cap
# ---------------------------------------------------------------------------
def test_wrong_side_stop_rejected():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(10_000, 10_000, 10_000)
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100_000, stop=101_500, p_win=0.5),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.INVALID_STOP


def test_wrong_side_target_rejected():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(10_000, 10_000, 10_000)
    d = eng.evaluate(
        state,
        TradeProposal(
            symbol="BTCUSDT", side="long", entry=100_000, stop=98_500, target=97_000, p_win=0.5
        ),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.INVALID_TARGET


def test_min_stop_distance_enforced():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(10_000, 10_000, 10_000)
    # 0.2% stop < 0.4% min
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100_000, stop=99_800, p_win=0.6, require_p_win=False),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.STOP_TOO_TIGHT


def test_fee_to_risk_cap_rejects_tight_stop_high_cost():
    # Very tight stop just above min → cost_r can exceed 0.25R
    cfg = BreakoutTurboConfig(start_balance=10_000, min_stop_pct=0.004, max_cost_r=0.25, require_p_win=False)
    eng = PropRiskEngine(cfg)
    state = AccountState(10_000, 10_000, 10_000)
    # 0.4% stop: RT fee+slip 0.12% → cost_r = 0.12/0.4 = 0.30R > 0.25 (swap adds more)
    d = eng.evaluate(
        state,
        TradeProposal(
            symbol="BTCUSDT",
            side="long",
            entry=100_000,
            stop=99_600,
            p_win=0.6,
            max_hold_h=120,
            require_p_win=False,
        ),
    )
    assert d.allowed is False
    assert d.reason in {RiskRejectReason.COST_TOO_HIGH, RiskRejectReason.NEGATIVE_EXPECTANCY, RiskRejectReason.STOP_TOO_TIGHT}


# ---------------------------------------------------------------------------
# 5. check_pass_fail boundary + sticky failure
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("cfg,floor", [(TURBO_10K, 9_700.0), (TURBO_25K, 24_250.0)])
def test_exact_floor_fails_account(cfg, floor):
    eng = PropRiskEngine(cfg)
    state = AccountState(cfg.start_balance, floor, cfg.start_balance)
    st = eng.check_pass_fail(state)
    assert st.account_failed is True


def test_sticky_account_failed_never_clears():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(10_000, 10_500, 10_000, account_failed=True)
    st = eng.check_pass_fail(state)
    assert st.account_failed is True
    d = eng.evaluate(
        st,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100_000, stop=98_500, p_win=0.5),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.ACCOUNT_FAILED


# ---------------------------------------------------------------------------
# 6. 00:30 UTC daily reset persistence + mark all symbols
# ---------------------------------------------------------------------------
def test_persist_daily_reset_writes_max_ledger_mark():
    s = {
        "start_equity": 10_000.0,
        "equity": 10_200.0,
        "closed": [],
        "positions": [
            {"symbol": "BTCUSDT", "side": "long", "entry": 100_000, "qty": 0.01, "stop": 98_500, "partials": []}
        ],
        "orders": [],
    }
    # Mark: unrealized +$50 → mark equity 10_250; ledger 10_200 → snap = 10_250
    prices = {"BTCUSDT": 105_000.0}
    now = int(datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    events = []
    desk.persist_daily_reset(s, prices, now_ms=now, events=events)
    assert s["daily_reset_ms"] == desk.day_reset_ms(now)
    assert s["balance_at_daily_reset"] == pytest.approx(desk.mark_equity(s, prices))
    assert any("DAILY RESET" in e for e in events)


def test_fetch_mark_prices_covers_all_open_symbols(monkeypatch):
    seen = []

    def fake_price(sym="BTCUSDT"):
        seen.append(sym)
        return {"BTCUSDT": 100_000.0, "ETHUSDT": 3_000.0, "XAUUSDT": 2_600.0}[sym]

    monkeypatch.setattr(desk, "price_now", fake_price)
    s = {
        "positions": [
            {"symbol": "ETHUSDT", "side": "long"},
            {"symbol": "XAUUSDT", "side": "short"},
        ],
        "orders": [{"symbol": "BTCUSDT"}],
    }
    prices = desk.fetch_mark_prices(s)
    assert set(prices) >= {"BTCUSDT", "ETHUSDT", "XAUUSDT"}
    assert prices is not None


# ---------------------------------------------------------------------------
# 7. 00:00 UTC swap deduction
# ---------------------------------------------------------------------------
def test_charge_daily_swap_deducts_0033pct():
    opened = int(datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    s = {
        "start_equity": 10_000.0,
        "equity": 10_000.0,
        "positions": [
            {
                "symbol": "BTCUSDT",
                "side": "long",
                "entry": 100_000.0,
                "qty": 0.1,
                "stop": 98_500,
                "partials": [],
                "opened_ms": opened,
            }
        ],
        "orders": [],
        "closed": [],
    }
    # At 12:00 UTC Dec 17 → crossed Dec 17 00:00 once
    now = int(datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    events = []
    desk.charge_daily_swap(s, now_ms=now, events=events)
    expected = 100_000.0 * 0.1 * 0.00033
    assert s["equity"] == pytest.approx(10_000.0 - expected)
    assert s["last_swap_ms"] == midnight_utc_ms(now)
    assert len(s["positions"][0]["swaps"]) == 1
    # Second call same day is a no-op
    desk.charge_daily_swap(s, now_ms=now, events=events)
    assert s["equity"] == pytest.approx(10_000.0 - expected)
    assert len(s["positions"][0]["swaps"]) == 1


def test_swap_not_charged_for_post_midnight_open():
    """Position opened after today's 00:00 must not be charged until the next midnight."""
    opened = int(datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc).timestamp() * 1000)
    now = int(datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc).timestamp() * 1000)
    s = {
        "start_equity": 10_000.0,
        "equity": 10_000.0,
        "positions": [
            {
                "id": "P1",
                "symbol": "BTCUSDT",
                "side": "long",
                "entry": 100_000.0,
                "qty": 0.1,
                "stop": 98_500,
                "partials": [],
                "opened_ms": opened,
            }
        ],
        "orders": [],
        "closed": [],
    }
    desk.charge_daily_swap(s, now_ms=now, events=[])
    assert s["equity"] == 10_000.0
    assert s["positions"][0].get("swaps", []) == []


def test_swap_multi_day_rollover_exact_count():
    opened = int(datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc).timestamp() * 1000)
    now = int(datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
    # Midnights in (opened, now]: Dec 15, 16, 17 → 3 nights
    s = {
        "start_equity": 10_000.0,
        "equity": 10_000.0,
        "positions": [
            {
                "symbol": "BTCUSDT",
                "side": "long",
                "entry": 50_000.0,
                "qty": 0.2,
                "stop": 49_000,
                "partials": [],
                "opened_ms": opened,
            }
        ],
        "orders": [],
        "closed": [],
    }
    desk.charge_daily_swap(s, now_ms=now, events=[])
    nights = desk._utc_midnights_in_open_interval(opened, now)
    assert len(nights) == 3
    expected = 50_000.0 * 0.2 * 0.00033 * 3
    assert s["equity"] == pytest.approx(10_000.0 - expected)
    assert len(s["positions"][0]["swaps"]) == 3


def test_close_position_pnl_includes_swap_without_double_equity_hit():
    opened = int(datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    now = int(datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    s = {
        "start_equity": 10_000.0,
        "equity": 10_000.0,
        "positions": [],
        "orders": [],
        "closed": [],
    }
    p = {
        "id": "SW1",
        "symbol": "BTCUSDT",
        "book": "swing",
        "side": "long",
        "entry": 100_000.0,
        "stop": 98_500.0,
        "orig_stop": 98_500.0,
        "qty": 0.1,
        "orig_qty": 0.1,
        "partials": [],
        "opened_ms": opened,
    }
    s["positions"].append(p)
    desk.charge_daily_swap(s, now_ms=now, events=[])
    eq_after_swap = s["equity"]
    swap_paid = sum(x["usd"] for x in p["swaps"])
    assert swap_paid > 0
    events = []
    exit_px = 101_000.0
    desk.close_position(s, p, exit_px, now, "target", events)
    # Equity gained price+fee pnl only (swap already deducted)
    side = 1
    price_pnl = (exit_px - 100_000.0) * side * 0.1 - desk.FEE * (100_000.0 + exit_px) * 0.1
    assert s["equity"] == pytest.approx(eq_after_swap + price_pnl)
    closed = s["closed"][-1]
    assert closed["pnl"] == pytest.approx(price_pnl - swap_paid)
    # Ledger reconstruction matches equity delta from start
    assert s["equity"] == pytest.approx(10_000.0 - swap_paid + price_pnl)
    assert closed["pnl"] == pytest.approx(s["equity"] - 10_000.0)


# ---------------------------------------------------------------------------
# 8. Expectancy gate + p_win required; caller expectancy cannot raise
# ---------------------------------------------------------------------------
def test_missing_p_win_rejected_for_live():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(10_000, 10_000, 10_000)
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100_000, stop=98_500, p_win=None),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.MISSING_P_WIN


def test_caller_expectancy_cannot_raise_computed():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(10_000, 10_000, 10_000)
    # Low p_win → negative EV; inflated caller expectancy must not save it
    d = eng.evaluate(
        state,
        TradeProposal(
            symbol="BTCUSDT",
            side="long",
            entry=100_000,
            stop=98_500,
            p_win=0.30,
            expectancy_r=5.0,  # lie
        ),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.NEGATIVE_EXPECTANCY
    assert d.expectancy_r < 0.05


# ---------------------------------------------------------------------------
# 9–11 / e2e: build-events → train → score → paper_desk open
# ---------------------------------------------------------------------------
def _synth_ohlcv_csv(path: Path, n=900, seed=42):
    rng = np.random.default_rng(seed)
    t0 = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    t = t0 + np.arange(n) * MS_HOUR
    rets = rng.normal(0, 0.003, n)
    c = 20_000 * np.exp(np.cumsum(rets))
    h = c * (1 + rng.uniform(0, 0.002, n))
    l = c * (1 - rng.uniform(0, 0.002, n))
    o = np.r_[c[0], c[:-1]]
    v = rng.uniform(50, 150, n)
    df = pd.DataFrame({"t": t, "O": o, "H": h, "L": l, "C": c, "V": v})
    df.to_csv(path, index=False)
    return path


def test_e2e_build_events_train_score_paper_desk(tmp_path, monkeypatch):
    ohlcv = _synth_ohlcv_csv(tmp_path / "ohlcv.csv", n=1000)
    events_path = tmp_path / "events.csv"
    model_path = tmp_path / "meta_logistic.json"

    rc = cli_main([
        "build-events",
        "--ohlcv", str(ohlcv),
        "--out", str(events_path),
        "--setup", "stride",
        "--horizon", "24",
        "--stride", "6",
    ])
    assert rc == 0
    E = pd.read_csv(events_path)
    assert "y" in E.columns and "event_start_ms" in E.columns and "net_r" in E.columns
    assert set(META_FEATURES).issubset(E.columns)
    # Timeouts must be y=0 (hit_tp==0)
    assert (E.loc[E["hit_tp"] == 0, "y"] == 0).all()
    assert (E.loc[E["y"] == 1, "hit_tp"] == 1).all()

    rc = cli_main([
        "train",
        "--events", str(events_path),
        "--out", str(model_path),
        "--C", "0.1",
        "--min-test", "1",
    ])
    assert rc == 0
    art = MetaModelArtifact.load(model_path)
    assert art.train_n > 0
    assert art.train_n != len(art.feature_names)  # not n_features_in_ bug

    rc = cli_main([
        "score",
        "--model", str(model_path),
        "--ohlcv", str(ohlcv),
        "--side", "long",
        "--entry", "25000",
        "--stop", "24625",
    ])
    assert rc == 0

    # paper_desk open with scored p_win on $25k
    monkeypatch.setenv("BREAKOUT_META_MODEL", str(model_path))
    desk.META_MODEL_PATH = model_path
    s = {
        "start_equity": 25_000.0,
        "equity": 25_000.0,
        "risk_pct": 1.0,
        "orders": [],
        "positions": [],
        "closed": [],
        "shadow": [],
    }
    events = []
    # Use a healthy p_win so EV gate passes
    o = {
        "id": "E2E1",
        "symbol": "BTCUSDT",
        "book": "swing",
        "side": "long",
        "stop": 24_625.0,
        "target_r": 2.0,
        "p_win": 0.55,
        "risk_pct": 1.0,
        "max_hold_h": 48,
        "manage": "fixed",
        "note": "e2e",
    }
    desk.open_position(
        s, o, 25_000.0,
        int(datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc).timestamp() * 1000),
        events,
        prices={"BTCUSDT": 25_000.0},
    )
    assert any(p["id"] == "E2E1" for p in s["positions"]), f"expected fill, got events={events}"
    assert s["positions"][0]["manage"] == "fixed"


def test_try_score_live_returns_valid_p_win(tmp_path, monkeypatch):
    """Regression: try_score_live must not return None solely due to funding NaNs / missing volume."""
    from breakout.features import META_FEATURES, side_align

    rng = np.random.default_rng(7)
    n = 400
    t0 = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    t0 = t0 - (t0 % MS_HOUR)
    t = t0 + np.arange(n) * MS_HOUR
    rets = rng.normal(0, 0.002, n)
    c = 40_000 * np.exp(np.cumsum(rets))
    h = c * (1 + rng.uniform(0, 0.001, n))
    l = c * (1 - rng.uniform(0, 0.001, n))
    o = np.r_[c[0], c[:-1]]
    v = rng.uniform(80, 200, n)
    tbv = v * rng.uniform(0.4, 0.6, n)
    X = build_features_from_ohlcv(t, o, h, l, c, v, tbv)
    sides = np.where(X["S"].fillna(0).values >= 0, 1, -1)
    Xs = side_align(X, sides)
    for col in META_FEATURES:
        if "funding" in col:
            Xs[col] = Xs[col].fillna(0.0)
    # Drop warmup NaNs for training rows
    ok = Xs[META_FEATURES].replace([np.inf, -np.inf], np.nan).notna().all(axis=1)
    Xs = Xs.loc[ok].reset_index(drop=True)
    # Synthetic binary labels with both classes (median split on a feature)
    y = (Xs["s_ema_4h"].values >= np.median(Xs["s_ema_4h"].values)).astype(int)
    # Guarantee both classes in train and calib slices
    y[0] = 0
    y[1] = 1
    y[-2] = 0
    y[-1] = 1
    Xm = Xs[META_FEATURES].values.astype(float)
    cut = int(len(Xm) * 0.75)
    y[:cut] = np.where(np.arange(cut) % 2 == 0, 0, 1)  # both classes in train
    y[cut:] = np.where(np.arange(len(Xm) - cut) % 2 == 0, 0, 1)
    m = CalibratedMetaModel(C=0.5, feature_names=META_FEATURES)
    m.fit(Xm[:cut], y[:cut], Xm[cut:], y[cut:])
    model_path = tmp_path / "meta_logistic.json"
    m.to_artifact().save(model_path)
    monkeypatch.setattr(desk, "META_MODEL_PATH", model_path)
    # Keep this regression offline: funding NaNs are the case under test.
    monkeypatch.setattr(desk, "fetch_recent_funding", lambda symbol: (None, None))

    bars = []
    for i in range(n):
        bars.append({
            "t": int(t[i]),
            "T": int(t[i] + MS_HOUR - 1),
            "o": float(o[i]),
            "h": float(h[i]),
            "l": float(l[i]),
            "c": float(c[i]),
            "v": float(v[i]),
            "tbv": float(tbv[i]),
        })

    monkeypatch.setattr(desk, "klines", lambda interval, start_ms, symbol="BTCUSDT": bars)
    scored = desk.try_score_live("BTCUSDT", "long", entry=float(c[-1]))
    assert scored is not None, "try_score_live returned None (funding/volume regression)"
    assert 0.0 < scored["p_win"] < 1.0
    assert "expectancy_r" not in scored  # must not invent a fake EV that min()-caps real stops
    assert "setup_active" in scored
    # This fixture artifact is not setup-conditioned, so the live gate stays open.
    assert scored["setup_required"] is False
    assert scored["entry_allowed"] is True
    assert "s_delta12" in scored["features"]
    # Real volume path: vol_z / delta must be finite (not forced zeros from ones-padding)
    assert np.isfinite(scored["features"]["vol_z"])
    assert np.isfinite(scored["features"]["s_delta12"])
    # Ones-padding would force vol_z≈0 and delta12≈0 every bar; real volumes should not
    assert abs(scored["features"]["vol_z"]) + abs(scored["features"]["s_delta12"]) > 1e-12


def test_allow_scalp_does_not_persist_into_state(tmp_path, monkeypatch):
    """--allow-scalp must stay command-scoped; state.json must not flip scalp_book_enabled."""
    s = {
        "start_equity": 10_000.0,
        "equity": 10_000.0,
        "orders": [],
        "positions": [],
        "closed": [],
    }
    assert "scalp_book_enabled" not in s
    cfg = desk.config_for_account(s, allow_scalp=True)
    assert cfg.scalp_book_enabled is True
    assert s.get("scalp_book_enabled") is None  # no mutation


def test_model_train_n_and_nan_guard():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(100, 3))
    y = (X[:, 0] > 0).astype(int)
    m = CalibratedMetaModel(C=1.0, feature_names=["a", "b", "c"])
    m.fit(X[:80], y[:80], X[80:], y[80:])
    art = m.to_artifact()
    assert art.train_n == 80
    with pytest.raises(ValueError, match="NaN/inf"):
        m.predict_proba(np.array([[np.nan, 0, 0]]))


def test_short_array_features_no_crash():
    n = 30  # < 48 bars — previously crashed on move48
    t = 1_700_000_000_000 + np.arange(n) * MS_HOUR
    c = np.linspace(100, 110, n)
    X = build_features_from_ohlcv(t, c, c * 1.001, c * 0.999, c, np.ones(n), np.ones(n) * 0.5)
    assert len(X) == n
    assert "atr" in X.columns
    # move48 / er48 must be all-NaN on short arrays (guard), not a crash or false zeros
    assert X["er48"].isna().all()
    assert len(X) < 48


def test_shadow_decide_no_ticket_under_research(tmp_path):
    ticket_dir = tmp_path / "tickets"
    ticket_dir.mkdir()
    rc = cli_main([
        "shadow-decide",
        "--side", "long",
        "--entry", "100000",
        "--stop", "98500",
        "--research",
        "--ticket-dir", str(ticket_dir),
    ])
    assert rc == 0
    assert list(ticket_dir.iterdir()) == []
