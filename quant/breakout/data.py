"""Point-in-time data helpers: gap validation and time-covered windows.

Replaces brittle bar-count checks (setup_scan missed S20 when a day of 1h bars
was missing). Signals are blocked when the required lookback window is incomplete.
"""
from __future__ import annotations

from typing import Optional, Sequence, Tuple

import numpy as np


MS_HOUR = 3_600_000
MS_DAY = 24 * MS_HOUR


def window_time_covered(
    bar_open_ms: Sequence[int],
    window_start_ms: int,
    window_end_ms: int,
    *,
    bar_ms: int = MS_HOUR,
    slack_ms: Optional[int] = None,
) -> bool:
    """True if bars cover [window_start, window_end) in time (not bar count).

    First bar in the window must start within `slack_ms` of window_start
    (default 2 hours for 1h bars — same fix as setup_scan.py 2026-11-04).
    """
    if slack_ms is None:
        slack_ms = 2 * MS_HOUR if bar_ms >= MS_HOUR else bar_ms
    t = np.asarray(bar_open_ms, dtype=np.int64)
    if t.size == 0:
        return False
    mask = (t >= window_start_ms) & (t < window_end_ms)
    if not np.any(mask):
        return False
    first = int(t[mask][0])
    if first > window_start_ms + slack_ms:
        return False
    # Detect internal gaps larger than 1.5x bar length
    win = t[mask]
    if win.size >= 2:
        gaps = np.diff(win)
        if np.any(gaps > int(1.5 * bar_ms)):
            return False
    return True


def find_gaps(
    bar_open_ms: Sequence[int],
    *,
    bar_ms: int = MS_HOUR,
    max_gap_mult: float = 1.5,
) -> np.ndarray:
    """Return indices where a gap larger than max_gap_mult * bar_ms starts."""
    t = np.asarray(bar_open_ms, dtype=np.int64)
    if t.size < 2:
        return np.array([], dtype=np.int64)
    gaps = np.diff(t)
    return np.where(gaps > int(max_gap_mult * bar_ms))[0]


def validate_signal_window(
    bar_open_ms: Sequence[int],
    signal_open_ms: int,
    lookback_days: float,
    *,
    bar_ms: int = MS_HOUR,
) -> Tuple[bool, str]:
    """Block signals on incomplete lookback windows (audit data-gap fix)."""
    start = int(signal_open_ms - lookback_days * MS_DAY)
    ok = window_time_covered(bar_open_ms, start, signal_open_ms, bar_ms=bar_ms)
    if not ok:
        return False, (
            f"incomplete {lookback_days:g}d window before {signal_open_ms}: "
            "gap or missing bars — signal blocked"
        )
    return True, "ok"


def align_htf_closed(
    bar_open_ms: np.ndarray,
    values: np.ndarray,
    *,
    htf_hours: int,
) -> Tuple[np.ndarray, np.ndarray]:
    """Map each 1h bar to the last CLOSED higher-timeframe candle (no look-ahead).

    For a 1h bar opening at t, the HTF candle that closed at or before t+1h
    is the one whose period key is (t+1h)//step - 1.
    Returns (aligned_values, ok_mask).
    """
    t = np.asarray(bar_open_ms, dtype=np.int64)
    v = np.asarray(values, dtype=float)
    step = htf_hours * MS_HOUR
    key = t // step
    uk, first = np.unique(key, return_index=True)
    last = np.r_[first[1:] - 1, len(t) - 1]
    # HTF series at each HTF period (using last 1h bar of that period)
    htf_vals = v[last]
    # For each 1h bar, want the previous completed HTF period
    want = (t + MS_HOUR) // step - 1
    idx = np.searchsorted(uk, want)
    idx = np.clip(idx, 0, len(uk) - 1)
    ok = uk[idx] == want
    # When searchsorted lands past the end, still check equality
    aligned = np.where(ok, htf_vals[idx], np.nan)
    return aligned, ok
