"""Purged & embargoed walk-forward split integrity tests."""

import numpy as np
import pytest

from breakout_turbo.cv import (
    assert_no_leakage,
    calibration_split,
    expanding_quarterly_folds,
    purged_train_mask,
)
from breakout_turbo.features import H1_MS


def _events(n=2000, start="2021-01-01", horizon_h=48):
    start_ms = int(pd_ts(start))
    close_t = start_ms + np.arange(n) * 4 * H1_MS  # every 4h
    # Label ends horizon_h hours later
    t_exit = close_t + horizon_h * H1_MS
    return close_t, t_exit


def pd_ts(s: str) -> int:
    import pandas as pd
    return pd.Timestamp(s).value // 10**6


def test_purged_mask_excludes_overlapping_labels():
    close_t, t_exit = _events()
    test_start = pd_ts("2023-01-01")
    embargo = 24 * H1_MS
    mask = purged_train_mask(close_t, t_exit, test_start, embargo)
    assert mask.any()
    assert np.all(t_exit[mask] < test_start - embargo)
    # Events still open at test_start must be excluded
    overlapping = t_exit >= test_start - embargo
    assert not np.any(mask & overlapping)


def test_assert_no_leakage_raises_on_overlap():
    close_t = np.array([100, 200, 300, 400], dtype=np.int64)
    t_exit = np.array([150, 250, 350, 450], dtype=np.int64)
    with pytest.raises(AssertionError):
        assert_no_leakage([0, 1, 2], [2, 3], close_t, t_exit, embargo_ms=0)


def test_assert_no_leakage_passes_clean_split():
    close_t = np.array([100, 200, 1000, 1100], dtype=np.int64)
    t_exit = np.array([150, 250, 1050, 1150], dtype=np.int64)
    assert_no_leakage([0, 1], [2, 3], close_t, t_exit, embargo_ms=100)


def test_expanding_quarterly_folds_no_leakage():
    # ~5.5 years of 4h events so quarterly OOS blocks from mid-2022 are populated
    close_t, t_exit = _events(n=12_000, start="2020-01-01", horizon_h=120)
    folds = list(expanding_quarterly_folds(
        close_t, t_exit, start="2022-07-01", end="2025-01-01",
        embargo_hours=24, min_test=10,
    ))
    assert len(folds) >= 4
    prev_train = 0
    for f in folds:
        assert_no_leakage(f.train_idx, f.test_idx, close_t, t_exit, f.embargo_ms)
        assert len(f.train_idx) > 0
        assert len(f.test_idx) > 0
        assert len(np.intersect1d(f.train_idx, f.test_idx)) == 0
        assert len(f.train_idx) >= prev_train  # expanding
        prev_train = len(f.train_idx)


def test_calibration_split_purges_fit_into_cal():
    close_t, t_exit = _events(n=800)
    idx = np.arange(500)
    fit, cal = calibration_split(idx, t_exit, close_t, cal_frac=0.25, embargo_ms=24 * H1_MS)
    assert len(fit) > 0 and len(cal) > 0
    t_cut = close_t[cal[0]]
    assert np.all(t_exit[fit] < t_cut - 24 * H1_MS)
