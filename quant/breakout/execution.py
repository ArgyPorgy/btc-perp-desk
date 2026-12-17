"""Execution boundary: paper/sim + structured trade-ticket / Breakout Terminal adapter.

Breakout has no official trading API. Automation must stay on trader-built rules;
this module emits structured tickets for paper simulation or a human/Terminal hook.
UI scraping is intentionally not implemented.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol

from .decide import Decision
from .risk import AccountState, PropRiskEngine


class ExecMode(str, Enum):
    PAPER = "paper"
    SHADOW = "shadow"
    TICKET = "ticket"  # structured ticket for Breakout Terminal / manual entry
    LIVE_ADAPTER = "live_adapter"  # reserved; requires explicit adapter implementation


@dataclass
class TradeTicket:
    """Structured order intent after risk assertions. Safe to log / hand to Terminal."""

    ticket_id: str
    mode: str
    symbol: str
    side: str
    entry: float
    stop: float
    target: Optional[float]
    target_r: float
    qty: float
    notional: float
    dollar_risk: float
    risk_pct: float
    p_win: float
    expectancy_r: float
    leverage_used: float
    leverage_cap: float
    book: str
    setup_id: str
    note: str
    created_ms: int
    firm: str = "breakout_turbo"
    compliance: Dict[str, Any] = field(
        default_factory=lambda: {
            "no_third_party_signals": True,
            "no_off_the_shelf_pass_strategy": True,
            "sized_from_stop_not_leverage": True,
        }
    )

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def save(self, path: Path) -> None:
        Path(path).write_text(self.to_json())


class ExecutionAdapter(Protocol):
    def submit(self, ticket: TradeTicket) -> Dict[str, Any]:
        ...


class PaperAdapter:
    """Records tickets; does not place real orders."""

    def __init__(self):
        self.tickets: List[TradeTicket] = []

    def submit(self, ticket: TradeTicket) -> Dict[str, Any]:
        self.tickets.append(ticket)
        return {"status": "paper_accepted", "ticket_id": ticket.ticket_id}


class TicketFileAdapter:
    """Writes tickets to a directory for Breakout Terminal / manual execution."""

    def __init__(self, out_dir: Path):
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def submit(self, ticket: TradeTicket) -> Dict[str, Any]:
        path = self.out_dir / f"{ticket.ticket_id}.json"
        ticket.save(path)
        return {"status": "ticket_written", "path": str(path)}


def decision_to_ticket(
    decision: Decision,
    *,
    mode: ExecMode = ExecMode.PAPER,
    ticket_id: Optional[str] = None,
) -> Optional[TradeTicket]:
    if not decision.take or decision.risk is None or decision.candidate is None:
        return None
    c = decision.candidate
    r = decision.risk
    tid = ticket_id or f"T{int(time.time() * 1000)}"
    target = c.target
    if target is None and c.stop != c.entry:
        side = 1 if c.side == "long" else -1
        target = c.entry + side * c.target_r * abs(c.entry - c.stop)
    return TradeTicket(
        ticket_id=tid,
        mode=mode.value,
        symbol=c.symbol,
        side=c.side,
        entry=c.entry,
        stop=c.stop,
        target=target,
        target_r=c.target_r,
        qty=r.qty,
        notional=r.notional,
        dollar_risk=r.dollar_risk,
        risk_pct=r.risk_pct_used,
        p_win=decision.p_win,
        expectancy_r=decision.expectancy_r,
        leverage_used=r.leverage_used,
        leverage_cap=r.leverage_cap,
        book=c.book,
        setup_id=c.setup_id,
        note=c.note,
        created_ms=int(time.time() * 1000),
    )


def execute_decision(
    decision: Decision,
    adapter: ExecutionAdapter,
    *,
    mode: ExecMode = ExecMode.PAPER,
    risk_engine: Optional[PropRiskEngine] = None,
    state: Optional[AccountState] = None,
) -> Dict[str, Any]:
    """Final gate: re-assert risk if state provided, then submit ticket."""
    if not decision.take:
        return {"status": "skipped", "reason": decision.reason, "shadow": decision.to_shadow_record()}
    if risk_engine is not None and state is not None and decision.candidate is not None:
        from .risk import TradeProposal

        c = decision.candidate
        rd = risk_engine.evaluate(
            state,
            TradeProposal(
                symbol=c.symbol,
                side=c.side,
                entry=c.entry,
                stop=c.stop,
                target=c.target,
                target_r=c.target_r,
                book=c.book,
                p_win=decision.p_win,
                expectancy_r=decision.expectancy_r,
                is_external_signal=c.is_external_signal,
                is_crypto=c.is_crypto,
            ),
        )
        if not rd.allowed:
            return {"status": "rejected_pre_submit", "reason": rd.message}
    ticket = decision_to_ticket(decision, mode=mode)
    if ticket is None:
        return {"status": "no_ticket"}
    if mode == ExecMode.SHADOW:
        return {"status": "shadow_only", "ticket": asdict(ticket)}
    return adapter.submit(ticket)
