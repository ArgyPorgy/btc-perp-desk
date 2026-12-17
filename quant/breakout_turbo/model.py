"""Calibrated win-probability meta-model (champion: L2 logistic + Platt).

Replaces Rule-23 vote-as-% scoring. Do NOT use VLM chart guesses or LLM
self-reported confidence as trade probabilities.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.preprocessing import StandardScaler

from .features import MODEL_FEATURES


@dataclass
class CalibrationReport:
    brier: float
    logloss: float
    auc: float
    ece: float
    mean_predicted: float
    base_rate: float
    brier_skill_vs_base: float
    reliability_buckets: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "brier": self.brier,
            "logloss": self.logloss,
            "auc": self.auc,
            "ece": self.ece,
            "mean_predicted": self.mean_predicted,
            "base_rate": self.base_rate,
            "brier_skill_vs_base": self.brier_skill_vs_base,
            "reliability_buckets": self.reliability_buckets,
        }


def expected_calibration_error(y: np.ndarray, p: np.ndarray, n_bins: int = 10) -> float:
    y = np.asarray(y, dtype=float)
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    if len(y) < n_bins:
        return float("nan")
    # Equal-frequency buckets via rank
    ranks = pd_rank_first(p)
    bins = np.floor(ranks * n_bins / len(p)).astype(int)
    bins = np.clip(bins, 0, n_bins - 1)
    ece = 0.0
    for b in range(n_bins):
        m = bins == b
        if not np.any(m):
            continue
        ece += abs(p[m].mean() - y[m].mean()) * m.mean()
    return float(ece)


def pd_rank_first(p: np.ndarray) -> np.ndarray:
    order = np.argsort(p, kind="mergesort")
    ranks = np.empty(len(p), dtype=float)
    ranks[order] = np.arange(len(p), dtype=float)
    return ranks


def reliability_table(y: np.ndarray, p: np.ndarray, n_bins: int = 10) -> list[dict]:
    y = np.asarray(y, dtype=float)
    p = np.asarray(p, dtype=float)
    ranks = pd_rank_first(p)
    bins = np.floor(ranks * n_bins / max(len(p), 1)).astype(int)
    bins = np.clip(bins, 0, n_bins - 1)
    rows = []
    for b in range(n_bins):
        m = bins == b
        if not np.any(m):
            continue
        rows.append({
            "bucket": b + 1,
            "n": int(m.sum()),
            "mean_predicted": float(p[m].mean()),
            "actual": float(y[m].mean()),
        })
    return rows


def score_probabilities(y: np.ndarray, p: np.ndarray) -> CalibrationReport:
    y = np.asarray(y, dtype=int)
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    base = float(y.mean()) if len(y) else 0.5
    base_p = np.full(len(y), base)
    brier = float(brier_score_loss(y, p)) if len(y) else float("nan")
    brier_base = float(brier_score_loss(y, base_p)) if len(y) else float("nan")
    skill = float(1.0 - brier / brier_base) if brier_base > 0 else float("nan")
    try:
        auc = float(roc_auc_score(y, p)) if p.std() > 0 and len(np.unique(y)) > 1 else 0.5
    except ValueError:
        auc = 0.5
    return CalibrationReport(
        brier=brier,
        logloss=float(log_loss(y, p)) if len(y) else float("nan"),
        auc=auc,
        ece=expected_calibration_error(y, p),
        mean_predicted=float(p.mean()) if len(p) else float("nan"),
        base_rate=base,
        brier_skill_vs_base=skill,
        reliability_buckets=reliability_table(y, p),
    )


class PlattCalibrator:
    """Platt scaling: logistic on logit(p_raw) fit on a held-out calibration slice."""

    def __init__(self):
        self.lr = LogisticRegression(max_iter=1000)
        # Near-unregularized Platt link
        try:
            self.lr.set_params(alpha=1e-6)
        except ValueError:
            self.lr.set_params(C=1e6)
        self.fitted = False

    @staticmethod
    def _logit(p: np.ndarray) -> np.ndarray:
        p = np.clip(p, 1e-6, 1 - 1e-6)
        return np.log(p / (1 - p)).reshape(-1, 1)

    def fit(self, p_raw: np.ndarray, y: np.ndarray) -> "PlattCalibrator":
        self.lr.fit(self._logit(p_raw), np.asarray(y, dtype=int))
        self.fitted = True
        return self

    def predict(self, p_raw: np.ndarray) -> np.ndarray:
        if not self.fitted:
            return np.clip(np.asarray(p_raw, dtype=float), 1e-6, 1 - 1e-6)
        return self.lr.predict_proba(self._logit(p_raw))[:, 1]


@dataclass
class MetaModelArtifact:
    feature_names: list[str]
    scaler_mean: list[float]
    scaler_scale: list[float]
    coef: list[float]
    intercept: float
    platt_coef: Optional[list[float]]
    platt_intercept: Optional[float]
    base_rate: float
    C: float
    report: dict = field(default_factory=dict)

    def save(self, path: Path | str) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.__dict__, indent=2))

    @classmethod
    def load(cls, path: Path | str) -> "MetaModelArtifact":
        d = json.loads(Path(path).read_text())
        return cls(**d)


class CalibratedMetaModel:
    """Champion: StandardScaler + L2 LogisticRegression + optional Platt."""

    def __init__(
        self,
        C: float = 0.05,
        feature_names: Optional[Sequence[str]] = None,
        use_platt: bool = True,
    ):
        self.C = C
        self.feature_names = list(feature_names or MODEL_FEATURES)
        self.use_platt = use_platt
        self.scaler = StandardScaler()
        # sklearn>=1.10 prefers alpha=1/C; keep C kw for older pins via try/except at fit
        self.model = LogisticRegression(max_iter=2000, solver="lbfgs")
        self._set_C(self.model, C)
        self.platt = PlattCalibrator() if use_platt else None
        self.base_rate: float = 0.5
        self._fitted = False

    @staticmethod
    def _set_C(lr: LogisticRegression, C: float) -> None:
        if hasattr(lr, "set_params"):
            try:
                lr.set_params(alpha=1.0 / C)
            except ValueError:
                lr.set_params(C=C)

    def _X(self, frame) -> np.ndarray:
        if hasattr(frame, "loc"):
            return frame[self.feature_names].values.astype(float)
        return np.asarray(frame, dtype=float)

    def fit(
        self,
        X_fit,
        y_fit,
        X_cal=None,
        y_cal=None,
    ) -> "CalibratedMetaModel":
        Xf = self._X(X_fit)
        yf = np.asarray(y_fit, dtype=int)
        self.base_rate = float(yf.mean()) if len(yf) else 0.5
        Xs = self.scaler.fit_transform(Xf)
        self.model.fit(Xs, yf)
        if self.use_platt and X_cal is not None and y_cal is not None and len(y_cal) >= 20:
            raw = self.model.predict_proba(self.scaler.transform(self._X(X_cal)))[:, 1]
            self.platt.fit(raw, y_cal)
        elif self.use_platt:
            # Fallback: fit Platt on training predictions (slightly overfit; prefer held-out)
            raw = self.model.predict_proba(Xs)[:, 1]
            self.platt.fit(raw, yf)
        self._fitted = True
        return self

    def predict_proba(self, X) -> np.ndarray:
        if not self._fitted:
            raise RuntimeError("model not fitted")
        raw = self.model.predict_proba(self.scaler.transform(self._X(X)))[:, 1]
        if self.platt is not None and self.platt.fitted:
            return self.platt.predict(raw)
        return raw

    def to_artifact(self, report: Optional[CalibrationReport] = None) -> MetaModelArtifact:
        platt_coef = platt_intercept = None
        if self.platt is not None and self.platt.fitted:
            platt_coef = self.platt.lr.coef_.ravel().tolist()
            platt_intercept = float(self.platt.lr.intercept_[0])
        return MetaModelArtifact(
            feature_names=self.feature_names,
            scaler_mean=self.scaler.mean_.tolist(),
            scaler_scale=self.scaler.scale_.tolist(),
            coef=self.model.coef_.ravel().tolist(),
            intercept=float(self.model.intercept_[0]),
            platt_coef=platt_coef,
            platt_intercept=platt_intercept,
            base_rate=self.base_rate,
            C=self.C,
            report=report.as_dict() if report else {},
        )

    @classmethod
    def from_artifact(cls, art: MetaModelArtifact) -> "CalibratedMetaModel":
        m = cls(C=art.C, feature_names=art.feature_names, use_platt=art.platt_coef is not None)
        m.scaler.mean_ = np.array(art.scaler_mean)
        m.scaler.scale_ = np.array(art.scaler_scale)
        m.scaler.n_features_in_ = len(art.feature_names)
        m.scaler.var_ = m.scaler.scale_ ** 2
        m.model.classes_ = np.array([0, 1])
        m.model.coef_ = np.array(art.coef).reshape(1, -1)
        m.model.intercept_ = np.array([art.intercept])
        m.base_rate = art.base_rate
        if art.platt_coef is not None:
            m.platt.lr.classes_ = np.array([0, 1])
            m.platt.lr.coef_ = np.array(art.platt_coef).reshape(1, -1)
            m.platt.lr.intercept_ = np.array([art.platt_intercept])
            m.platt.fitted = True
        m._fitted = True
        return m


def net_expectancy(
    p_win: float,
    r_tp_net: float,
    r_sl_net: float,
) -> float:
    """E[R_net] = p * R_tp_net - (1-p) * R_sl_net."""
    p = float(np.clip(p_win, 0.0, 1.0))
    return p * r_tp_net - (1.0 - p) * r_sl_net
