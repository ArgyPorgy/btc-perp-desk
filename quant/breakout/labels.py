"""Triple-barrier labeling with stop-first fill order on ambiguous candles."""
from __future__ import annotations

from typing import Iterable, Optional, Sequence, Tuple, Union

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
    stop_first: bool = True,
) -> pd.DataFrame:
    """Label each event with net R, gross R, MAE, exit index, cost in R.

    When a single candle touches both stop and target, the stop wins if
    stop_first=True (conservative, matches paper_desk.py and the audit).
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
            rows.append((np.nan,) * 5)
            continue
        stop = e - s * risk
        tp = e + s * rr * risk
        mae = 0.0
        R = None
        k_end = i + horizon
        for j in range(i + 1, i + horizon + 1):
            adverse = (e - L[j]) * s / risk if s == 1 else (H[j] - e) * (-s) / risk
            # unified: adverse excursion in R
            if s == 1:
                adverse = (e - L[j]) / risk
            else:
                adverse = (H[j] - e) / risk
            mae = max(mae, adverse)
            hit_stop = L[j] <= stop if s == 1 else H[j] >= stop
            hit_tp = H[j] >= tp if s == 1 else L[j] <= tp
            if hit_stop and hit_tp:
                if stop_first:
                    R = -1.0
                    k_end = j
                    mae = max(mae, 1.0)
                    break
                R = rr
                k_end = j
                break
            if hit_stop:
                R = -1.0
                k_end = j
                mae = max(mae, 1.0)
                break
            if hit_tp:
                R = rr
                k_end = j
                break
        if R is None:
            R = (C[i + horizon] - e) * s / risk
            k_end = i + horizon
        cost = 2.0 * cost_side * e / risk
        rows.append((R - cost, R, min(mae, 1.0) + cost / 2.0, k_end, cost))
    return pd.DataFrame(
        rows, columns=["R", "R_gross", "mae_R", "j_exit", "cost_R"], index=list(idx)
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
) -> pd.DataFrame:
    cost_side = 0.0006
    if costs is not None:
        cost_side = costs.fee_per_side + costs.slippage_per_side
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
        stop_first=stop_first,
    )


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
    # time / end of path
    last = closes[-1] if closes else entry
    return "time", (last - entry) * side / risk
