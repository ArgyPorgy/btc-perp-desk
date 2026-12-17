"""End-to-end dry-run / paper execution against Breakout Turbo rules."""

import json
from pathlib import Path

import pytest

from breakout_turbo.costs import CostModel
from breakout_turbo.execution import BreakoutTerminalAdapter, DeskRuntime, PaperExecutor
from breakout_turbo.rules import AccountState, BreakoutTurboRules
from breakout_turbo.shadow import ShadowLog


def test_dry_run_allows_high_edge_trade():
    rules = BreakoutTurboRules(10_000)
    rt = DeskRuntime(rules, PaperExecutor())
    state = AccountState.fresh(10_000)
    # p=0.55, 2R target after ~0.12R costs -> positive EV
    out = rt.propose(
        state,
        id="E2E1",
        symbol="BTCUSDT",
        side="long",
        entry=100_000,
        stop=99_000,
        target=102_000,
        p_win=0.55,
        dry_run=True,
    )
    assert out["dry_run"] is True
    assert out["decision"]["take"] is True
    assert out["ticket"]["qty"] > 0
    assert state.open_positions == []  # dry-run does not fill


def test_paper_execute_opens_position():
    rules = BreakoutTurboRules(25_000)
    rt = DeskRuntime(rules, PaperExecutor())
    state = AccountState.fresh(25_000)
    out = rt.propose(
        state,
        id="E2E2",
        symbol="ETHUSDT",
        side="short",
        entry=3_000,
        stop=3_060,
        target=2_880,
        p_win=0.55,
        dry_run=False,
    )
    assert out["executed"] is True
    assert len(state.open_positions) == 1
    assert state.open_positions[0]["symbol"] == "ETHUSDT"
    # Risk ~1% of 25k = $250; stop dist $60 -> qty ~ 250/60
    assert state.open_positions[0]["qty"] == pytest.approx(250 / 60, rel=0.15)


def test_shadow_logged_on_refuse(tmp_path):
    rules = BreakoutTurboRules(10_000)
    shadow = ShadowLog(tmp_path / "shadow.jsonl")
    rt = DeskRuntime(rules, PaperExecutor(), shadow=shadow)
    state = AccountState.fresh(10_000)
    out = rt.propose(
        state,
        id="E2E3",
        symbol="BTCUSDT",
        side="long",
        entry=100_000,
        stop=99_000,
        target=102_000,
        p_win=0.20,  # negative EV
        dry_run=False,
    )
    assert out["executed"] is False
    assert "shadow" in out
    assert out["shadow"]["p_win"] == pytest.approx(0.20)
    lines = (tmp_path / "shadow.jsonl").read_text().strip().splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert "features" in rec


def test_terminal_adapter_writes_ticket(tmp_path):
    rules = BreakoutTurboRules(10_000)
    adapter = BreakoutTerminalAdapter(tmp_path / "tickets")
    rt = DeskRuntime(rules, adapter)
    state = AccountState.fresh(10_000)
    out = rt.propose(
        state,
        id="TK1",
        symbol="BTCUSDT",
        side="short",
        entry=100_000,
        stop=101_500,
        target=97_000,
        p_win=0.55,
    )
    assert out["executed"] is True
    path = Path(out["result"]["ticket_path"])
    assert path.exists()
    payload = json.loads(path.read_text())
    assert payload["venue"] == "breakout_turbo"
    assert "no official API" in payload["warning"]
    assert payload["ticket"]["symbol"] == "BTCUSDT"


def test_pass_then_refuse(tmp_path):
    rules = BreakoutTurboRules(10_000)
    rt = DeskRuntime(rules, PaperExecutor())
    state = AccountState.fresh(10_000)
    state.equity = rules.profit_target
    from breakout_turbo.risk import PropFirmRiskEngine
    PropFirmRiskEngine(rules).on_equity_update(state)
    out = rt.propose(
        state,
        id="E2E4",
        symbol="BTCUSDT",
        side="long",
        entry=100_000,
        stop=99_000,
        target=102_000,
        p_win=0.55,
    )
    assert out["executed"] is False
    assert "challenge_passed" in out["decision"]["reason"] or "halt" in out["decision"]["reason"]


def test_cli_rules_smoke():
    from breakout_turbo.cli import main
    # Should not raise
    main(["rules", "--balance", "25000"])


def test_costs_match_breakout_published():
    c = CostModel()
    assert c.fee_per_side == pytest.approx(0.0004)
    assert c.round_trip_fee == pytest.approx(0.0008)
    assert c.daily_swap == pytest.approx(0.00033)
