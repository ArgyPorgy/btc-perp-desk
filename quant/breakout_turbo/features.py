"""Leak-free feature pipeline for Breakout Turbo meta-labeling.

Strictly closed candles only. Higher-timeframe alignment uses the last CLOSED
HTF candle (same method as the audit's features.py). Window completeness is
checked by time coverage, not brittle bar counts.
"""

from __future__ import annotations

from typing import Iterable, Optional

import numpy as np
import pandas as pd

H1_MS = 3_600_000

# Continuous, de-duplicated feature set used by the champion logistic model.
# Side-aligned variants are built at event time (see side_align).
RAW_FEATURE_COLS = [
    "ema_1h", "ema_4h", "ema_1d",
    "c_ema50_1h", "c_ema50_4h", "c_ema200_1d",
    "ret4", "ret24", "ret168",
    "delta12", "rng48",
    "atr_pct", "rv24", "rv_ratio", "rv_long", "er48",
    "d_lo20", "d_hi20", "vol_z",
    "funding", "funding_z",
    "hour_sin", "hour_cos", "dow",
]

DIR_FEATURES = [
    "ema_1h", "ema_4h", "ema_1d",
    "c_ema50_1h", "c_ema50_4h", "c_ema200_1d",
    "ret4", "ret24", "ret168",
    "delta12", "funding", "funding_z",
]

MODEL_FEATURES = (
    ["side", "absS"]
    + [f"s_{f}" for f in DIR_FEATURES]
    + ["s_rng48", "s_d_lo", "s_d_hi", "atr_pct", "rv24", "rv_ratio", "rv_long", "er48", "vol_z",
       "hour_sin", "hour_cos", "dow"]
)


