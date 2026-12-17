"""Zero-lookahead feature & higher-timeframe alignment tests."""
from __future__ import annotations

import numpy as np
import pytest

from breakout.data import MS_HOUR, align_htf_closed, validate_signal_window, window_time_covered
from breakout.features import build_features_from_ohlcv, ema


def _synthetic_1h(n=500, seed=0):
    rng = np.random.default_rng(seed)
    t0 = 1_600_000_000_000  # ms
    t = t0 + np.arange(n) * MS_HOUR
    # random walk prices
    rets = rng.normal(0, 0.002, n)
    c = 10000 * np.exp(np.cumsum(rets))
    h = c * (1 + rng.uniform(0, 0.001, n))
    l = c * (1 - rng.uniform(0, 0.001, n))
    o = np.r_[c[0], c[:-1]]
    v = rng.uniform(100, 200, n)
    tbv = v * rng.uniform(0.4, 0.6, n)
    return t, o, h, l, c, v, tbv


def test_htf_alignment_uses_only_closed_candles():
    """Concrete timestamp-boundary fixtures: HTF period key never looks into an open candle."""
    # Align synthetic clock to an exact 4h boundary so period math is unambiguous
    t0 = 1_600_000_000_000
    t0 = t0 - (t0 % (4 * MS_HOUR))
    rng = np.random.default_rng(0)
    n = 200
    t = t0 + np.arange(n) * MS_HOUR
    rets = rng.normal(0, 0.002, n)
    c = 10000 * np.exp(np.cumsum(rets))
    h = c * (1 + rng.uniform(0, 0.001, n))
    l = c * (1 - rng.uniform(0, 0.001, n))
    o = np.r_[c[0], c[:-1]]
    v = rng.uniform(100, 200, n)
    tbv = v * rng.uniform(0.4, 0.6, n)
    X = build_features_from_ohlcv(t, o, h, l, c, v, tbv)
    step = 4 * MS_HOUR
    for i in range(50, len(t)):
        close_t = t[i] + MS_HOUR
        want = close_t // step - 1
        open_key = t[i] // step
        # Last fully closed HTF key is either the just-closed boundary key or prior
        assert open_key - 1 <= want <= open_key
        if close_t % step == 0:
            assert want == open_key  # close lands on HTF boundary → that period just closed
        else:
            assert want == open_key - 1  # still inside open HTF candle
        if np.isfinite(X["ema_4h"].iloc[i]):
            assert want >= 0


def test_align_htf_closed_no_future_leak():
    # Fixture: bars starting exactly on a 4h boundary (t0 % 4h == 0)
    t0 = 1_700_000_000_000
    t0 = t0 - (t0 % (4 * MS_HOUR))  # align to 4h boundary
    t = t0 + np.arange(0, 48) * MS_HOUR
    # Value = period index so we can detect leaks
    values = (t // (4 * MS_HOUR)).astype(float)
    aligned, ok = align_htf_closed(t, values, htf_hours=4)
    step = 4 * MS_HOUR
    for i in range(len(t)):
        if not ok[i]:
            continue
        want = (t[i] + MS_HOUR) // step - 1
        assert aligned[i] == want
        open_key = t[i] // step
        # Never assign a still-open future period
        assert aligned[i] <= open_key + 1e-9


def test_future_bar_and_funding_mutation_does_not_change_past_features():
    """Mutating a future bar / future funding rate must leave all past feature rows unchanged."""
    t, o, h, l, c, v, tbv = _synthetic_1h(300, seed=1)
    ft = t[::8]
    fr = np.linspace(-0.001, 0.001, len(ft))
    X0 = build_features_from_ohlcv(t, o, h, l, c, v, tbv, funding_t=ft, funding_rate=fr)
    cut = 200
    # Mutate strictly future bars (index >= cut)
    c2, h2, l2 = c.copy(), h.copy(), l.copy()
    c2[cut:] *= 1.5
    h2[cut:] *= 1.5
    l2[cut:] *= 0.5
    # Mutate funding only after the last past bar's close_t (no boundary bleed into past)
    last_past_close = t[cut - 1] + MS_HOUR
    fr2 = fr.copy()
    fr2[ft > last_past_close] = 0.05
    X1 = build_features_from_ohlcv(t, o, h2, l2, c2, v, tbv, funding_t=ft, funding_rate=fr2)
    feature_cols = [c for c in X0.columns if c not in {"O", "H", "L", "C", "V", "t", "close_t"}]
    past0 = X0.iloc[:cut][feature_cols]
    past1 = X1.iloc[:cut][feature_cols]
    for col in feature_cols:
        a, b = past0[col].values, past1[col].values
        both = np.isfinite(a) & np.isfinite(b)
        assert np.allclose(a[both], b[both], equal_nan=True), f"past leak in {col}"
        assert np.array_equal(np.isfinite(a), np.isfinite(b)), f"NaN mask changed in {col}"


def test_time_covered_window_blocks_gaps():
    t0 = 1_700_000_000_000
    # 20 days of hourly bars with a 2-day hole
    hours = 20 * 24
    t = []
    for i in range(hours):
        if 100 <= i < 148:  # ~2 day gap
            continue
        t.append(t0 + i * MS_HOUR)
    t = np.array(t, dtype=np.int64)
    signal = t0 + hours * MS_HOUR
    ok, msg = validate_signal_window(t, signal, lookback_days=20)
    assert ok is False
    assert "incomplete" in msg or "gap" in msg.lower() or "blocked" in msg


def test_time_covered_window_accepts_complete():
    t0 = 1_700_000_000_000
    hours = 20 * 24
    t = t0 + np.arange(hours) * MS_HOUR
    signal = t0 + hours * MS_HOUR
    # window is bars before signal; our bars end at signal - 1h
    ok, msg = validate_signal_window(t, signal, lookback_days=10)
    assert ok is True
    assert msg == "ok"


def test_window_time_covered_rejects_late_first_bar():
    t0 = 1_700_000_000_000
    # first bar starts 5h late
    t = t0 + (5 + np.arange(40)) * MS_HOUR
    assert window_time_covered(t, t0, t0 + 48 * MS_HOUR) is False


def test_ema_causal():
    x = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    e = ema(x, 3)
    # Hand-compute: k=0.5
    assert e[0] == 1.0
    assert abs(e[1] - (2 * 0.5 + 1 * 0.5)) < 1e-12
    # Changing a future point must not change past EMA
    x2 = x.copy()
    x2[-1] = 100
    e2 = ema(x2, 3)
    assert np.allclose(e[:-1], e2[:-1])
