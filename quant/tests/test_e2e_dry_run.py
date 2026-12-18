"""End-to-end dry-run / paper execution path."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from breakout.cli import main as cli_main
from breakout.config import BreakoutTurboConfig
from breakout.decide import CandidateTrade, DecisionEngine
from breakout.execution import (
    ExecMode,
    PaperAdapter,
    TicketFileAdapter,
    decision_to_ticket,
    execute_decision,
)
from breakout.risk import AccountState


def test_cli_dry_run_exits_zero():
    assert cli_main(["dry-run"]) == 0


def test_cli_risk_demo_exits_zero():
    assert cli_main(["risk-demo"]) == 0


def test_paper_adapter_accepts_ticket(tmp_path):
    cfg = BreakoutTurboConfig(start_balance=10_000)
    eng = DecisionEngine(cfg)
    state = AccountState(10_000, 10_000, 10_000)
    cand = CandidateTrade(
        symbol="BTCUSDT",
        side="short",
        entry=100_000,
        stop=103_000,
        target_r=2.0,
        p_win=0.52,
        setup_id="e2e",
        note="e2e paper",
        features={"s_ema_4h": 0.02},
    )
    d = eng.decide(state, cand)
    assert d.take
    adapter = PaperAdapter()
    result = execute_decision(d, adapter, mode=ExecMode.PAPER)
    assert result["status"] == "paper_accepted"
    assert len(adapter.tickets) == 1
    t = adapter.tickets[0]
    assert t.firm == "breakout_turbo"
    assert t.compliance["no_third_party_signals"] is True
    assert t.qty > 0
    assert t.risk_pct <= cfg.risk_pct_max + 1e-9

    # Ticket file adapter
    out = tmp_path / "tickets"
    fa = TicketFileAdapter(out)
    ticket = decision_to_ticket(d, mode=ExecMode.TICKET, ticket_id="T_TEST")
    fa.submit(ticket)
    assert (out / "T_TEST.json").exists()
    data = json.loads((out / "T_TEST.json").read_text())
    assert data["symbol"] == "BTCUSDT"
    assert data["p_win"] == pytest.approx(d.p_win)


def test_shadow_path_logs_features():
    eng = DecisionEngine()
    state = AccountState(10_000, 10_000, 10_000)
    cand = CandidateTrade(
        symbol="ETHUSDT",
        side="long",
        entry=3000,
        stop=2985,
        target_r=2.0,
        p_win=0.35,
        features={"s_delta12": -0.1, "s_funding_z": 1.2},
        setup_id="filtered",
    )
    d = eng.decide(state, cand)
    assert d.take is False and d.shadow
    rec = eng.shadow_log[-1]
    assert rec["p_win"] == pytest.approx(0.35, abs=0.01)
    assert rec["features"]["s_delta12"] == -0.1
    assert rec["expectancy_r"] is not None


def test_train_cli_on_synthetic(tmp_path):
    import pandas as pd

    from breakout.features import META_FEATURES

    rng = np.random.default_rng(42)
    n = 400
    t0 = 1_640_000_000_000
    rows = {c: rng.normal(size=n) for c in META_FEATURES}
    rows["side"] = rng.choice([-1, 1], size=n)
    rows["absS"] = rng.integers(0, 10, size=n).astype(float)
    rows["dow"] = rng.integers(0, 7, size=n).astype(float)
    rows["y"] = (rows["s_ema_4h"] > 0).astype(int)
    rows["event_start_ms"] = t0 + np.arange(n) * 3_600_000
    rows["event_end_ms"] = rows["event_start_ms"] + 48 * 3_600_000
    path = tmp_path / "events.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    out = tmp_path / "model.json"
    assert cli_main(["train", "--events", str(path), "--out", str(out), "--min-test", "1"]) == 0
    assert out.exists()
    data = json.loads(out.read_text())
    assert "coef" in data
    assert data["calibration"] == "none"
    assert data["C"] == pytest.approx(0.002)
    assert data["train_n"] > 0
