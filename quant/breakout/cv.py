"""Purged & embargoed walk-forward cross-validation.

Training rows must have closed their label before the test block starts,
minus an embargo gap. No random k-fold. No test-set tuning.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from .data import MS_HOUR


@dataclass(frozen=True)
class WalkForwardFold:
    fold_id: int
    train_idx: np.ndarray
    test_idx: np.ndarray
    test_start_ms: int
    test_end_ms: int
    calib_idx: np.ndarray  # last portion of train for calibration (purged)


def purged_train_mask(
    event_start_ms: np.ndarray,
    event_end_ms: np.ndarray,
    test_start_ms: int,
    *,
    embargo_ms: int,
) -> np.ndarray:
    """Train events whose labels fully end before test_start - embargo."""
    cutoff = test_start_ms - embargo_ms
    return np.asarray(event_end_ms, dtype=np.int64) < cutoff


def assert_no_label_leakage(
    train_idx: Sequence[int],
    test_idx: Sequence[int],
    event_start_ms: np.ndarray,
    event_end_ms: np.ndarray,
    *,
    embargo_ms: int,
) -> None:
    """Raise AssertionError if any train label overlaps a test event (+ embargo)."""
    if len(train_idx) == 0 or len(test_idx) == 0:
        return
    tr = np.asarray(train_idx, dtype=int)
    te = np.asarray(test_idx, dtype=int)
    te_start = event_start_ms[te].min()
    # Every train event must end before te_start - embargo
    if np.any(event_end_ms[tr] >= te_start - embargo_ms):
        bad = tr[event_end_ms[tr] >= te_start - embargo_ms]
        raise AssertionError(
            f"label leakage: {len(bad)} train events end inside test embargo window"
        )
    # No shared indices
    if set(tr.tolist()) & set(te.tolist()):
        raise AssertionError("train and test index sets overlap")


def quarterly_walk_forward(
    event_start_ms: np.ndarray,
    event_end_ms: np.ndarray,
    *,
    first_test: str = "2022-07-01",
    last_test_end: str = "2027-01-01",
    embargo_hours: float = 24.0,
    min_test: int = 1,
    calib_frac: float = 0.25,
) -> Iterator[WalkForwardFold]:
    """Expanding train, quarterly test blocks, purged + embargoed."""
    embargo_ms = int(embargo_hours * MS_HOUR)
    qs = [int(d.value // 10**6) for d in pd.date_range(first_test, last_test_end, freq="QS", tz="UTC")]
    event_start_ms = np.asarray(event_start_ms, dtype=np.int64)
    event_end_ms = np.asarray(event_end_ms, dtype=np.int64)
    fold_id = 0
    for k in range(len(qs) - 1):
        t0, t1 = qs[k], qs[k + 1]
        te = np.where((event_start_ms >= t0) & (event_start_ms < t1))[0]
        if len(te) < min_test:
            continue
        tr = np.where(purged_train_mask(event_start_ms, event_end_ms, t0, embargo_ms=embargo_ms))[0]
        if len(tr) < 10:
            continue
        assert_no_label_leakage(
            tr, te, event_start_ms, event_end_ms, embargo_ms=embargo_ms
        )
        # Calibration slice: last calib_frac of train by time, purged from fit set
        ntr = len(tr)
        cut = max(1, int(ntr * (1.0 - calib_frac)))
        # Sort train by start time for a temporal calib split
        order = np.argsort(event_start_ms[tr])
        tr_sorted = tr[order]
        fit_idx = tr_sorted[:cut]
        calib_idx = tr_sorted[cut:]
        # Purge fit labels that overlap calib start
        if len(calib_idx):
            calib_start = event_start_ms[calib_idx].min()
            fit_idx = fit_idx[
                purged_train_mask(
                    event_start_ms[fit_idx],
                    event_end_ms[fit_idx],
                    int(calib_start),
                    embargo_ms=embargo_ms,
                )
            ]
        yield WalkForwardFold(
            fold_id=fold_id,
            train_idx=fit_idx,
            test_idx=te,
            test_start_ms=t0,
            test_end_ms=t1,
            calib_idx=calib_idx,
        )
        fold_id += 1


def fit_indices_for_fold(fold: WalkForwardFold, *, calibration: str) -> np.ndarray:
    """Rows the fold logistic is fit on.

    ``calibration='none'`` fits on ``train_idx ∪ calib_idx``. Both pieces are
    already purged and embargoed against ``test_idx``. Platt and isotonic fit
    the logistic on ``train_idx`` only and reserve ``calib_idx`` for the calibrator.
    """
    train = np.asarray(fold.train_idx, dtype=int)
    if calibration != "none":
        return train
    calib = np.asarray(fold.calib_idx, dtype=int)
    if len(calib) == 0:
        return train
    if len(train) == 0:
        return np.unique(calib)
    return np.unique(np.concatenate([train, calib]))


def folds_to_list(**kwargs) -> List[WalkForwardFold]:
    return list(quarterly_walk_forward(**kwargs))
