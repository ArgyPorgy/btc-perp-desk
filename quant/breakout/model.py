"""Calibrated win-probability meta-model (champion: L2 logistic + Platt).

Does NOT use VLM chart guesses or LLM self-reported confidence as probabilities.
Rule-23 vote-as-% is retired for trading decisions.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score
from sklearn.preprocessing import StandardScaler

from .config import DEFAULT_CALIBRATION, DEFAULT_MODEL_C
from .features import META_FEATURES, vote_as_probability


def _make_logit(C: float = DEFAULT_MODEL_C) -> LogisticRegression:
    """L2 logistic compatible with sklearn <1.10 (C=/penalty=) and >=1.10 (alpha=).

    C is inverse regularization strength (champion default 0.002). Newer sklearn uses
    alpha ≈ 1/C with l1_ratio=0 for pure L2; `penalty=` was removed there.
    """
    import inspect

    params = inspect.signature(LogisticRegression.__init__).parameters
    if "penalty" in params and "C" in params:
        return LogisticRegression(C=C, penalty="l2", max_iter=2000, solver="lbfgs")
    # sklearn 1.10+: alpha multiplies the penalty; l1_ratio=0 → pure L2
    alpha = (1.0 / float(C)) if C and float(C) > 0 else 0.0
    kwargs = {"alpha": alpha, "max_iter": 2000}
    if "l1_ratio" in params:
        kwargs["l1_ratio"] = 0.0
    return LogisticRegression(**kwargs)


@dataclass
class CalibrationReport:
    brier: float
    logloss: float
    auc: float
    ece: float
    brier_skill_vs_base: float
    mean_predicted: float
    base_rate: float
    reliability: List[Dict[str, float]] = field(default_factory=list)


@dataclass
class MetaModelArtifact:
    feature_names: List[str]
    scaler_mean: List[float]
    scaler_scale: List[float]
    coef: List[float]
    intercept: float
    # Platt: P = 1 / (1 + exp(-(a * logit + b))). Identity when calibration is none.
    platt_a: float = 1.0
    platt_b: float = 0.0
    # Isotonic thresholds (empty unless calibration == "isotonic")
    isotonic_x: List[float] = field(default_factory=list)
    isotonic_y: List[float] = field(default_factory=list)
    calibration: str = DEFAULT_CALIBRATION
    base_rate: float = 0.5
    C: float = DEFAULT_MODEL_C
    train_n: int = 0
    setup: str = ""
    notes: str = "L2 logistic champion; vote-as-% retired"

    def save(self, path: Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2))

    @classmethod
    def load(cls, path: Path) -> "MetaModelArtifact":
        return cls(**json.loads(Path(path).read_text()))


def _logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(p / (1.0 - p))


def _sigmoid(z: np.ndarray) -> np.ndarray:
    z = np.clip(z, -50, 50)
    return 1.0 / (1.0 + np.exp(-z))


def expected_calibration_error(y: np.ndarray, p: np.ndarray, n_bins: int = 10) -> float:
    y = np.asarray(y, dtype=float)
    p = np.asarray(p, dtype=float)
    if len(y) < n_bins:
        return float("nan")
    # rank-based equal-frequency bins
    ranks = pd_qcut_ranks(p, n_bins)
    ece = 0.0
    for b in range(n_bins):
        m = ranks == b
        if not np.any(m):
            continue
        ece += abs(p[m].mean() - y[m].mean()) * m.mean()
    return float(ece)


def pd_qcut_ranks(p: np.ndarray, n_bins: int) -> np.ndarray:
    order = np.argsort(np.argsort(p, kind="mergesort"), kind="mergesort")
    return (order * n_bins // max(len(p), 1)).clip(0, n_bins - 1)


def reliability_table(y: np.ndarray, p: np.ndarray, n_bins: int = 10) -> List[Dict[str, float]]:
    ranks = pd_qcut_ranks(p, n_bins)
    out = []
    for b in range(n_bins):
        m = ranks == b
        if not np.any(m):
            continue
        out.append(
            dict(
                decile=b + 1,
                mean_pred=float(p[m].mean()),
                actual=float(y[m].mean()),
                n=int(m.sum()),
            )
        )
    return out


def score_probabilities(y: np.ndarray, p: np.ndarray, base_rate: Optional[float] = None) -> CalibrationReport:
    y = np.asarray(y, dtype=int)
    p = np.clip(np.asarray(p, dtype=float), 1e-6, 1 - 1e-6)
    br = float(y.mean()) if base_rate is None else float(base_rate)
    base_p = np.full(len(y), br)
    brier = float(brier_score_loss(y, p))
    brier_base = float(brier_score_loss(y, base_p))
    skill = 0.0 if brier_base <= 0 else 100.0 * (1.0 - brier / brier_base)
    auc = float(roc_auc_score(y, p)) if len(np.unique(y)) > 1 and p.std() > 0 else 0.5
    return CalibrationReport(
        brier=brier,
        logloss=float(log_loss(y, p)),
        auc=auc,
        ece=expected_calibration_error(y, p),
        brier_skill_vs_base=skill,
        mean_predicted=float(p.mean()),
        base_rate=br,
        reliability=reliability_table(y, p),
    )


def _apply_isotonic(raw: np.ndarray, xs: Sequence[float], ys: Sequence[float]) -> np.ndarray:
    raw = np.asarray(raw, dtype=float)
    if len(xs) == 0 or len(ys) == 0:
        return raw
    if len(xs) == 1:
        out = np.full(raw.shape, float(ys[0]), dtype=float)
    else:
        out = np.interp(raw, np.asarray(xs, dtype=float), np.asarray(ys, dtype=float))
    return np.clip(out, 1e-6, 1.0 - 1e-6)


class CalibratedMetaModel:
    """L2-regularized logistic regression with optional probability calibration.

    ``calibration='none'`` is the champion: the logistic is fit by log-loss and
    its probabilities are used directly. ``platt`` and ``isotonic`` fit the
    calibrator on a purged holdout that is never the test fold.
    """

    def __init__(
        self,
        C: float = DEFAULT_MODEL_C,
        calibration: str = DEFAULT_CALIBRATION,
        feature_names: Optional[Sequence[str]] = None,
    ):
        if calibration not in ("none", "platt", "isotonic"):
            raise ValueError(f"calibration must be none, platt, or isotonic, got {calibration!r}")
        self.C = C
        self.calibration = calibration
        self.feature_names = list(feature_names or META_FEATURES)
        self.scaler = StandardScaler()
        self.model = _make_logit(C)
        self.platt_a = 1.0
        self.platt_b = 0.0
        self.isotonic_x: List[float] = []
        self.isotonic_y: List[float] = []
        self.base_rate = 0.5
        self.train_n = 0
        self._fitted = False

    def fit(
        self,
        X: np.ndarray,
        y: np.ndarray,
        X_calib: Optional[np.ndarray] = None,
        y_calib: Optional[np.ndarray] = None,
    ) -> "CalibratedMetaModel":
        X = np.asarray(X, dtype=float)
        y = np.asarray(y, dtype=int)
        if not np.isfinite(X).all():
            raise ValueError("training features contain NaN/inf")
        self.base_rate = float(y.mean()) if len(y) else 0.5
        self.train_n = int(len(y))
        self.platt_a, self.platt_b = 1.0, 0.0
        self.isotonic_x, self.isotonic_y = [], []
        Xs = self.scaler.fit_transform(X)
        self.model.fit(Xs, y)
        usable_calib = (
            X_calib is not None
            and y_calib is not None
            and len(y_calib) >= 20
            and len(np.unique(y_calib)) > 1
        )
        if usable_calib and self.calibration in ("platt", "isotonic"):
            Xc = np.asarray(X_calib, dtype=float)
            if not np.isfinite(Xc).all():
                raise ValueError("calibration features contain NaN/inf")
            raw = self.model.predict_proba(self.scaler.transform(Xc))[:, 1]
            if self.calibration == "platt":
                z = _logit(raw).reshape(-1, 1)
                pl = _make_logit(1e6)
                pl.fit(z, y_calib)
                self.platt_a = float(pl.coef_[0, 0])
                self.platt_b = float(pl.intercept_[0])
            else:
                iso = IsotonicRegression(out_of_bounds="clip", y_min=1e-6, y_max=1.0 - 1e-6)
                iso.fit(raw, np.asarray(y_calib, dtype=int))
                self.isotonic_x = [float(v) for v in iso.X_thresholds_]
                self.isotonic_y = [float(v) for v in iso.y_thresholds_]
        self._fitted = True
        return self

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        if not self._fitted:
            raise RuntimeError("model not fitted")
        X = np.asarray(X, dtype=float)
        if X.ndim == 1:
            X = X.reshape(1, -1)
        if not np.isfinite(X).all():
            raise ValueError("predict_proba features contain NaN/inf")
        raw = self.model.predict_proba(self.scaler.transform(X))[:, 1]
        if self.calibration == "platt":
            return _sigmoid(self.platt_a * _logit(raw) + self.platt_b)
        if self.calibration == "isotonic":
            return _apply_isotonic(raw, self.isotonic_x, self.isotonic_y)
        return raw

    def to_artifact(self) -> MetaModelArtifact:
        return MetaModelArtifact(
            feature_names=self.feature_names,
            scaler_mean=self.scaler.mean_.tolist(),
            scaler_scale=self.scaler.scale_.tolist(),
            coef=self.model.coef_[0].tolist(),
            intercept=float(self.model.intercept_[0]),
            platt_a=self.platt_a,
            platt_b=self.platt_b,
            isotonic_x=list(self.isotonic_x),
            isotonic_y=list(self.isotonic_y),
            calibration=self.calibration,
            base_rate=self.base_rate,
            C=self.C,
            train_n=int(self.train_n),
        )

    @classmethod
    def from_artifact(cls, art: MetaModelArtifact) -> "CalibratedMetaModel":
        m = cls(C=art.C, calibration=art.calibration, feature_names=art.feature_names)
        m.scaler.mean_ = np.asarray(art.scaler_mean, dtype=float)
        m.scaler.scale_ = np.asarray(art.scaler_scale, dtype=float)
        m.scaler.n_features_in_ = len(art.feature_names)
        m.scaler.var_ = m.scaler.scale_ ** 2
        m.model = _make_logit(art.C)
        # Manually set fitted state
        m.model.classes_ = np.array([0, 1])
        m.model.coef_ = np.asarray(art.coef, dtype=float).reshape(1, -1)
        m.model.intercept_ = np.asarray([art.intercept], dtype=float)
        m.model.n_features_in_ = len(art.feature_names)
        m.platt_a = art.platt_a
        m.platt_b = art.platt_b
        m.isotonic_x = [float(v) for v in (art.isotonic_x or [])]
        m.isotonic_y = [float(v) for v in (art.isotonic_y or [])]
        m.base_rate = art.base_rate
        m._fitted = True
        return m


def clip_probability(p: float, lo: float = 0.01, hi: float = 0.99) -> float:
    return float(min(hi, max(lo, p)))


def compare_vote_vs_model(
    y: np.ndarray, abs_S: np.ndarray, p_model: np.ndarray
) -> Dict[str, Any]:
    """Audit helper: show Rule-23 vote-as-% is miscalibrated vs model."""
    p_vote = vote_as_probability(abs_S)
    return {
        "vote": asdict(score_probabilities(y, p_vote)),
        "model": asdict(score_probabilities(y, p_model)),
    }
