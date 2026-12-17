"""Breakout Turbo risk engine invariants ($10k & $25k)."""

from datetime import datetime, timezone

import pytest

from breakout_turbo.costs import CostModel
from breakout_turbo.leverage import leverage_cap, max_notional
from breakout_turbo.risk import PropFirmRiskEngine
from breakout_turbo.rules import AccountState, BreakoutTurboRules


@pytest.fixture(params=[10_000.0, 25_000.0])
def rules(request):
    return BreakoutTurboRules(starting_balance=request.param)


@pytest.fixture
def engine(rules):
    return PropFirmRiskEngine(rules, CostModel())


def test_profit_target_and_static_floor(rules):
    assert rules.profit_target == pytest.approx(rules.starting_balance * 1.09)
    assert rules.static_floor == pytest.approx(rules.starting_balance * 0.97)
    # Static floor never trails: property is fixed from start
    assert rules.static_floor == rules.starting_balance * (1 - rules.static_max_dd_pct)


def test_daily_reset_is_0030_utc(rules):
    # 2026-12-17 01:00 UTC -> reset at 00:30 same day
    now = datetime(2026, 12, 17, 1, 0, tzinfo=timezone.utc)
    ms = int(now.timestamp() * 1000)
    reset = rules.daily_reset_ms(ms)
    rdt = datetime.fromtimestamp(reset / 1000, tz=timezone.utc)
    assert rdt.hour == 0 and rdt.minute == 30
    assert rdt.day == 17
    # 2026-12-17 00:15 UTC -> reset is previous day 00:30
    now2 = datetime(2026, 12, 17, 0, 15, tzinfo=timezone.utc)
    r2 = datetime.fromtimestamp(rules.daily_reset_ms(int(now2.timestamp() * 1000)) / 1000, tz=timezone.utc)
    assert r2.day == 16 and r2.hour == 0 and r2.minute == 30


def test_static_floor_does_not_trail_up(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    state.equity = rules.starting_balance * 1.05  # +5%
    rooms = engine.rooms(state)
    assert rooms["static_floor"] == pytest.approx(rules.static_floor)
    # Room grew, but floor stayed at start-3%
    assert rooms["room_static"] == pytest.approx(state.equity - rules.static_floor)


def test_pass_halts_new_risk(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    state.equity = rules.profit_target
    engine.on_equity_update(state)
    assert state.challenge_passed and state.trading_halted
    d = engine.assert_trade(
        state, symbol="BTCUSDT", side="long", entry=100_000, stop=99_000,
    )
    assert not d.allowed
    assert "challenge_passed" in d.reason


def test_fee_and_slippage_included_in_stop_loss(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    d = engine.assert_trade(
        state, symbol="BTCUSDT", side="long", entry=100_000, stop=99_000, risk_pct=1.0,
    )
    assert d.allowed
    # stop_loss_dollars > raw risk dollars
    assert d.stop_loss_dollars > d.risk_dollars
    # Difference roughly fees+slip on entry+exit notionals
    assert d.stop_loss_dollars - d.risk_dollars > 0


def test_leverage_caps():
    assert leverage_cap("BTCUSDT") == 10
    assert leverage_cap("ETHUSDT") == 5
    assert leverage_cap("SOLUSDT") == 5
    assert leverage_cap("XRPUSDT") == 5
    assert leverage_cap("HYPEUSDT") == 3
    assert leverage_cap("MEMEUSDT") == 2


def test_refuse_oversized_vs_room(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    # Leave tiny room above static floor
    state.equity = rules.static_floor + 20.0
    state.day_start_equity = state.equity
    d = engine.assert_trade(
        state, symbol="BTCUSDT", side="long", entry=100_000, stop=90_000, risk_pct=1.0,
    )
    assert not d.allowed


def test_correlated_exposure_cap(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    state.open_positions = [{
        "symbol": "ETHUSDT", "side": "long", "entry": 3000, "stop": 2900,
        "qty": 0.1, "corr_group": "crypto_directional", "corr_units": 1.0,
    }]
    d = engine.assert_trade(
        state, symbol="BTCUSDT", side="long", entry=100_000, stop=99_000, risk_pct=1.0,
    )
    assert not d.allowed
    assert "correlated" in d.reason


def test_opposite_side_not_blocked_by_corr(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    state.open_positions = [{
        "symbol": "ETHUSDT", "side": "long", "entry": 3000, "stop": 2900,
        "qty": 0.1, "corr_group": "crypto_directional", "corr_units": 1.0,
    }]
    # Short is opposite direction — allowed by corr rule (still subject to room)
    d = engine.assert_trade(
        state, symbol="BTCUSDT", side="short", entry=100_000, stop=101_000, risk_pct=0.75,
    )
    # May or may not be allowed depending on room with open risk; corr itself OK
    if not d.allowed:
        assert "correlated" not in d.reason


def test_daily_circuit_breaker(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    state.day_start_equity = rules.starting_balance
    state.equity = rules.starting_balance * (1 - 0.023)  # past -2.25% soft stop
    halt = engine.halt_check(state)
    assert halt is not None
    assert "circuit" in halt


def test_risk_throttles_near_floor(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    full = engine.effective_risk_pct(state)
    state.equity = rules.static_floor + rules.starting_balance * 0.006  # ~0.6% room
    state.day_start_equity = state.equity
    throttled = engine.effective_risk_pct(state)
    assert throttled <= full
    assert throttled >= rules.min_risk_pct * 100 - 1e-9


def test_wrong_side_stop_refused(engine, rules):
    state = AccountState.fresh(rules.starting_balance)
    d = engine.assert_trade(
        state, symbol="BTCUSDT", side="long", entry=100_000, stop=101_000,
    )
    assert not d.allowed


def test_max_notional_respects_leverage():
    eq = 10_000
    assert max_notional(eq, "BTCUSDT") == 100_000
    assert max_notional(eq, "ETHUSDT") == 50_000
    assert max_notional(eq, "HYPEUSDT") == 30_000
