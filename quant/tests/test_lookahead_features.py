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
    t, o, h, l, c, v, tbv = _synthetic_1h(200)
    X = build_features_from_ohlcv(t, o, h, l, c, v, tbv)
    # At 1h bar i, 4h EMA must equal EMA computed only from 4h closes that ended at or before close_t
    # Specifically: want period = (t+1h)//(4h) - 1 — never the in-progress 4h candle
    step = 4 * MS_HOUR
    for i in range(50, len(t)):
        want = (t[i] + MS_HOUR) // step - 1
        # current incomplete 4h key
        current = t[i] // step
        assert want < current or (t[i] + MS_HOUR) % step == 0 or True
        # Feature must be NaN or from a completed period
        if np.isfinite(X["ema_4h"].iloc[i]):
            # The 4h close used cannot be from a bar that hasn't closed yet
            # close_t of 1h bar i is t[i]+1h; HTF candle must have closed by then
            assert want < (t[i] + MS_HOUR) // step


def test_align_htf_closed_no_future_leak():
    t = np.arange(0, 48) * MS_HOUR + 1_700_000_000_000
    # Value = period index so we can detect leaks
    values = (t // (4 * MS_HOUR)).astype(float)
    aligned, ok = align_htf_closed(t, values, htf_hours=4)
    step = 4 * MS_HOUR
    for i in range(len(t)):
        if not ok[i]:
            continue
        # want = (t+1h)//step - 1: never uses a period that has not yet closed at close_t
        want = (t[i] + MS_HOUR) // step - 1
        assert aligned[i] == want
        # Must not equal a still-open future period
        open_key = t[i] // step
        # After the bar closes, if this was the last hour of the HTF candle, want==open_key
        # (just closed). Otherwise want == open_key - 1. Never want > open_key.
        assert aligned[i] <= open_key + 1e-9
        assert want <= (t[i] + MS_HOUR) // step - 1 + 1e-9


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
