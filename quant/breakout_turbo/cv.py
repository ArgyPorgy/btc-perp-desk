"""Purged & embargoed walk-forward cross-validation.

Training rows must have fully closed their triple-barrier label before the
test block starts, minus an embargo gap. Never tune on the test set.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterator, Optional, Sequence

import numpy as np
import pandas as pd

from .features import H1_MS


@dataclass(frozen=True)
class WalkForwardFold:
    fold_id: int
    train_idx: np.ndarray
    test_idx: np.ndarray
    test_start_ms: int
    test_end_ms: int
    embargo_ms: int


def purged_train_mask(
    event_start_ms: np.ndarray,
    event_end_ms: np.ndarray,
    test_start_ms: int,
    embargo_ms: int,
) -> np.ndarray:
    """Train events whose labels finish before test_start - embargo.

    Also excludes any event whose [start, end] interval overlaps the test
    window (purging), which the end-time check already covers when end is the
    label close time.
    """
    cutoff = test_start_ms - embargo_ms
    return event_end_ms < cutoff


def assert_no_leakage(
    train_idx: Sequence[int],
    test_idx: Sequence[int],
    event_start_ms: np.ndarray,
    event_end_ms: np.ndarray,
    embargo_ms: int,
) -> None:
    """Raise if any train label overlaps a test event (start − embargo)."""
    if len(train_idx) == 0 or len(test_idx) == 0:
        return
    tr = np.asarray(train_idx)
    te = np.asarray(test_idx)
    # No shared indices
    if len(np.intersect1d(tr, te)):
        raise AssertionError("train/test index overlap")
    test_starts = event_start_ms[te]
    t0, t1 = test_starts.min(), event_start_ms[te].max()
    # Every train label must end before the earliest test start minus embargo
    if np.any(event_end_ms[tr] >= t0 - embargo_ms):
        raise AssertionError("train label overlaps test window (embargo violation)")
    # No train event starts inside the test block
    if np.any((event_start_ms[tr] >= t0) & (event_start_ms[tr] <= t1)):
        raise AssertionError("train event starts inside test block")


def expanding_quarterly_folds(
    event_start_ms: np.ndarray,
    event_end_ms: np.ndarray,
    start: str = "2022-07-01",
    end: str = "2027-01-01",
    embargo_hours: int = 24,
    min_test: int = 50,
) -> Iterator[WalkForwardFold]:
    """Yield expanding purged folds with quarterly test blocks."""
    embargo_ms = embargo_hours * H1_MS
    qs = np.array([
        int(pd.Timestamp(d).value // 10**6)
        for d in pd.date_range(start, end, freq="QS")
    ])
    for k in range(len(qs) - 1):
        t0, t1 = qs[k], qs[k + 1]
        te = np.where((event_start_ms >= t0) & (event_start_ms < t1))[0]
        if len(te) < min_test:
            continue
        tr = np.where(purged_train_mask(event_start_ms, event_end_ms, t0, embargo_ms))[0]
        assert_no_leakage(tr, te, event_start_ms, event_end_ms, embargo_ms)
        yield WalkForwardFold(
            fold_id=k,
            train_idx=tr,
            test_idx=te,
            test_start_ms=int(t0),
            test_end_ms=int(t1),
            embargo_ms=embargo_ms,
        )


def calibration_split(
    train_idx: np.ndarray,
    event_end_ms: np.ndarray,
    event_start_ms: np.ndarray,
    cal_frac: float = 0.25,
    embargo_ms: int = 24 * H1_MS,
) -> tuple[np.ndarray, np.ndarray]:
    """Split train into fit / calibration by time; purge fit labels into cal."""
    n = len(train_idx)
    cut = int(n * (1.0 - cal_frac))
    if cut < 10 or n - cut < 5:
        return train_idx, np.array([], dtype=int)
    t_cut = event_start_ms[train_idx[cut]]
    fit = train_idx[:cut][event_end_ms[train_idx[:cut]] < t_cut - embargo_ms]
    cal = train_idx[cut:]
    return fit, cal
