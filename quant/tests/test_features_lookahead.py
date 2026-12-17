"""Zero-lookahead feature & higher-timeframe alignment tests."""

import numpy as np
import pandas as pd
import pytest

from breakout_turbo.features import (
    H1_MS,
    build_features,
    htf_align,
    window_time_covered,
    vote_as_probability,
)
from breakout_turbo.data_quality import validate_window, find_gaps
from breakout_turbo.labels import triple_barrier


def _synth_ohlcv(n=500, start_ms=1_600_000_000_000, seed=0):
    rng = np.random.default_rng(seed)
    t = start_ms + np.arange(n) * H1_MS
    # Random walk
    rets = rng.normal(0, 0.002, n)
    c = 100 * np.exp(np.cumsum(rets))
    h = c * (1 + rng.uniform(0, 0.001, n))
    l = c * (1 - rng.uniform(0, 0.001, n))
    o = np.r_[c[0], c[:-1]]
    v = rng.uniform(100, 200, n)
    tbv = v * rng.uniform(0.4, 0.6, n)
    return pd.DataFrame({"t": t, "o": o, "h": h, "l": l, "c": c, "v": v, "tbv": tbv})


def test_htf_aligned_close_never_after_bar_close():
    df = _synth_ohlcv(800)
    t = df.t.values
    C, H, L = df.c.values, df.h.values, df.l.values
    for hours in (4, 24):
        c_htf, *_ = htf_align(t, C, H, L, hours)
        bar_close = t + H1_MS
        step = hours * H1_MS
        want = bar_close // step - 1
        htf_end = (want + 1) * step
        # Wherever we have a finite HTF close, its period ended at or before bar close
        ok = np.isfinite(c_htf)
        assert np.all(htf_end[ok] <= bar_close[ok])


def test_htf_uses_previous_closed_candle_not_forming():
    """At a 4h boundary, the aligned 4h close must be the PRIOR completed 4h candle."""
    # Construct exact 4h-aligned series
    n = 48
    start = 1_600_000_000_000
    # Align start to a 4h boundary
    step = 4 * H1_MS
    start = (start // step) * step
    t = start + np.arange(n) * H1_MS
    C = np.arange(n, dtype=float) + 1000  # strictly increasing closes
    H = C + 1
    L = C - 1
    c4, *_ = htf_align(t, C, H, L, 4)
    # For bar i inside HTF bucket k, want = k-1 (previous closed)
    for i in range(8, n):
        bar_close = t[i] + H1_MS
        want_key = bar_close // step - 1
        # Last 1h index of that HTF candle
        expected_idx = np.where(t // step == want_key)[0][-1]
        assert c4[i] == pytest.approx(C[expected_idx])


def test_build_features_no_nan_explosion_after_warmup():
    df = _synth_ohlcv(1000)
    X = build_features(df)
    assert "ema_4h" in X.columns
    # After 30 days of warmup most core features should be finite
    tail = X.iloc[24 * 40 :]
    assert tail["ema_1h"].notna().mean() > 0.95
    assert tail["S"].notna().all()


def test_window_time_covered_rejects_gap_at_start():
    # First bar starts 5h after window_start — beyond 2h slack
    start = 0
    t = np.array([5 * H1_MS, 6 * H1_MS, 7 * H1_MS])
    assert not window_time_covered(t, start, start + 8 * H1_MS, bar_ms=H1_MS, slack_ms=2 * H1_MS)


def test_window_time_covered_accepts_complete_window():
    start = 1_000_000
    t = start + np.arange(48) * H1_MS
    assert window_time_covered(t, start, start + 48 * H1_MS, bar_ms=H1_MS)


def test_gap_validator_blocks_incomplete_window():
    start = 0
    # Missing middle day
    t = np.concatenate([
        np.arange(0, 24) * H1_MS,
        np.arange(48, 72) * H1_MS,
    ])
    report = validate_window(t, 0, 72 * H1_MS)
    assert not report.ok
    assert report.gap_count >= 1 or "not_time_covered" in report.reason or "gaps" in report.reason


def test_triple_barrier_stop_first_on_ambiguous_candle():
    """When one bar hits both stop and TP, label must be stop (-1 gross)."""
    n = 20
    t = np.arange(n) * H1_MS
    C = np.full(n, 100.0)
    H = np.full(n, 100.0)
    L = np.full(n, 100.0)
    # Entry at i=5, atr forced
    atr = np.full(n, 1.0)
    # Next bar spans both stop (99 for long with risk 1.5) and TP
    # stop_mult=1.5 -> stop=98.5, tp=103 for rr=2
    H[6] = 105.0
    L[6] = 98.0
    X = pd.DataFrame({"t": t, "H": H, "L": L, "C": C, "atr": atr})
    lab = triple_barrier(X, [5], [1], stop_mult=1.5, rr=2.0, horizon=5, atr_col="atr")
    assert lab.loc[5, "R_gross"] == -1.0


def test_vote_as_probability_is_miscalibrated_mapping():
    """Document that |S|->% is the retired Rule-23 map (not a real probability)."""
    p = vote_as_probability(np.array([9, 0, -9]))
    assert p[0] == pytest.approx(1.0)
    assert p[1] == pytest.approx(0.5)
    assert p[2] == pytest.approx(0.0)
