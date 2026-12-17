"""Breakout Turbo risk engine invariants ($10k & $25k)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from breakout.config import BreakoutTurboConfig, TURBO_10K, TURBO_25K, leverage_cap
from breakout.costs import CostModel, expectancy_net
from breakout.risk import (
    AccountState,
    OpenPosition,
    PropRiskEngine,
    RiskRejectReason,
    TradeProposal,
    assert_static_floor_never_trails,
    daily_reset_ms,
)


@pytest.mark.parametrize("cfg", [TURBO_10K, TURBO_25K])
def test_profit_target_and_static_floor(cfg):
    assert cfg.profit_target_equity == pytest.approx(cfg.start_balance * 1.09)
    assert cfg.static_floor == pytest.approx(cfg.start_balance * 0.97)
    if cfg.start_balance == 10_000:
        assert cfg.profit_target_equity == 10_900
        assert cfg.static_floor == 9_700
        if cfg.start_balance == 25_000:
            assert cfg.profit_target_equity == pytest.approx(27_250)
            assert cfg.static_floor == pytest.approx(24_250)


def test_static_floor_never_trails_up():
    start = 10_000.0
    floor_at_start = assert_static_floor_never_trails(start, 3.0, peak_equity=start)
    floor_at_peak = assert_static_floor_never_trails(start, 3.0, peak_equity=12_000.0)
    assert floor_at_start == floor_at_peak == 9_700.0


def test_daily_reset_is_0030_utc_not_midnight():
    # 2026-12-17 00:10 UTC → reset should be previous day 00:30
    dt = datetime(2026, 12, 17, 0, 10, tzinfo=timezone.utc)
    ms = int(dt.timestamp() * 1000)
    reset = daily_reset_ms(ms, hour=0, minute=30)
    reset_dt = datetime.fromtimestamp(reset / 1000, tz=timezone.utc)
    assert reset_dt.hour == 0 and reset_dt.minute == 30
    assert reset_dt.day == 16
    # 2026-12-17 00:30 exactly → today's reset
    dt2 = datetime(2026, 12, 17, 0, 30, tzinfo=timezone.utc)
    reset2 = daily_reset_ms(int(dt2.timestamp() * 1000), hour=0, minute=30)
    reset2_dt = datetime.fromtimestamp(reset2 / 1000, tz=timezone.utc)
    assert reset2_dt.day == 17 and reset2_dt.hour == 0 and reset2_dt.minute == 30
    # Config default
    assert TURBO_10K.daily_reset_minute_utc == 30
    assert TURBO_10K.daily_reset_hour_utc == 0


@pytest.mark.parametrize("cfg", [TURBO_10K, TURBO_25K])
def test_pass_halts_new_risk(cfg):
    eng = PropRiskEngine(cfg)
    state = AccountState(
        start_balance=cfg.start_balance,
        equity=cfg.profit_target_equity,
        balance_at_daily_reset=cfg.start_balance,
    )
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100000, stop=98500, p_win=0.5),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.CHALLENGE_PASSED


@pytest.mark.parametrize("cfg", [TURBO_10K, TURBO_25K])
def test_fees_and_slippage_included_in_room_check(cfg):
    eng = PropRiskEngine(cfg)
    state = AccountState(
        start_balance=cfg.start_balance,
        equity=cfg.start_balance,
        balance_at_daily_reset=cfg.start_balance,
    )
    # Tiny remaining room via equity near daily floor
    # Put equity just barely above floors
    state.equity = cfg.static_floor + 50  # only $50 room to static
    state.balance_at_daily_reset = state.equity
    d = eng.evaluate(
        state,
        TradeProposal(
            symbol="BTCUSDT",
            side="long",
            entry=100000,
            stop=99000,  # 1%
            risk_pct=1.0,
            p_win=0.55,
        ),
    )
    # $50 room cannot fit 1% of 10k/25k dollar risk + fees
    assert d.allowed is False
    assert d.reason in {
        RiskRejectReason.OVERSIZED_VS_ROOM,
        RiskRejectReason.OVERSIZED_VS_ROOM_FRAC,
        RiskRejectReason.STATIC_BUFFER,
        RiskRejectReason.DAILY_CIRCUIT_BREAKER,
    }


def test_leverage_caps():
    assert leverage_cap("BTCUSDT") == 10
    assert leverage_cap("ETHUSDT") == 5
    assert leverage_cap("SOLUSDT") == 5
    assert leverage_cap("HYPEUSDT") == 3
    assert leverage_cap("UNKNOWNCOINUSDT") == 2


@pytest.mark.parametrize("cfg", [TURBO_10K, TURBO_25K])
def test_fractional_risk_not_full_port(cfg):
    eng = PropRiskEngine(cfg)
    state = AccountState(
        start_balance=cfg.start_balance,
        equity=cfg.start_balance,
        balance_at_daily_reset=cfg.start_balance,
    )
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100_000, stop=98_500, p_win=0.5),
    )
    assert d.allowed
    # Notional must be << full equity * 10x; dollar risk ≈ 1% of start
    assert d.dollar_risk == pytest.approx(cfg.start_balance * 0.01, rel=0.05)
    assert d.notional < cfg.start_balance * 10  # not full-port at max lev with tiny stop
    # With 1.5% stop, notional = dollar_risk / 0.015
    assert d.notional == pytest.approx(d.dollar_risk / 0.015, rel=0.01)


def test_correlated_exposure_cap():
    cfg = TURBO_10K
    eng = PropRiskEngine(cfg)
    state = AccountState(
        start_balance=10_000,
        equity=10_000,
        balance_at_daily_reset=10_000,
        positions=[
            OpenPosition("ETHUSDT", "long", 3000, 2940, 1.0, is_crypto=True),
        ],
    )
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100000, stop=98500, p_win=0.5),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.CORRELATED_EXPOSURE


def test_external_signal_refused():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(10_000, 10_000, 10_000)
    d = eng.evaluate(
        state,
        TradeProposal(
            symbol="HYPEUSDT",
            side="long",
            entry=20,
            stop=19.7,
            p_win=0.6,
            is_external_signal=True,
        ),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.EXTERNAL_SIGNAL


def test_scalp_quarantined():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(10_000, 10_000, 10_000)
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100000, stop=99500, book="scalp", p_win=0.6),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.SCALP_QUARANTINED


def test_daily_circuit_breaker():
    cfg = TURBO_10K
    eng = PropRiskEngine(cfg)
    # Down 2.3% from daily reset → above 2.25% breaker
    state = AccountState(
        start_balance=10_000,
        equity=9_770,
        balance_at_daily_reset=10_000,
    )
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100000, stop=98500, p_win=0.5),
    )
    assert d.allowed is False
    assert d.reason == RiskRejectReason.DAILY_CIRCUIT_BREAKER


def test_cost_model_breakout_fees():
    c = CostModel.from_config(TURBO_10K)
    assert c.fee_per_side == 0.0004
    assert c.round_trip_pct == pytest.approx(0.0012)  # 0.08% fees + 0.04% slip default
    r_tp, r_sl, cost = c.net_r_targets(100_000, 98_500, rr=2.0)
    assert cost > 0
    assert r_tp < 2.0
    assert r_sl > 1.0
    ev = expectancy_net(0.45, r_tp, r_sl)
    assert isinstance(ev, float)


def test_gold_not_correlated_with_crypto_cap():
    eng = PropRiskEngine(TURBO_10K)
    state = AccountState(
        10_000,
        10_000,
        10_000,
        positions=[OpenPosition("XAUUSDT", "long", 2600, 2580, 1.0, is_crypto=False)],
    )
    d = eng.evaluate(
        state,
        TradeProposal(symbol="BTCUSDT", side="long", entry=100000, stop=98500, p_win=0.5),
    )
    assert d.allowed is True
