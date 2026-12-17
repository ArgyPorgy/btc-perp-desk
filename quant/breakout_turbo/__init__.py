"""Breakout Prop Turbo 1-Step challenge framework.

Hard invariants for Breakout Turbo accounts only. See `rules.py` and
`risk.py`. Calibrated win-probability meta-labeling lives in `model.py`;
execution is abstracted in `execution.py` (paper/sim + Breakout Terminal hook).
"""

from .rules import BreakoutTurboRules, AccountState
from .risk import PropFirmRiskEngine, RiskDecision
from .decide import TradeGate, GateDecision
from .costs import CostModel

__all__ = [
    "BreakoutTurboRules",
    "AccountState",
    "PropFirmRiskEngine",
    "RiskDecision",
    "TradeGate",
    "GateDecision",
    "CostModel",
]

__version__ = "1.0.0"
