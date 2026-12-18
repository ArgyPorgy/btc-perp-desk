"""Trade decision gate: calibrated p_win + positive net expectancy after Breakout costs."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .config import BreakoutTurboConfig
from .costs import CostModel, expectancy_net
from .model import clip_probability
from .risk import (
    AccountState,
    PropRiskEngine,
    RiskDecision,
    TradeProposal,
    stop_side_ok,
    target_side_ok,
)


@dataclass
class CandidateTrade:
    symbol: str
    side: str
    entry: float
    stop: float
    target: Optional[float] = None
    target_r: float = 2.0
    book: str = "swing"
    p_win: Optional[float] = None
    features: Dict[str, float] = field(default_factory=dict)
    setup_id: str = ""
    note: str = ""
    is_external_signal: bool = False
    is_crypto: bool = True
    max_hold_h: float = 120.0
    require_p_win: Optional[bool] = None


@dataclass
class Decision:
    take: bool
    reason: str
    p_win: float
    expectancy_r: float
    r_tp_net: float
    r_sl_net: float
    cost_r: float
    risk: Optional[RiskDecision] = None
    shadow: bool = False
    candidate: Optional[CandidateTrade] = None

    def to_shadow_record(self) -> Dict[str, Any]:
        c = self.candidate
        return {
            "take": self.take,
            "reason": self.reason,
            "p_win": self.p_win,
            "expectancy_r": self.expectancy_r,
            "r_tp_net": self.r_tp_net,
            "r_sl_net": self.r_sl_net,
            "cost_r": self.cost_r,
            "symbol": c.symbol if c else None,
            "side": c.side if c else None,
            "entry": c.entry if c else None,
            "stop": c.stop if c else None,
            "target_r": c.target_r if c else None,
            "setup_id": c.setup_id if c else None,
            "features": c.features if c else {},
            "note": c.note if c else "",
            "risk_allowed": self.risk.allowed if self.risk else None,
            "risk_reason": self.risk.reason.value if self.risk and self.risk.reason else None,
            "qty": self.risk.qty if self.risk else 0.0,
            "dollar_risk": self.risk.dollar_risk if self.risk else 0.0,
        }


class DecisionEngine:
    """Gate every candidate on calibrated p_win and E[R_net] > min_edge."""

    def __init__(
        self,
        config: Optional[BreakoutTurboConfig] = None,
        costs: Optional[CostModel] = None,
        risk_engine: Optional[PropRiskEngine] = None,
    ):
        self.cfg = config or BreakoutTurboConfig()
        self.costs = costs or CostModel.from_config(self.cfg)
        self.risk = risk_engine or PropRiskEngine(self.cfg, self.costs)
        self.shadow_log: List[Dict[str, Any]] = []

    def net_expectancy(
        self,
        p_win: float,
        entry: float,
        stop: float,
        target_r: float,
        *,
        hold_hours: float = 120.0,
    ) -> tuple[float, float, float, float]:
        r_tp, r_sl, cost_r = self.costs.net_r_targets(
            entry, stop, target_r, hold_hours=hold_hours
        )
        ev = expectancy_net(p_win, r_tp, r_sl)
        return ev, r_tp, r_sl, cost_r

    def decide(self, state: AccountState, cand: CandidateTrade) -> Decision:
        # Directional guards (also enforced in PropRiskEngine)
        if not stop_side_ok(cand.side, cand.entry, cand.stop):
            d = Decision(
                take=False,
                reason=f"stop on wrong side of entry for {cand.side}",
                p_win=float(cand.p_win or 0.0),
                expectancy_r=0.0,
                r_tp_net=0.0,
                r_sl_net=0.0,
                cost_r=0.0,
                shadow=True,
                candidate=cand,
            )
            self.shadow_log.append(d.to_shadow_record())
            return d
        if cand.target is not None and not target_side_ok(cand.side, cand.entry, cand.target):
            d = Decision(
                take=False,
                reason=f"target on wrong side of entry for {cand.side}",
                p_win=float(cand.p_win or 0.0),
                expectancy_r=0.0,
                r_tp_net=0.0,
                r_sl_net=0.0,
                cost_r=0.0,
                shadow=True,
                candidate=cand,
            )
            self.shadow_log.append(d.to_shadow_record())
            return d

        need_p = self.cfg.require_p_win if cand.require_p_win is None else cand.require_p_win
        if need_p and cand.p_win is None:
            d = Decision(
                take=False,
                reason="calibrated p_win required",
                p_win=0.0,
                expectancy_r=0.0,
                r_tp_net=0.0,
                r_sl_net=0.0,
                cost_r=0.0,
                shadow=True,
                candidate=cand,
            )
            self.shadow_log.append(d.to_shadow_record())
            return d

        p = clip_probability(float(cand.p_win if cand.p_win is not None else 0.0))
        rr = cand.target_r
        if cand.target is not None and abs(cand.entry - cand.stop) > 0:
            rr = abs(cand.target - cand.entry) / abs(cand.entry - cand.stop)
        hold = cand.max_hold_h
        ev, r_tp, r_sl, cost_r = self.net_expectancy(p, cand.entry, cand.stop, rr, hold_hours=hold)

        if p < self.cfg.min_p_win:
            d = Decision(
                take=False,
                reason=f"p_win {p:.3f} < min_p_win {self.cfg.min_p_win}",
                p_win=p,
                expectancy_r=ev,
                r_tp_net=r_tp,
                r_sl_net=r_sl,
                cost_r=cost_r,
                shadow=True,
                candidate=cand,
            )
            self.shadow_log.append(d.to_shadow_record())
            return d

        if ev <= self.cfg.min_edge_r:
            d = Decision(
                take=False,
                reason=f"E[R_net]={ev:.4f}R ≤ min_edge {self.cfg.min_edge_r}R",
                p_win=p,
                expectancy_r=ev,
                r_tp_net=r_tp,
                r_sl_net=r_sl,
                cost_r=cost_r,
                shadow=True,
                candidate=cand,
            )
            self.shadow_log.append(d.to_shadow_record())
            return d

        proposal = TradeProposal(
            symbol=cand.symbol,
            side=cand.side,
            entry=cand.entry,
            stop=cand.stop,
            target=cand.target,
            target_r=rr,
            book=cand.book,
            p_win=p,
            expectancy_r=ev,
            is_external_signal=cand.is_external_signal,
            is_crypto=cand.is_crypto,
            note=cand.note,
            max_hold_h=hold,
            require_p_win=cand.require_p_win,
        )
        rd = self.risk.evaluate(state, proposal)
        if not rd.allowed:
            d = Decision(
                take=False,
                reason=rd.message,
                p_win=p,
                expectancy_r=rd.expectancy_r or ev,
                r_tp_net=r_tp,
                r_sl_net=r_sl,
                cost_r=cost_r,
                risk=rd,
                shadow=True,
                candidate=cand,
            )
            self.shadow_log.append(d.to_shadow_record())
            return d

        d = Decision(
            take=True,
            reason="passed expectancy + risk gates",
            p_win=p,
            expectancy_r=rd.expectancy_r or ev,
            r_tp_net=r_tp,
            r_sl_net=r_sl,
            cost_r=cost_r,
            risk=rd,
            shadow=False,
            candidate=cand,
        )
        return d
