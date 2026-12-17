"""Calibrated probability model, Brier/calibration, net-expectancy gate."""

import numpy as np
import pandas as pd
import pytest

from breakout_turbo.costs import CostModel
from breakout_turbo.decide import TradeGate, MIN_EDGE_R
from breakout_turbo.features import MODEL_FEATURES, vote_as_probability
from breakout_turbo.model import (
    CalibratedMetaModel,
    net_expectancy,
    score_probabilities,
)
from breakout_turbo.risk import PropFirmRiskEngine
from breakout_turbo.rules import AccountState, BreakoutTurboRules


def _fake_events(n=400, seed=0):
    rng = np.random.default_rng(seed)
    # Weakly informative feature
    z = rng.normal(size=n)
    logits = -0.4 + 0.8 * z
    p_true = 1 / (1 + np.exp(-logits))
    y = (rng.random(n) < p_true).astype(int)
    data = {f: rng.normal(size=n) for f in MODEL_FEATURES}
    data["side"] = np.where(rng.random(n) > 0.5, 1, -1)
    data["absS"] = rng.integers(0, 10, n).astype(float)
    data["s_ema_4h"] = z  # informative
    E = pd.DataFrame(data)
    E["y"] = y
    return E


def test_model_probabilities_in_unit_interval():
    E = _fake_events()
    cut = 300
    m = CalibratedMetaModel(C=0.05, use_platt=True)
    m.fit(E.iloc[:cut], E.y.values[:cut], E.iloc[cut:], E.y.values[cut:])
    p = m.predict_proba(E.iloc[cut:])
    assert np.all(p >= 0) and np.all(p <= 1)
    assert p.std() > 0


def test_brier_and_reliability_computation():
    y = np.array([0, 1, 1, 0, 1, 0, 1, 0, 0, 1] * 20)
    p = np.clip(y.astype(float) * 0.7 + 0.15 + np.linspace(-0.05, 0.05, len(y)), 0.01, 0.99)
    rep = score_probabilities(y, p)
    assert 0 <= rep.brier <= 1
    assert rep.logloss > 0
    assert 0 <= rep.auc <= 1
    assert len(rep.reliability_buckets) >= 1
    # Perfect constant base-rate forecast has skill 0 vs itself
    base = np.full(len(y), y.mean())
    base_rep = score_probabilities(y, base)
    assert abs(base_rep.brier_skill_vs_base) < 1e-9


def test_vote_as_pct_worse_brier_than_base_when_overconfident():
    """Synthetic analogue of the audit finding: overconfident vote map loses to base rate."""
    rng = np.random.default_rng(1)
    n = 2000
    y = (rng.random(n) < 0.35).astype(int)  # true win rate ~35%
    absS = rng.integers(5, 10, n)
    p_vote = vote_as_probability(absS)  # maps to ~0.78–1.0
    p_base = np.full(n, y.mean())
    b_vote = score_probabilities(y, p_vote).brier
    b_base = score_probabilities(y, p_base).brier
    assert b_vote > b_base  # worse (higher) Brier


def test_net_expectancy_formula():
    # p=0.5, R_tp=1.9, R_sl=1.1 -> EV = 0.5*1.9 - 0.5*1.1 = 0.4
    assert net_expectancy(0.5, 1.9, 1.1) == pytest.approx(0.4)
    # Low p should be negative
    assert net_expectancy(0.3, 1.9, 1.1) < 0


def test_cost_model_net_rr_includes_fees():
    c = CostModel()
    r_tp, r_sl = c.net_rr(entry=100_000, stop_distance=1000, reward_multiple=2.0)
    # cost_R = 0.0012 * 100000 / 1000 = 0.12
    assert r_tp == pytest.approx(2.0 - 0.12)
    assert r_sl == pytest.approx(1.0 + 0.12)


def test_gate_requires_positive_edge():
    rules = BreakoutTurboRules(10_000)
    eng = PropFirmRiskEngine(rules)
    gate = TradeGate(eng, min_edge_r=MIN_EDGE_R)
    state = AccountState.fresh(10_000)
    # Low p_win -> negative EV -> refuse
    d = gate.evaluate(
        state, symbol="BTCUSDT", side="long", entry=100_000, stop=99_000,
        target_r=2.0, p_win=0.25,
    )
    assert not d.take
    assert "expectancy" in d.reason or "net_expectancy" in d.reason


def test_gate_quarantines_scalps():
    rules = BreakoutTurboRules(10_000)
    gate = TradeGate(PropFirmRiskEngine(rules), scalps_enabled=False)
    d = gate.evaluate(
        AccountState.fresh(10_000),
        symbol="BTCUSDT", side="long", entry=100_000, stop=99_000,
        target_r=2.0, p_win=0.55, book="scalp",
    )
    assert not d.take and d.quarantined


def test_gate_blocks_external_signals():
    rules = BreakoutTurboRules(10_000)
    gate = TradeGate(PropFirmRiskEngine(rules), allow_external_signals=False)
    d = gate.evaluate(
        AccountState.fresh(10_000),
        symbol="HYPEUSDT", side="long", entry=20, stop=19,
        target_r=2.0, p_win=0.55, source="social",
    )
    assert not d.take and d.quarantined
    assert "compliance" in d.reason


def test_gate_blocks_rule23_and_vlm_prob_sources():
    rules = BreakoutTurboRules(10_000)
    gate = TradeGate(PropFirmRiskEngine(rules))
    for src in ("rule23_vote_as_pct", "vlm_chart", "llm_confidence"):
        d = gate.evaluate(
            AccountState.fresh(10_000),
            symbol="BTCUSDT", side="short", entry=100_000, stop=101_000,
            target_r=2.0, p_win=0.9, features={"prob_source": src},
        )
        assert not d.take and d.quarantined


def test_artifact_roundtrip(tmp_path):
    E = _fake_events(n=250)
    m = CalibratedMetaModel(C=0.05)
    m.fit(E.iloc[:200], E.y.values[:200], E.iloc[200:], E.y.values[200:])
    art = m.to_artifact()
    path = tmp_path / "m.json"
    art.save(path)
    m2 = CalibratedMetaModel.from_artifact(type(art).load(path))
    p1 = m.predict_proba(E.iloc[200:])
    p2 = m2.predict_proba(E.iloc[200:])
    np.testing.assert_allclose(p1, p2, atol=1e-6)
