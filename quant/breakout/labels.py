"""Triple-barrier labeling with stop-first fill order on ambiguous candles.

Binary label convention (meta-labeling):
  y = 1  iff the take-profit barrier is hit BEFORE the stop AND before the
           vertical (time) barrier.
  y = 0  for stop-outs AND time-barrier timeouts (conservative).

This makes p_win = P(hit TP), so E[R] = p*(rr-c)-(1-p)*(1+c) never overstates
edge by treating timeouts as partial wins. Documented for train/score/build-events.
"""
from __future__ import annotations

from typing import Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from .costs import CostModel


def triple_barrier(
    H: np.ndarray,
    L: np.ndarray,
    C: np.ndarray,
    idx: Sequence[int],
    side: Sequence[int],
    *,
    atr: np.ndarray,
    stop_mult: float = 1.5,
    rr: float = 2.0,
    horizon: int = 48,
    cost_side: float = 0.0006,
    daily_swap_pct: float = 0.00033,
    bar_hours: float = 1.0,
    stop_first: bool = True,
) -> pd.DataFrame:
    """Label each event with net R, gross R, MAE, exit index, cost in R, hit_tp.

    When a single candle touches both stop and target, the stop wins if
    stop_first=True (conservative, matches paper_desk.py and the audit).

    Cost includes round-trip fee+slip (2 * cost_side) plus Breakout daily swap
    accrued over holding nights (ceil(hold_hours/24)).
    """
    H, L, C, atr = map(lambda a: np.asarray(a, dtype=float), (H, L, C, atr))
    n = len(C)
    rows = []
    for i, s in zip(idx, side):
        i = int(i)
        s = int(s)
        e = C[i]
        risk = stop_mult * atr[i]
        if not np.isfinite(risk) or risk <= 0 or i + horizon >= n:
            rows.append((np.nan,) * 7)
            continue
        stop = e - s * risk
        tp = e + s * rr * risk
        mae = 0.0
        R = None
        hit_tp = 0
        k_end = i + horizon
        for j in range(i + 1, i + horizon + 1):
            if s == 1:
                adverse = (e - L[j]) / risk
            else:
                adverse = (H[j] - e) / risk
            mae = max(mae, float(adverse))
            hit_stop = L[j] <= stop if s == 1 else H[j] >= stop
            hit_target = H[j] >= tp if s == 1 else L[j] <= tp
            if hit_stop and hit_target:
                if stop_first:
                    R = -1.0
                    k_end = j
                    mae = max(mae, 1.0)
                    hit_tp = 0
                    break
                R = rr
                k_end = j
                hit_tp = 1
                break
            if hit_stop:
                R = -1.0
                k_end = j
                mae = max(mae, 1.0)
                hit_tp = 0
                break
            if hit_target:
                R = rr
                k_end = j
                hit_tp = 1
                break
        if R is None:
            # Vertical barrier timeout: R = mark-to-market; y stays 0 (hit_tp=0)
            R = (C[i + horizon] - e) * s / risk
            k_end = i + horizon
            hit_tp = 0
        hold_bars = max(1, k_end - i)
        hold_hours = hold_bars * bar_hours
        import math

        nights = float(math.ceil(hold_hours / 24.0)) if hold_hours > 0 else 0.0
        fee_slip = 2.0 * cost_side * e / risk
        swap_r = (daily_swap_pct * nights * e) / risk if nights else 0.0
        cost = fee_slip + swap_r
        rows.append((R - cost, R, min(mae, 1.0) + cost / 2.0, k_end, cost, int(hit_tp), nights))
    return pd.DataFrame(
        rows,
        columns=["R", "R_gross", "mae_R", "j_exit", "cost_R", "hit_tp", "nights"],
        index=list(idx),
    )


def triple_barrier_from_frame(
    X: pd.DataFrame,
    idx: Sequence[int],
    side: Sequence[int],
    *,
    stop_mult: float = 1.5,
    rr: float = 2.0,
    horizon: int = 48,
    atr_col: str = "atr",
    costs: Optional[CostModel] = None,
    stop_first: bool = True,
    bar_hours: float = 1.0,
) -> pd.DataFrame:
    cost_side = 0.0006
    daily_swap = 0.00033
    if costs is not None:
        cost_side = costs.fee_per_side + costs.slippage_per_side
        daily_swap = costs.daily_swap_pct
    return triple_barrier(
        X["H"].values,
        X["L"].values,
        X["C"].values,
        idx,
        side,
        atr=X[atr_col].values,
        stop_mult=stop_mult,
        rr=rr,
        horizon=horizon,
        cost_side=cost_side,
        daily_swap_pct=daily_swap,
        bar_hours=bar_hours,
        stop_first=stop_first,
    )


def label_y_hit_tp(hit_tp: np.ndarray) -> np.ndarray:
    """y = 1 iff TP hit before stop and before vertical barrier; else 0."""
    return np.asarray(hit_tp, dtype=int)


def resolve_path_stop_first(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    entry: float,
    stop: float,
    target: float,
    side: int,
) -> Tuple[str, float]:
    """Walk a path of candles; on dual-touch bars, stop wins."""
    risk = abs(entry - stop)
    if risk <= 0:
        return "invalid", 0.0
    for h, l, c in zip(highs, lows, closes):
        hit_stop = l <= stop if side == 1 else h >= stop
        hit_tp = h >= target if side == 1 else l <= target
        if hit_stop:
            return "stop", -1.0
        if hit_tp:
            return "target", abs(target - entry) / risk
    last = closes[-1] if closes else entry
    return "time", (last - entry) * side / risk
