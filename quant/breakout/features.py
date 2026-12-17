"""Leak-free feature pipeline for meta-labeling.

Strictly closed candles; HTF alignment with zero look-ahead; continuous
side-aligned trend/momentum/volatility/flow/funding/regime features.
Does NOT use indicator vote-percentage as a probability.
"""
from __future__ import annotations

from typing import Optional, Sequence

import numpy as np
import pandas as pd

from .data import MS_HOUR

# Feature columns used by the champion L2 logistic (side-aligned where directional)
DIR_FEATURES = [
    "ema_1h",
    "ema_4h",
    "ema_1d",
    "c_ema50_1h",
    "c_ema50_4h",
    "c_ema200_1d",
    "ret4",
    "ret24",
    "ret168",
    "delta12",
    "funding",
    "funding_z",
]

REGIME_FEATURES = [
    "atr_pct",
    "rv24",
    "rv_ratio",
    "rv_long",
    "er48",
    "vol_z",
    "hour_sin",
    "hour_cos",
    "dow",
]

META_FEATURES = ["side", "absS"] + [f"s_{f}" for f in DIR_FEATURES] + [
    "s_rng48",
    "s_d_lo",
    "s_d_hi",
] + REGIME_FEATURES


def ema(x: np.ndarray, n: int) -> np.ndarray:
    x = np.asarray(x, dtype=float)
    out = np.empty(len(x), dtype=float)
    if len(x) == 0:
        return out
    k = 2.0 / (n + 1)
    out[0] = x[0]
    for i in range(1, len(x)):
        out[i] = x[i] * k + out[i - 1] * (1.0 - k)
    return out


def _htf_ohlc(t: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, hours: int):
    """Aggregate to HTF then align last CLOSED candle to each 1h bar."""
    step = hours * MS_HOUR
    key = t // step
    uk, first = np.unique(key, return_index=True)
    last = np.r_[first[1:] - 1, len(t) - 1]
    c_htf = c[last]
    hh = np.maximum.reduceat(h, first)
    ll = np.minimum.reduceat(l, first)
    e50, e200 = ema(c_htf, 50), ema(c_htf, 200)
    pc = np.r_[c_htf[0], c_htf[:-1]]
    tr = np.maximum(hh, pc) - np.minimum(ll, pc)
    atr = pd.Series(tr).rolling(14, min_periods=1).mean().values
    want = (t + MS_HOUR) // step - 1
    idx = np.searchsorted(uk, want)
    idx = np.minimum(idx, len(uk) - 1)
    ok = uk[idx] == want

    def take(a):
        return np.where(ok, a[idx], np.nan)

    return take(c_htf), take(e50), take(e200), take(atr), take(hh), take(ll), ok


