"""Execution boundary: paper/sim + structured Breakout Terminal adapter hook.

Breakout has no official trading API. This module keeps execution abstracted:
  - PaperExecutor: local paper/sim matching Breakout Turbo rules exactly
  - BreakoutTerminalAdapter: emits structured trade tickets for manual/Terminal
    entry (never scrapes the UI; never copies third-party signals)

Every path runs PropFirmRiskEngine.assert_trade before any order is accepted.
"""

from __future__ import annotations

import json
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from .costs import CostModel
from .decide import GateDecision, TradeGate
from .risk import PropFirmRiskEngine
from .rules import AccountState, BreakoutTurboRules
from .shadow import ShadowLog, ShadowRecord


@dataclass
class TradeTicket:
    """Structured ticket for paper fill or Breakout Terminal handoff."""

    id: str
    symbol: str
    side: str
    entry: float
    stop: float
    target: float
    qty: float
    notional: float
    risk_pct: float
    p_win: float
    ev_r: float
    book: str = "swing"
    source: str = "desk"
    leverage_cap: float = 10.0
    note: str = ""
    created_ms: int = 0
    meta: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        d = asdict(self)
        if not d["created_ms"]:
            d["created_ms"] = int(time.time() * 1000)
        return d


class Executor(ABC):
    @abstractmethod
    def submit(self, ticket: TradeTicket, state: AccountState) -> dict:
        ...


class PaperExecutor(Executor):
    """In-process paper book. Risk assertions already passed by TradeGate."""

    def __init__(self, costs: Optional[CostModel] = None):
        self.costs = costs or CostModel()

    def submit(self, ticket: TradeTicket, state: AccountState) -> dict:
        if state.trading_halted or state.challenge_passed:
            return {"ok": False, "reason": state.halt_reason or "halted"}
        pos = {
            "id": ticket.id,
            "symbol": ticket.symbol,
            "side": ticket.side,
            "entry": ticket.entry,
            "stop": ticket.stop,
            "target": ticket.target,
            "qty": ticket.qty,
            "risk_pct": ticket.risk_pct,
            "book": ticket.book,
            "p_win": ticket.p_win,
            "ev_r": ticket.ev_r,
            "corr_group": "crypto_directional",
            "corr_units": 1.0,
            "opened_ms": ticket.created_ms or int(time.time() * 1000),
            "note": ticket.note,
            "partials": [],
        }
        state.open_positions.append(pos)
        return {"ok": True, "position": pos}


class BreakoutTerminalAdapter(Executor):
    """Writes a trade ticket JSON for Breakout Terminal / manual entry.

    Does not scrape Breakout's UI. Operator (or a separately approved automation
    confirmed in writing with Breakout support) submits the ticket.
    """

    def __init__(self, outbox: Path | str):
        self.outbox = Path(outbox)
        self.outbox.mkdir(parents=True, exist_ok=True)

    def submit(self, ticket: TradeTicket, state: AccountState) -> dict:
        path = self.outbox / f"{ticket.id}_{int(time.time())}.ticket.json"
        payload = {
            "venue": "breakout_turbo",
            "warning": (
                "Breakout has no official API. Submit this ticket via Breakout "
                "Terminal. Do not copy third-party/social signals."
            ),
            "account": {
                "start_equity": state.start_equity,
                "equity": state.equity,
                "day_start_equity": state.day_start_equity,
                "challenge_passed": state.challenge_passed,
            },
            "ticket": ticket.as_dict(),
        }
        path.write_text(json.dumps(payload, indent=2))
        return {"ok": True, "ticket_path": str(path)}


class DeskRuntime:
    """Glue: gate → shadow or execute → update halt flags."""

    def __init__(
        self,
        rules: BreakoutTurboRules,
        executor: Executor,
        gate: Optional[TradeGate] = None,
        shadow: Optional[ShadowLog] = None,
        costs: Optional[CostModel] = None,
    ):
        self.rules = rules
        self.costs = costs or CostModel()
        self.risk = PropFirmRiskEngine(rules, self.costs)
        self.gate = gate or TradeGate(self.risk, self.costs)
        self.executor = executor
        self.shadow = shadow or ShadowLog()

    def propose(
        self,
        state: AccountState,
        *,
        id: str,
        symbol: str,
        side: str,
        entry: float,
        stop: float,
        target: float,
        p_win: float,
        book: str = "swing",
        source: str = "desk",
        features: Optional[dict] = None,
        note: str = "",
        dry_run: bool = False,
    ) -> dict:
        target_r = abs(target - entry) / abs(entry - stop) if abs(entry - stop) > 0 else 0.0
        decision: GateDecision = self.gate.evaluate(
            state,
            symbol=symbol,
            side=side,
            entry=entry,
            stop=stop,
            target_r=target_r,
            p_win=p_win,
            book=book,
            source=source,
            features=features,
        )
        if not decision.take:
            rec = self.shadow.from_gate(
                decision,
                id=id,
                symbol=symbol,
                side=side,
                entry=entry,
                stop=stop,
                target=target,
                book=book,
            )
            return {
                "executed": False,
                "dry_run": dry_run,
                "decision": decision.as_dict(),
                "shadow": rec.as_dict(),
            }

        assert decision.risk is not None and decision.risk.allowed
        ticket = TradeTicket(
            id=id,
            symbol=symbol,
            side=side,
            entry=entry,
            stop=stop,
            target=target,
            qty=decision.risk.qty,
            notional=decision.risk.notional,
            risk_pct=decision.risk.risk_pct,
            p_win=decision.p_win,
            ev_r=decision.ev_r,
            book=book,
            source=source,
            leverage_cap=decision.risk.leverage_cap,
            note=note,
            created_ms=int(time.time() * 1000),
            meta={"features": features or {}},
        )
        if dry_run:
            return {
                "executed": False,
                "dry_run": True,
                "decision": decision.as_dict(),
                "ticket": ticket.as_dict(),
            }
        result = self.executor.submit(ticket, state)
        self.risk.on_equity_update(state)
        return {
            "executed": bool(result.get("ok")),
            "dry_run": False,
            "decision": decision.as_dict(),
            "ticket": ticket.as_dict(),
            "result": result,
        }
