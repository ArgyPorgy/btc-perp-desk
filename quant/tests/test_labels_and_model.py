"""Triple-barrier stop-first, calibration metrics, expectancy gate."""
from __future__ import annotations

import numpy as np
import pytest

from breakout.costs import CostModel, expectancy_net
from breakout.decide import CandidateTrade, DecisionEngine
from breakout.features import vote_as_probability
from breakout.labels import resolve_path_stop_first, triple_barrier
from breakout.model import CalibratedMetaModel, clip_probability, score_probabilities
from breakout.risk import AccountState


def test_stop_first_on_ambiguous_candle():
    # Single bar that trades through both stop and target
    reason, R = resolve_path_stop_first(
        highs=[102],
        lows=[98],
        closes=[100],
        entry=100,
        stop=99,
        target=101,
        side=1,
    )
    assert reason == "stop"
    assert R == -1.0


def test_triple_barrier_stop_first():
    n = 20
    C = np.full(n, 100.0)
    H = np.full(n, 100.0)
    L = np.full(n, 100.0)
    atr = np.full(n, 1.0)
    # bar 5: both stop and TP for a long (stop 1.5 ATR below, TP 3 ATR above)
    H[5] = 104
    L[5] = 98
    lab = triple_barrier(H, L, C, [0], [1], atr=atr, stop_mult=1.5, rr=2.0, horizon=10, cost_side=0.0)
    assert lab.loc[0, "R_gross"] == -1.0


def test_vote_as_prob_is_miscalibrated_helper():
    # Rule-23 mapping of |S|=9 → 100% is absurd vs ~40% reality
    assert vote_as_probability(9) == 1.0
    assert vote_as_probability(0) == 0.5


def test_calibrated_model_bounds_and_metrics():
    rng = np.random.default_rng(0)
    n = 800
    # Features weakly predictive
    X = rng.normal(size=(n, 5))
    logits = 0.4 * X[:, 0] - 0.2 * X[:, 1]
    p_true = 1 / (1 + np.exp(-logits))
    y = (rng.random(n) < p_true).astype(int)
    cut = 600
    m = CalibratedMetaModel(C=0.05, calibration="platt", feature_names=[f"f{i}" for i in range(5)])
    m.fit(X[:cut], y[:cut], X[cut:700], y[cut:700])
    p = m.predict_proba(X[700:])
    assert p.min() >= 0 and p.max() <= 1
    assert np.all((p > 0) & (p < 1))
    rep = score_probabilities(y[700:], p)
    assert 0 <= rep.brier <= 1
    assert rep.logloss > 0
    assert 0 <= rep.auc <= 1
    art = m.to_artifact()
    m2 = CalibratedMetaModel.from_artifact(art)
    p2 = m2.predict_proba(X[700:])
    assert np.allclose(p, p2, atol=1e-9)


def test_clip_probability():
    assert clip_probability(0) == 0.01
    assert clip_probability(1) == 0.99
    assert clip_probability(0.42) == 0.42


def test_net_expectancy_gate():
    # With 0.5% stop, RT cost ~0.12% → cost_R = 0.0012/0.005 = 0.24R
    # p=0.40, rr=2 → EV = 0.4*(2-0.24) - 0.6*(1+0.24) = 0.704 - 0.744 = -0.04 < 0.05
    costs = CostModel(fee_per_side=0.0004, slippage_per_side=0.0002)
    r_tp, r_sl, cost = costs.net_r_targets(100_000, 99_500, rr=2.0)
    ev = expectancy_net(0.40, r_tp, r_sl)
    assert ev < 0.05

    eng = DecisionEngine()
    state = AccountState(10_000, 10_000, 10_000)
    weak = CandidateTrade(
        symbol="BTCUSDT",
        side="long",
        entry=100_000,
        stop=99_500,
        target_r=2.0,
        p_win=0.40,
    )
    d = eng.decide(state, weak)
    assert d.take is False
    assert d.shadow is True
    assert "min_edge" in d.reason or "E[R_net]" in d.reason

    # Wider stop + higher p should pass expectancy
    strong = CandidateTrade(
        symbol="BTCUSDT",
        side="long",
        entry=100_000,
        stop=97_000,  # 3% stop → cost_R small
        target_r=2.0,
        p_win=0.55,
    )
    d2 = eng.decide(state, strong)
    assert d2.expectancy_r > 0.05
    assert d2.take is True
    assert d2.risk is not None and d2.risk.allowed


def test_artifact_roundtrip_coef():
    rng = np.random.default_rng(1)
    X = rng.normal(size=(200, 3))
    y = (X[:, 0] > 0).astype(int)
    m = CalibratedMetaModel(feature_names=["a", "b", "c"])
    m.fit(X[:150], y[:150], X[150:], y[150:])
    path_vars = m.to_artifact()
    assert len(path_vars.coef) == 3
    assert path_vars.calibration == "none"
    assert path_vars.C == pytest.approx(0.002)
