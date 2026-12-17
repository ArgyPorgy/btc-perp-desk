"""Default Breakout Turbo desk configuration."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from .costs import DEFAULT_SLIPPAGE_PER_SIDE, FEE_PER_SIDE, DAILY_SWAP
from .decide import MIN_EDGE_R, SCALPS_ENABLED_DEFAULT
from .rules import (
    DAILY_LOSS_PCT,
    DAILY_RESET_HOUR_UTC,
    DAILY_RESET_MINUTE_UTC,
    PROFIT_TARGET_PCT,
    STATIC_MAX_DD_PCT,
)


@dataclass
class DeskConfig:
    # Account
    starting_balance: float = 10_000.0
    profit_target_pct: float = PROFIT_TARGET_PCT
    static_max_dd_pct: float = STATIC_MAX_DD_PCT
    daily_loss_pct: float = DAILY_LOSS_PCT
    daily_reset_hour_utc: int = DAILY_RESET_HOUR_UTC
    daily_reset_minute_utc: int = DAILY_RESET_MINUTE_UTC
    daily_circuit_breaker_pct: float = 0.0225
    static_buffer_pct: float = 0.005
    base_risk_pct: float = 0.01
    min_risk_pct: float = 0.0075
    max_risk_pct: float = 0.0125
    max_room_fraction: float = 0.50
    max_correlated_units: float = 1.0

    # Costs (Breakout)
    fee_per_side: float = FEE_PER_SIDE
    daily_swap: float = DAILY_SWAP
    slippage_per_side: float = DEFAULT_SLIPPAGE_PER_SIDE

    # Gate
    min_edge_r: float = MIN_EDGE_R
    min_p_win: float = 0.0
    scalps_enabled: bool = SCALPS_ENABLED_DEFAULT
    allow_external_signals: bool = False  # Breakout compliance

    # Meta-model
    logistic_C: float = 0.05
    use_platt: bool = True
    model_path: str = "quant/breakout_turbo/artifacts/meta_model.json"

    # Legacy kill switches
    full_port_enabled: bool = False  # KILLED — never re-enable on Turbo
    rule23_vote_as_pct_enabled: bool = False  # KILLED

    extra: dict = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


DEFAULT_CONFIG = DeskConfig()
