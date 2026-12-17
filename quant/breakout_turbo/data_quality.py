"""Data-window validators: block signals on incomplete / gapped windows."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

import numpy as np

from .features import H1_MS, window_time_covered


@dataclass
class GapReport:
    ok: bool
    reason: str
    n_bars: int = 0
    first_t: Optional[int] = None
    last_t: Optional[int] = None
    gap_count: int = 0


def find_gaps(bar_times_ms: Sequence[int], bar_ms: int = H1_MS, tol_ms: int = 60_000) -> list[tuple[int, int]]:
    """Return list of (gap_start, gap_end) where consecutive bars jump > bar_ms + tol."""
    t = np.asarray(bar_times_ms, dtype=np.int64)
    if len(t) < 2:
        return []
    gaps = []
    dt = np.diff(t)
    for i, d in enumerate(dt):
        if d > bar_ms + tol_ms:
            gaps.append((int(t[i] + bar_ms), int(t[i + 1])))
    return gaps


def validate_window(
    bar_times_ms: Sequence[int],
    window_start_ms: int,
    window_end_ms: int,
    bar_ms: int = H1_MS,
    allow_gaps: bool = False,
) -> GapReport:
    t = np.asarray(bar_times_ms, dtype=np.int64)
    if not window_time_covered(t, window_start_ms, window_end_ms, bar_ms=bar_ms):
        return GapReport(
            ok=False,
            reason="window_not_time_covered",
            n_bars=int(((t >= window_start_ms) & (t < window_end_ms)).sum()),
            first_t=int(t[0]) if len(t) else None,
            last_t=int(t[-1]) if len(t) else None,
        )
    in_win = t[(t >= window_start_ms) & (t < window_end_ms)]
    gaps = find_gaps(in_win, bar_ms=bar_ms)
    if gaps and not allow_gaps:
        return GapReport(
            ok=False,
            reason=f"gaps_in_window: {len(gaps)}",
            n_bars=len(in_win),
            first_t=int(in_win[0]),
            last_t=int(in_win[-1]),
            gap_count=len(gaps),
        )
    return GapReport(
        ok=True,
        reason="ok",
        n_bars=len(in_win),
        first_t=int(in_win[0]) if len(in_win) else None,
        last_t=int(in_win[-1]) if len(in_win) else None,
        gap_count=len(gaps),
    )


def block_signal_if_incomplete(report: GapReport) -> None:
    if not report.ok:
        raise ValueError(f"signal blocked: {report.reason}")
