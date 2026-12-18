"""Purged & embargoed walk-forward split integrity tests."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from breakout.cv import (
    assert_no_label_leakage,
    fit_indices_for_fold,
    purged_train_mask,
    quarterly_walk_forward,
)
from breakout.data import MS_HOUR


def _events(n=500, horizon_h=48, start="2021-01-01"):
    t0 = int(pd.Timestamp(start, tz="UTC").value // 10**6)
    # events every 4h
    start_ms = t0 + np.arange(n) * 4 * MS_HOUR
    end_ms = start_ms + horizon_h * MS_HOUR
    return start_ms.astype(np.int64), end_ms.astype(np.int64)


def test_purged_mask_excludes_overlapping_labels():
    start_ms, end_ms = _events(100)
    test_start = start_ms[50]
    embargo = 24 * MS_HOUR
    mask = purged_train_mask(start_ms, end_ms, int(test_start), embargo_ms=embargo)
    # Any train event must end before test_start - embargo
    assert np.all(end_ms[mask] < test_start - embargo)
    # Events whose labels still open near test_start must be excluded
    assert not mask[50]  # itself
    # An event that started well before but ends after cutoff is excluded
    for i in range(len(start_ms)):
        if end_ms[i] >= test_start - embargo:
            assert mask[i] is False or mask[i] == False


def test_assert_no_label_leakage_raises():
    start_ms, end_ms = _events(80)
    tr = np.arange(0, 60)
    te = np.arange(50, 70)  # overlap indices + label overlap
    with pytest.raises(AssertionError):
        assert_no_label_leakage(tr, te, start_ms, end_ms, embargo_ms=24 * MS_HOUR)


def test_walk_forward_folds_have_no_leakage():
    # ~5.5 years of 4h events so quarterly OOS blocks are populated
    start_ms, end_ms = _events(12_000, start="2020-01-01")
    embargo_h = 24.0
    folds = list(
        quarterly_walk_forward(
            start_ms,
            end_ms,
            first_test="2022-07-01",
            last_test_end="2025-01-01",
            embargo_hours=embargo_h,
            min_test=5,
        )
    )
    assert len(folds) >= 2
    for f in folds:
        assert_no_label_leakage(
            f.train_idx,
            f.test_idx,
            start_ms,
            end_ms,
            embargo_ms=int(embargo_h * MS_HOUR),
        )
        # Also calib purged from train_idx already; train ends before test
        assert end_ms[f.train_idx].max() < f.test_start_ms - int(embargo_h * MS_HOUR)
        assert start_ms[f.test_idx].min() >= f.test_start_ms
        assert start_ms[f.test_idx].max() < f.test_end_ms
        # No index overlap
        assert len(set(f.train_idx) & set(f.test_idx)) == 0


def test_calib_slice_does_not_overlap_fit_labels():
    start_ms, end_ms = _events(10_000, start="2020-01-01")
    folds = list(
        quarterly_walk_forward(
            start_ms,
            end_ms,
            first_test="2022-07-01",
            last_test_end="2024-01-01",
            embargo_hours=24.0,
            min_test=5,
            calib_frac=0.25,
        )
    )
    embargo = 24 * MS_HOUR
    for f in folds:
        if len(f.calib_idx) == 0 or len(f.train_idx) == 0:
            continue
        calib_start = start_ms[f.calib_idx].min()
        assert np.all(end_ms[f.train_idx] < calib_start - embargo)


def test_none_calibration_fit_union_stays_purged():
    """train ∪ calib is what calibration=none fits, and it must not leak into test."""
    start_ms, end_ms = _events(10_000, start="2020-01-01")
    folds = list(
        quarterly_walk_forward(
            start_ms,
            end_ms,
            first_test="2022-07-01",
            last_test_end="2024-01-01",
            embargo_hours=24.0,
            min_test=5,
        )
    )
    assert folds
    embargo = 24 * MS_HOUR
    for f in folds:
        fit = fit_indices_for_fold(f, calibration="none")
        assert set(f.train_idx.tolist()).issubset(set(fit.tolist()))
        assert set(f.calib_idx.tolist()).issubset(set(fit.tolist()))
        assert len(set(fit.tolist()) & set(f.test_idx.tolist())) == 0
        assert_no_label_leakage(fit, f.test_idx, start_ms, end_ms, embargo_ms=embargo)
        assert np.array_equal(fit_indices_for_fold(f, calibration="platt"), np.asarray(f.train_idx))
