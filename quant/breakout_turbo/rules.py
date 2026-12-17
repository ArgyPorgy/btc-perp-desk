"""Breakout Prop Turbo 1-Step challenge rules (breakoutprop.com).

Configurable for any starting balance ($10k, $25k, $50k, ...). These numbers
are hard invariants enforced by PropFirmRiskEngine — never trail the static
floor up with profits, and daily reset is 00:30 UTC (Breakout's actual time).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Optional


# Breakout Turbo 1-Step defaults (fractions of starting / daily balance)
PROFIT_TARGET_PCT = 0.09  # +9% of starting balance
STATIC_MAX_DD_PCT = 0.03  # 3% fixed floor from start — NEVER trails up
DAILY_LOSS_PCT = 0.03  # 3% of equity/balance at daily reset
DAILY_RESET_HOUR_UTC = 0
DAILY_RESET_MINUTE_UTC = 30  # Breakout: 00:30 UTC (not Propr's 00:00)


@dataclass(frozen=True)
class BreakoutTurboRules:
    """Immutable Turbo 1-Step rule set for a given account size."""

    starting_balance: float
    profit_target_pct: float = PROFIT_TARGET_PCT
    static_max_dd_pct: float = STATIC_MAX_DD_PCT
    daily_loss_pct: float = DAILY_LOSS_PCT
    daily_reset_hour_utc: int = DAILY_RESET_HOUR_UTC
    daily_reset_minute_utc: int = DAILY_RESET_MINUTE_UTC
    # Internal circuit breakers (soft stops before hard breach)
    daily_circuit_breaker_pct: float = 0.0225  # stop new risk at -2.25% daily
    static_buffer_pct: float = 0.005  # keep 0.5% of start as permanent buffer
    # Fractional risk per trade (of starting balance)
    base_risk_pct: float = 0.01  # 1.0% sweet spot from audit prop sim
    min_risk_pct: float = 0.0075  # 0.75% floor when throttling
    max_risk_pct: float = 0.0125  # top-decile p_win may size up slightly
    max_room_fraction: float = 0.50  # never risk >50% of remaining room
    max_correlated_units: float = 1.0  # one full crypto directional risk unit

    def __post_init__(self) -> None:
        if self.starting_balance <= 0:
            raise ValueError("starting_balance must be positive")
        if not (0 < self.profit_target_pct < 1):
            raise ValueError("profit_target_pct out of range")
        if not (0 < self.static_max_dd_pct < 1):
            raise ValueError("static_max_dd_pct out of range")

    @property
    def profit_target(self) -> float:
        return self.starting_balance * (1.0 + self.profit_target_pct)

    @property
    def static_floor(self) -> float:
        """Fixed dollar floor — never moves up with profits."""
        return self.starting_balance * (1.0 - self.static_max_dd_pct)

    @property
    def buffered_static_floor(self) -> float:
        """Internal soft floor above the hard static floor."""
        return self.starting_balance * (1.0 - self.static_max_dd_pct + self.static_buffer_pct)

    def daily_reset_ms(self, now_ms: Optional[int] = None) -> int:
        """Most recent 00:30 UTC reset boundary at or before now."""
        if now_ms is None:
            now = datetime.now(timezone.utc)
        else:
            now = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc)
        reset_today = now.replace(
            hour=self.daily_reset_hour_utc,
            minute=self.daily_reset_minute_utc,
            second=0,
            microsecond=0,
        )
        if now < reset_today:
            reset_today = reset_today - timedelta(days=1)
        return int(reset_today.timestamp() * 1000)

    def daily_floor(self, day_start_equity: float) -> float:
        """Hard daily loss floor from the 00:30 UTC equity snapshot."""
        return day_start_equity * (1.0 - self.daily_loss_pct)

    def daily_circuit_floor(self, day_start_equity: float) -> float:
        """Soft day-stop: halt new risk before the hard 3% breach."""
        return day_start_equity * (1.0 - self.daily_circuit_breaker_pct)

    def binding_floor(self, day_start_equity: float) -> float:
        """Higher of static and daily hard floors (the binding failure line)."""
        return max(self.static_floor, self.daily_floor(day_start_equity))

    def passed(self, equity: float) -> bool:
        return equity >= self.profit_target

    def failed(self, equity: float, day_start_equity: float) -> bool:
        return equity < self.binding_floor(day_start_equity)


@dataclass
class AccountState:
    """Live / paper account snapshot used by the risk engine."""

    start_equity: float
    equity: float
    day_start_equity: float
    open_positions: list = field(default_factory=list)
    pending_orders: list = field(default_factory=list)
    closed_trades: list = field(default_factory=list)
    challenge_passed: bool = False
    trading_halted: bool = False
    halt_reason: str = ""

    @classmethod
    def fresh(cls, starting_balance: float) -> "AccountState":
        return cls(
            start_equity=starting_balance,
            equity=starting_balance,
            day_start_equity=starting_balance,
        )
