"""Trade gate: calibrated p_win + positive net expectancy after Breakout costs.

Quarantines negative-expectancy paths (scalps disabled by default).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import numpy as np

from .costs import CostModel
from .model import net_expectancy
from .risk import PropFirmRiskEngine, RiskDecision
from .rules import AccountState


# Default: only take trades with EV > 0.05R after fees+slip (audit recommendation)
MIN_EDGE_R = 0.05
# Scalp book is quarantined — live audit: 17% win rate, -0.42R avg
SCALPS_ENABLED_DEFAULT = False


@dataclass
class GateDecision:
    take: bool
    reason: str
    p_win: float
    ev_r: float
    r_tp_net: float
    r_sl_net: float
    risk: Optional[RiskDecision] = None
    features: dict = field(default_factory=dict)
    quarantined: bool = False
    shadow: bool = False

    def as_dict(self) -> dict:
        return {
            "take": self.take,
            "reason": self.reason,
            "p_win": self.p_win,
            "ev_r": self.ev_r,
            "r_tp_net": self.r_tp_net,
            "r_sl_net": self.r_sl_net,
            "risk": self.risk.as_dict() if self.risk else None,
            "features": self.features,
            "quarantined": self.quarantined,
            "shadow": self.shadow,
        }


class TradeGate:
    """Primary side + calibrated meta-label + risk engine."""

    def __init__(
        self,
        risk_engine: PropFirmRiskEngine,
        costs: Optional[CostModel] = None,
        min_edge_r: float = MIN_EDGE_R,
        min_p_win: float = 0.0,
        scalps_enabled: bool = SCALPS_ENABLED_DEFAULT,
        allow_external_signals: bool = False,
    ):
        self.risk = risk_engine
        self.costs = costs or CostModel()
        self.min_edge_r = min_edge_r
        self.min_p_win = min_p_win
        self.scalps_enabled = scalps_enabled
        self.allow_external_signals = allow_external_signals

    def evaluate(
        self,
        state: AccountState,
        *,
        symbol: str,
        side: str,
        entry: float,
        stop: float,
        target_r: float = 2.0,
        p_win: float,
        book: str = "swing",
        source: str = "desk",
        features: Optional[dict] = None,
        corr_units: float = 1.0,
        nights_held_assumed: int = 0,
    ) -> GateDecision:
        features = features or {}

        # Compliance: Breakout bans copying third-party / social-media trade ideas
        if source in ("external", "social", "ct", "third_party") and not self.allow_external_signals:
            return GateDecision(
                take=False,
                reason="compliance_block: third-party/social signals disabled on Breakout Turbo",
                p_win=float(p_win),
                ev_r=0.0,
                r_tp_net=0.0,
                r_sl_net=0.0,
                features=features,
                quarantined=True,
                shadow=True,
            )

        # Quarantine negative-expectancy scalp path
        if book == "scalp" and not self.scalps_enabled:
            return GateDecision(
                take=False,
                reason="quarantine: scalp book disabled (audit: 17% WR, -0.42R avg)",
                p_win=float(p_win),
                ev_r=0.0,
                r_tp_net=0.0,
                r_sl_net=0.0,
                features=features,
                quarantined=True,
                shadow=True,
            )

        # Refuse uncalibrated vote-as-% if someone passes it flagged
        if features.get("prob_source") == "rule23_vote_as_pct":
            return GateDecision(
                take=False,
                reason="retired: Rule-23 vote-as-% is not a calibrated probability",
                p_win=float(p_win),
                ev_r=0.0,
                r_tp_net=0.0,
                r_sl_net=0.0,
                features=features,
                quarantined=True,
                shadow=True,
            )

        if features.get("prob_source") in ("vlm_chart", "llm_confidence"):
            return GateDecision(
                take=False,
                reason="retired: VLM/LLM confidence is not a trade probability",
                p_win=float(p_win),
                ev_r=0.0,
                r_tp_net=0.0,
                r_sl_net=0.0,
                features=features,
                quarantined=True,
                shadow=True,
            )

        p = float(np.clip(p_win, 0.0, 1.0))
        stop_dist = abs(entry - stop)
        r_tp_net, r_sl_net = self.costs.net_rr(
            entry, stop_dist, target_r, nights_held=nights_held_assumed
        )
        ev = net_expectancy(p, r_tp_net, r_sl_net)

        if p < self.min_p_win:
            return GateDecision(
                take=False,
                reason=f"p_win {p:.3f} < min_p_win {self.min_p_win:.3f}",
                p_win=p,
                ev_r=ev,
                r_tp_net=r_tp_net,
                r_sl_net=r_sl_net,
                features=features,
                shadow=True,
            )

        if ev <= self.min_edge_r:
            return GateDecision(
                take=False,
                reason=f"net_expectancy {ev:+.4f}R <= min_edge {self.min_edge_r:.4f}R",
                p_win=p,
                ev_r=ev,
                r_tp_net=r_tp_net,
                r_sl_net=r_sl_net,
                features=features,
                shadow=True,
            )

        # Top-decile modest size boost when p is high relative to base (capped by risk engine)
        boost = 1.0
        if p >= 0.45:
            boost = 1.15

        risk_dec = self.risk.assert_trade(
            state,
            symbol=symbol,
            side=side,
            entry=entry,
            stop=stop,
            corr_units=corr_units,
            p_win_boost=boost,
        )
        if not risk_dec.allowed:
            return GateDecision(
                take=False,
                reason=f"risk_refuse: {risk_dec.reason}",
                p_win=p,
                ev_r=ev,
                r_tp_net=r_tp_net,
                r_sl_net=r_sl_net,
                risk=risk_dec,
                features=features,
                shadow=True,
            )

        return GateDecision(
            take=True,
            reason="ok",
            p_win=p,
            ev_r=ev,
            r_tp_net=r_tp_net,
            r_sl_net=r_sl_net,
            risk=risk_dec,
            features=features,
            shadow=False,
        )
