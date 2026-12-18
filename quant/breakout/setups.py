"""Causal confluence_trend setup filter shared by training and live scoring.

A bar is a setup only from features known at that bar's close:

  Long:  S >= 5,  0.30 <= rng48 <= 0.85, er48 >= 0.20, atr finite
  Short: S <= -5, 0.15 <= rng48 <= 0.70, er48 >= 0.20, atr finite

Those range bounds are the raw-price form of the side-aligned rule
``0.30 <= s_rng48 <= 0.85`` (shorts mirror the 48h range). Event sampling
then keeps a greedy gap of ``min_gap`` bars per symbol (default 12) so
neighbouring triggers are not the same swing. The single-bar predicate does
not apply the gap — live scoring asks only whether this closed bar is in the
training distribution. Nothing here reads a bar after the one being judged.
"""
from __future__ import annotations

from typing import Mapping, Optional, Sequence, Tuple, Union

import numpy as np
import pandas as pd

LONG_S_MIN = 5.0
SHORT_S_MAX = -5.0
ER48_MIN = 0.20
LONG_RNG48 = (0.30, 0.85)
SHORT_RNG48 = (0.15, 0.70)
DEFAULT_MIN_GAP = 12

SideLike = Union[str, int]


def _side_int(side: SideLike) -> int:
    if side in (1, "1", "long", "LONG", "+1"):
        return 1
    if side in (-1, "-1", "short", "SHORT"):
        return -1
    raise ValueError(f"side must be long/+1 or short/-1, got {side!r}")


def _value(row: Mapping, key: str) -> float:
    if key not in row:
        raise KeyError(key)
    return float(row[key])


def is_confluence_trend_setup(row: Mapping, side: SideLike) -> bool:
    """True when this closed bar matches the confluence_trend rule for ``side``.

    Uses only ``S``, ``rng48``, ``er48``, and finite ``atr``. ``min_gap`` is a
    sampling constraint applied by :func:`select_confluence_trend_indices`, not
    by this predicate, so a live bar and a training bar are judged the same way.
    """
    side_i = _side_int(side)
    S = _value(row, "S")
    rng = _value(row, "rng48")
    er = _value(row, "er48")
    atr = _value(row, "atr")
    if not (np.isfinite(S) and np.isfinite(rng) and np.isfinite(er) and np.isfinite(atr)):
        return False
    if er < ER48_MIN:
        return False
    if side_i == 1:
        lo, hi = LONG_RNG48
        return S >= LONG_S_MIN and lo <= rng <= hi
    lo, hi = SHORT_RNG48
    return S <= SHORT_S_MAX and lo <= rng <= hi


def select_confluence_trend_indices(
    X: pd.DataFrame,
    *,
    min_gap: int = DEFAULT_MIN_GAP,
    side: str = "auto",
    start: int = 0,
    end: Optional[int] = None,
    symbol: Optional[Sequence] = None,
) -> Tuple[np.ndarray, np.ndarray]:
    """Greedy causal event indices and sides.

    Bar ``i`` is eligible only from row ``i``. After a trigger on a symbol, the
    next trigger on that symbol must be at least ``min_gap`` bars later. Scan
    order is increasing time, so a future bar cannot create or delete a past
    trigger.
    """
    gap = int(min_gap)
    if gap < 1:
        raise ValueError(f"min_gap must be >= 1, got {min_gap}")
    if side not in ("auto", "long", "short"):
        raise ValueError(f"side must be auto, long, or short, got {side!r}")
    n = len(X)
    start_i = max(0, int(start))
    end_i = n if end is None else min(n, int(end))
    if end_i <= start_i:
        return np.zeros(0, dtype=int), np.zeros(0, dtype=int)

    S = np.asarray(X["S"].to_numpy(), dtype=float)
    rng = np.asarray(X["rng48"].to_numpy(), dtype=float)
    er = np.asarray(X["er48"].to_numpy(), dtype=float)
    atr = np.asarray(X["atr"].to_numpy(), dtype=float)
    if symbol is None and "symbol" in X.columns:
        symbol = X["symbol"].to_numpy()
    syms = None if symbol is None else np.asarray(symbol)
    if syms is not None and len(syms) != n:
        raise ValueError("symbol length must match the feature frame")

    last: dict = {}
    idx: list[int] = []
    sides: list[int] = []
    for i in range(start_i, end_i):
        key = "_" if syms is None else syms[i]
        prev = last.get(key)
        if prev is not None and (i - int(prev)) < gap:
            continue
        row = {"S": S[i], "rng48": rng[i], "er48": er[i], "atr": atr[i]}
        hit = None
        if side in ("auto", "long") and is_confluence_trend_setup(row, 1):
            hit = 1
        elif side in ("auto", "short") and is_confluence_trend_setup(row, -1):
            hit = -1
        if hit is None:
            continue
        idx.append(i)
        sides.append(hit)
        last[key] = i
    return np.asarray(idx, dtype=int), np.asarray(sides, dtype=int)


def model_setup_name(art) -> str:
    """Setup the artifact was trained on, from an explicit field or its notes."""
    explicit = str(getattr(art, "setup", "") or "").strip()
    if explicit and explicit not in ("none", "null"):
        return explicit
    notes = str(getattr(art, "notes", "") or "")
    if "confluence_trend" in notes:
        return "confluence_trend"
    return ""


def model_requires_setup(art) -> bool:
    """True when live entries must sit on the same setup the model was trained on."""
    return model_setup_name(art) == "confluence_trend"
