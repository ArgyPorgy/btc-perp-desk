"""Shadow-trade logging for skipped/filtered candidates.

Every decision records calibrated p_win, features, and counterfactual R so
the desk remains auditable even when the gate refuses the trade.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional


@dataclass
class ShadowRecord:
    id: str
    symbol: str
    side: str
    entry: float
    stop: float
    target: float
    book: str
    reason: str
    p_win: float
    ev_r: float
    r_tp_net: float
    r_sl_net: float
    features: dict = field(default_factory=dict)
    at_ms: int = 0
    result: Optional[str] = None
    R: Optional[float] = None
    counterfactual_note: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


class ShadowLog:
    def __init__(self, path: Optional[Path | str] = None):
        self.path = Path(path) if path else None
        self.records: list[ShadowRecord] = []

    def log(self, rec: ShadowRecord) -> ShadowRecord:
        if not rec.at_ms:
            rec.at_ms = int(time.time() * 1000)
        self.records.append(rec)
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as f:
                f.write(json.dumps(rec.as_dict()) + "\n")
        return rec

    def from_gate(
        self,
        gate_decision,
        *,
        id: str,
        symbol: str,
        side: str,
        entry: float,
        stop: float,
        target: float,
        book: str = "swing",
    ) -> ShadowRecord:
        return self.log(ShadowRecord(
            id=id,
            symbol=symbol,
            side=side,
            entry=entry,
            stop=stop,
            target=target,
            book=book,
            reason=gate_decision.reason,
            p_win=gate_decision.p_win,
            ev_r=gate_decision.ev_r,
            r_tp_net=gate_decision.r_tp_net,
            r_sl_net=gate_decision.r_sl_net,
            features=gate_decision.features,
            counterfactual_note="skipped by TradeGate; resolve later for counterfactual R",
        ))
