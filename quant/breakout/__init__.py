"""Breakout Prop Turbo 1-Step challenge framework.

Hard invariants for Breakout Turbo accounts only:
  - Profit target +9% of starting balance → halt new risk
  - Static max drawdown 3% floor from start (never trails up)
  - Daily loss 3% of equity at 00:30 UTC reset (equity = realized + unrealized)
  - Costs: 0.04%/side (0.08% RT), 0.033% daily swap at 00:00 UTC, configurable slippage
  - Leverage caps by symbol; size from stop + dollar risk, never from leverage
  - No third-party/social signal copying; own tested rules + calibrated meta-model only
"""

from .config import BreakoutTurboConfig, LEVERAGE_CAPS
from .costs import CostModel, round_trip_cost_pct
from .risk import PropRiskEngine, RiskDecision, AccountState

__all__ = [
    "BreakoutTurboConfig",
    "LEVERAGE_CAPS",
    "CostModel",
    "round_trip_cost_pct",
    "PropRiskEngine",
    "RiskDecision",
    "AccountState",
]