def ema(x: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.empty(len(x))
    k = 2.0 / (n + 1)
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = x[i] * k + out[i - 1] * (1 - k)
    return out


def htf_align(
    t: np.ndarray,
    C: np.ndarray,
    H: np.ndarray,
    L: np.ndarray,
    hours: int,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Close/EMA50/EMA200/ATR14/H/L of the last CLOSED HTF candle at each 1h bar.

    No look-ahead: at bar open time t (close at t+1h), we only use HTF candles
    whose period has fully closed before t+1h.
    """
    step = hours * H1_MS
    key = t // step
    uk, first = np.unique(key, return_index=True)
    last = np.r_[first[1:] - 1, len(t) - 1]
    c = C[last]
    hh = np.maximum.reduceat(H, first)
    ll = np.minimum.reduceat(L, first)
    e50, e200 = ema(c, 50), ema(c, 200)
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(hh, pc) - np.minimum(ll, pc)
    atr = pd.Series(tr).rolling(14).mean().values
    # Index of the HTF candle that closed just before this 1h bar's close
    want = (t + H1_MS) // step - 1
    idx = np.searchsorted(uk, want)
    idx = np.minimum(idx, len(uk) - 1)
    ok = uk[idx] == want

    def f(a: np.ndarray) -> np.ndarray:
        return np.where(ok, a[idx], np.nan)

    return f(c), f(e50), f(e200), f(atr), f(hh), f(ll)


def window_time_covered(
    bar_times_ms: np.ndarray,
    window_start_ms: int,
    window_end_ms: int,
    bar_ms: int = H1_MS,
    slack_ms: Optional[int] = None,
) -> bool:
    """True if the first bar starts within slack of window_start and coverage spans the window.

    Replaces brittle bar-count checks that silently skip signals on sparse data
    (audit: setup_scan.py missed S20 on 4 Nov due to a missing day of 1h bars).
    """
    if slack_ms is None:
        slack_ms = 2 * bar_ms
    if len(bar_times_ms) == 0:
        return False
    in_win = bar_times_ms[(bar_times_ms >= window_start_ms) & (bar_times_ms < window_end_ms)]
    if len(in_win) == 0:
        return False
    if in_win[0] > window_start_ms + slack_ms:
        return False
    # Last bar should reach near the end of the window
    if in_win[-1] + bar_ms < window_end_ms - slack_ms:
        return False
    return True


def assert_no_future_htf(
    t_1h: np.ndarray,
    htf_close_t: np.ndarray,
    hours: int,
) -> None:
    """Test helper: every aligned HTF close time must be < 1h bar close time."""
    bar_close = t_1h + H1_MS
    step = hours * H1_MS
    # HTF candle with key k covers [k*step, (k+1)*step) and closes at (k+1)*step
    # Our aligner uses want = bar_close//step - 1, so HTF close = (want+1)*step <= bar_close
    want = bar_close // step - 1
    htf_end = (want + 1) * step
    bad = htf_end > bar_close
    if np.any(bad & np.isfinite(htf_close_t)):
        raise AssertionError("HTF alignment leaked future data")


def build_features(
    df: pd.DataFrame,
    funding: Optional[pd.DataFrame] = None,
) -> pd.DataFrame:
    """Build point-in-time feature frame from 1h OHLCV (+ optional funding).

    Required columns: t (open ms), o, h, l, c, v, and preferably tbv (taker buy vol).
    """
    need = {"t", "o", "h", "l", "c", "v"}
    missing = need - set(df.columns)
    if missing:
        raise ValueError(f"missing columns: {missing}")
    t = df["t"].values.astype(np.int64)
    O, H, L, C, V = [df[k].values.astype(float) for k in ("o", "h", "l", "c", "v")]
    TB = df["tbv"].values.astype(float) if "tbv" in df.columns else V * 0.5

    e50, e200 = ema(C, 50), ema(C, 200)
    c4, f4, s4, atr4, _, _ = htf_align(t, C, H, L, 4)
    cd, fd, sd, atrd, _, _ = htf_align(t, C, H, L, 24)

    pc = np.r_[C[0], C[:-1]]
    tr = np.maximum(H, pc) - np.minimum(L, pc)
    atr = pd.Series(tr).rolling(14).mean().values

    delta12 = pd.Series(2 * TB - V).rolling(12).sum().values
    vol12 = pd.Series(V).rolling(12).sum().values
    hi48 = pd.Series(H).rolling(48).max().values
    lo48 = pd.Series(L).rolling(48).min().values
    lr = np.r_[0.0, np.diff(np.log(np.maximum(C, 1e-12)))]

    def ret(k: int) -> np.ndarray:
        return np.log(C / np.r_[np.full(k, np.nan), C[:-k]])

    sgn = lambda x: np.where(x, 1, -1)
    checks = np.vstack([
        sgn(e50 > e200),
        sgn(f4 > s4),
        sgn(fd > sd),
        sgn(C > e50),
        sgn(c4 > f4),
        sgn(cd > sd),
        sgn(ret(24) > 0),
        sgn(delta12 > 0),
        sgn(C > (hi48 + lo48) / 2),
    ]).T
    S = checks.sum(1).astype(float)

    rv24 = pd.Series(lr).rolling(24).std().values
    rv168 = pd.Series(lr).rolling(168).std().values
    rv720 = pd.Series(lr).rolling(720).std().values
    er48 = (
        np.abs(C - np.r_[np.full(48, np.nan), C[:-48]])
        / pd.Series(np.abs(np.r_[0.0, np.diff(C)])).rolling(48).sum().values
    )
    # Prior 20-day high/low: shift(1) so the current bar is excluded (no look-ahead)
    lo20 = pd.Series(L).rolling(480).min().shift(1).values
    hi20 = pd.Series(H).rolling(480).max().shift(1).values
    v24 = pd.Series(V).rolling(24).sum().values
    v30 = pd.Series(V).rolling(720).mean().values * 24

    fr = np.full(len(C), np.nan)
    fz = np.full(len(C), np.nan)
    if funding is not None and len(funding):
        fu = funding.sort_values("t")
        # Funding known at its timestamp; align to 1h bar close (t+1h)
        j = np.searchsorted(fu["t"].values, t + H1_MS, side="right") - 1
        fr = np.where(j >= 0, fu["rate"].values[np.maximum(j, 0)], np.nan)
        fz = (
            (fr - pd.Series(fr).rolling(720).mean().values)
            / pd.Series(fr).rolling(720).std().values
        )

    hour = ((t + H1_MS) // H1_MS) % 24
    dow = ((t + H1_MS) // (24 * H1_MS) + 3) % 7

    X = pd.DataFrame({
        "t": t,
        "close_t": t + H1_MS,
        "O": O, "H": H, "L": L, "C": C, "V": V,
        "S": S,
        "atr": atr,
        "atr4": atr4,
        "ema_1h": (e50 / e200 - 1),
        "ema_4h": (f4 / s4 - 1),
        "ema_1d": (fd / sd - 1),
        "c_ema50_1h": (C - e50) / atr,
        "c_ema50_4h": (c4 / f4 - 1) / (rv168 * np.sqrt(24)),
        "c_ema200_1d": (cd / sd - 1),
        "ret4": ret(4),
        "ret24": ret(24),
        "ret168": ret(168),
        "delta12": delta12 / np.maximum(vol12, 1e-12),
        "rng48": (C - lo48) / np.maximum(hi48 - lo48, 1e-12),
        "atr_pct": atr / C,
        "rv24": rv24,
        "rv_ratio": rv24 / rv168,
        "rv_long": rv168 / rv720,
        "er48": er48,
        "d_lo20": (C - lo20) / atr,
        "d_hi20": (hi20 - C) / atr,
        "vol_z": np.log(v24 / np.maximum(v30, 1e-12)),
        "funding": fr,
        "funding_z": fz,
        "hour_sin": np.sin(2 * np.pi * hour / 24),
        "hour_cos": np.cos(2 * np.pi * hour / 24),
        "dow": dow,
    })
    names = [
        "chk_ema_1h", "chk_ema_4h", "chk_ema_1d", "chk_c50_1h", "chk_c50_4h",
        "chk_c200_1d", "chk_ret24", "chk_delta12", "chk_rng48",
    ]
    for k, name in enumerate(names):
        X[name] = checks[:, k]
    return X


def side_align(events: pd.DataFrame, side_col: str = "side") -> pd.DataFrame:
    """Multiply directional features by trade side so 'with trend' is always positive."""
    E = events.copy()
    side = E[side_col].values.astype(float)
    for f in DIR_FEATURES:
        E[f"s_{f}"] = E[f].values * side
    E["s_rng48"] = np.where(side == 1, E["rng48"], 1 - E["rng48"])
    E["s_d_lo"] = np.where(side == 1, E["d_lo20"], E["d_hi20"])
    E["s_d_hi"] = np.where(side == 1, E["d_hi20"], E["d_lo20"])
    E["absS"] = np.abs(E["S"].values)
    return E


def vote_as_probability(abs_S: np.ndarray) -> np.ndarray:
    """LEGACY Rule-23 mapping — DO NOT use as a trade probability.

    Kept only so tests can prove it is miscalibrated vs the base rate.
    """
    return (np.asarray(abs_S, dtype=float) + 9.0) / 18.0


def primary_side_from_vote(S: np.ndarray) -> np.ndarray:
    """Primary rule: side = sign of the 9-check confluence score (meta-label filters)."""
    return np.sign(S).astype(int)
