"""Triple-barrier labeling with stop-first fill order (no look-ahead).

Mirrors real execution: if a candle touches both stop and target, the stop
counts (conservative). Costs use Breakout's fee + slippage model.
"""

from __future__ import annotations

from typing import Iterable, Optional, Sequence, Union

import numpy as np
import pandas as pd

from .costs import CostModel, DEFAULT_SLIPPAGE_PER_SIDE, FEE_PER_SIDE


def triple_barrier(
    X: pd.DataFrame,
    idx: Sequence[int],
    side: Sequence[int],
    stop_mult: float = 1.5,
    rr: float = 2.0,
    horizon: int = 48,
    atr_col: str = "atr",
    costs: Optional[CostModel] = None,
) -> pd.DataFrame:
    """Label each event with net R, gross R, MAE, exit index, and cost in R.

    Stop-first: when both barriers trade in the same bar, count the stop.
    """
    costs = costs or CostModel(
        fee_per_side=FEE_PER_SIDE,
        slippage_per_side=DEFAULT_SLIPPAGE_PER_SIDE,
    )
    H = X["H"].values
    L = X["L"].values
    C = X["C"].values
    atr = X[atr_col].values
    n = len(C)
    out = []
    for i, s in zip(idx, side):
        e = C[i]
        risk = stop_mult * atr[i]
        if not np.isfinite(risk) or risk <= 0 or i + horizon >= n:
            out.append((np.nan,) * 5)
            continue
        stop = e - s * risk
        tp = e + s * rr * risk
        mae = 0.0
        R = None
        k_end = i + horizon
        for j in range(i + 1, i + horizon + 1):
            if s == 1:
                adverse = (e - L[j]) / risk
            else:
                adverse = (H[j] - e) / risk
            mae = max(mae, adverse)
            hit_stop = (L[j] <= stop) if s == 1 else (H[j] >= stop)
            hit_tp = (H[j] >= tp) if s == 1 else (L[j] <= tp)
            if hit_stop:
                R = -1.0
                k_end = j
                mae = max(mae, 1.0)
                break  # stop-first when both in one bar
            if hit_tp:
                R = rr
                k_end = j
                break
        if R is None:
            R = (C[i + horizon] - e) * s / risk
        cost = costs.cost_in_R(e, risk, nights_held=0)
        out.append((R - cost, R, min(mae, 1.0) + cost / 2, k_end, cost))
    return pd.DataFrame(
        out,
        columns=["R", "R_gross", "mae_R", "j_exit", "cost_R"],
        index=list(idx),
    )


def label_win(R: Union[np.ndarray, pd.Series]) -> np.ndarray:
    """Binary meta-label: did the trade make money after costs?"""
    return (np.asarray(R, dtype=float) > 0).astype(int)