def build_features_from_ohlcv(
    t: np.ndarray,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
    tbv: np.ndarray,
    funding_t: Optional[np.ndarray] = None,
    funding_rate: Optional[np.ndarray] = None,
) -> pd.DataFrame:
    """Build point-in-time features from 1h OHLCV (+ optional funding prints).

    All HTF values use only closed candles. Funding is known at its timestamp
    and aligned to the 1h bar close (t + 1h).
    """
    t = np.asarray(t, dtype=np.int64)
    O, H, L, C, V, TB = [np.asarray(x, dtype=float) for x in (o, h, l, c, v, tbv)]
    e50, e200 = ema(C, 50), ema(C, 200)
    c4, f4, s4, atr4, _, _, _ = _htf_ohlc(t, H, L, C, 4)
    cd, fd, sd, atrd, _, _, _ = _htf_ohlc(t, H, L, C, 24)
    pc = np.r_[C[0], C[:-1]]
    tr = np.maximum(H, pc) - np.minimum(L, pc)
    atr = pd.Series(tr).rolling(14, min_periods=1).mean().values
    delta12 = pd.Series(2 * TB - V).rolling(12, min_periods=1).sum().values
    vol12 = pd.Series(V).rolling(12, min_periods=1).sum().values
    hi48 = pd.Series(H).rolling(48, min_periods=1).max().values
    lo48 = pd.Series(L).rolling(48, min_periods=1).min().values
    lr = np.r_[0.0, np.diff(np.log(np.maximum(C, 1e-12)))]

    def ret(k: int) -> np.ndarray:
        out = np.full(len(C), np.nan)
        if len(C) > k:
            out[k:] = np.log(C[k:] / C[:-k])
        return out

    def signed_check(cond: np.ndarray, valid: Optional[np.ndarray] = None) -> np.ndarray:
        """+1 / -1 where valid; NaN on warmup so checks don't become false -1."""
        cond = np.asarray(cond)
        out = np.full(len(C), np.nan)
        if valid is None:
            valid = np.ones(len(C), dtype=bool)
            # treat NaN comparisons as invalid
            if cond.dtype != bool:
                valid = valid & np.isfinite(cond.astype(float, copy=False))
        out[valid] = np.where(np.asarray(cond)[valid], 1.0, -1.0)
        return out

    r24 = ret(24)
    checks = np.vstack(
        [
            signed_check(e50 > e200, np.isfinite(e50) & np.isfinite(e200)),
            signed_check(f4 > s4, np.isfinite(f4) & np.isfinite(s4)),
            signed_check(fd > sd, np.isfinite(fd) & np.isfinite(sd)),
            signed_check(C > e50, np.isfinite(e50)),
            signed_check(c4 > f4, np.isfinite(c4) & np.isfinite(f4)),
            signed_check(cd > sd, np.isfinite(cd) & np.isfinite(sd)),
            signed_check(r24 > 0, np.isfinite(r24)),
            signed_check(delta12 > 0, np.isfinite(delta12)),
            signed_check(C > (hi48 + lo48) / 2, np.isfinite(hi48) & np.isfinite(lo48)),
        ]
    ).T
    S = np.nansum(checks, axis=1)
    rv24 = pd.Series(lr).rolling(24, min_periods=2).std().values
    rv168 = pd.Series(lr).rolling(168, min_periods=2).std().values
    rv720 = pd.Series(lr).rolling(720, min_periods=2).std().values
    if len(C) < 48:
        move48 = np.full(len(C), np.nan)
    else:
        move48 = np.abs(C - np.r_[np.full(48, np.nan), C[:-48]])
    path48 = pd.Series(np.abs(np.r_[0.0, np.diff(C)])).rolling(48, min_periods=1).sum().values
    er48 = move48 / np.maximum(path48, 1e-12)
    lo20 = pd.Series(L).rolling(480, min_periods=1).min().shift(1).values
    hi20 = pd.Series(H).rolling(480, min_periods=1).max().shift(1).values
    v24 = pd.Series(V).rolling(24, min_periods=1).sum().values
    v30 = pd.Series(V).rolling(720, min_periods=1).mean().values * 24

    if funding_t is not None and funding_rate is not None and len(funding_t):
        ft = np.asarray(funding_t, dtype=np.int64)
        fr_raw = np.asarray(funding_rate, dtype=float)
        order = np.argsort(ft)
        ft, fr_raw = ft[order], fr_raw[order]
        j = np.searchsorted(ft, t + MS_HOUR, side="right") - 1
        fr = np.where(j >= 0, fr_raw[np.maximum(j, 0)], np.nan)
    else:
        fr = np.full(len(C), np.nan)
    fz = (fr - pd.Series(fr).rolling(720, min_periods=2).mean().values) / np.maximum(
        pd.Series(fr).rolling(720, min_periods=2).std().values, 1e-12
    )

    hour = ((t + MS_HOUR) // MS_HOUR) % 24
    dow = ((t + MS_HOUR) // (24 * MS_HOUR) + 3) % 7  # UTC dow alignment

    X = pd.DataFrame(
        dict(
            t=t,
            close_t=t + MS_HOUR,
            O=O,
            H=H,
            L=L,
            C=C,
            V=V,
            S=S,
            atr=atr,
            atr4=atr4,
            ema_1h=(e50 / e200 - 1),
            ema_4h=(f4 / s4 - 1),
            ema_1d=(fd / sd - 1),
            c_ema50_1h=(C - e50) / np.maximum(atr, 1e-12),
            c_ema50_4h=(c4 / f4 - 1) / np.maximum(rv168 * np.sqrt(24), 1e-12),
            c_ema200_1d=(cd / sd - 1),
            ret4=ret(4),
            ret24=ret(24),
            ret168=ret(168),
            delta12=delta12 / np.maximum(vol12, 1e-12),
            rng48=(C - lo48) / np.maximum(hi48 - lo48, 1e-12),
            atr_pct=atr / np.maximum(C, 1e-12),
            rv24=rv24,
            rv_ratio=rv24 / np.maximum(rv168, 1e-12),
            rv_long=rv168 / np.maximum(rv720, 1e-12),
            er48=er48,
            d_lo20=(C - lo20) / np.maximum(atr, 1e-12),
            d_hi20=(hi20 - C) / np.maximum(atr, 1e-12),
            vol_z=np.log(np.maximum(v24, 1e-12) / np.maximum(v30, 1e-12)),
            funding=fr,
            funding_z=fz,
            hour_sin=np.sin(2 * np.pi * hour / 24),
            hour_cos=np.cos(2 * np.pi * hour / 24),
            dow=dow,
        )
    )
    names = [
        "chk_ema_1h",
        "chk_ema_4h",
        "chk_ema_1d",
        "chk_c50_1h",
        "chk_c50_4h",
        "chk_c200_1d",
        "chk_ret24",
        "chk_delta12",
        "chk_rng48",
    ]
    for k, name in enumerate(names):
        X[name] = checks[:, k]
    return X


def side_align(X: pd.DataFrame, side: np.ndarray) -> pd.DataFrame:
    """Multiply directional features by trade side; location features mirrored for shorts."""
    E = X.copy()
    E["side"] = side
    E["absS"] = E["S"].abs()
    for f in DIR_FEATURES:
        E[f"s_{f}"] = E[f] * E["side"]
    E["s_rng48"] = np.where(E["side"] == 1, E["rng48"], 1.0 - E["rng48"])
    E["s_d_lo"] = np.where(E["side"] == 1, E["d_lo20"], E["d_hi20"])
    E["s_d_hi"] = np.where(E["side"] == 1, E["d_hi20"], E["d_lo20"])
    return E


def vote_as_probability(abs_S: np.ndarray) -> np.ndarray:
    """DEPRECATED desk Rule-23 mapping — kept only for audit/comparison tests.

    Maps vote count |S| in [0,9] to ( |S|+9 )/18. This is NOT a calibrated
    win probability (audit: mean stated 84.6% vs 31.8% realized).
    """
    return (np.asarray(abs_S, dtype=float) + 9.0) / 18.0


def feature_matrix(E: pd.DataFrame, cols: Optional[Sequence[str]] = None) -> np.ndarray:
    cols = list(cols or META_FEATURES)
    return E[cols].replace([np.inf, -np.inf], np.nan).values
