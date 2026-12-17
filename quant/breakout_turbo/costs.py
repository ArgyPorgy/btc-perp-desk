"""Breakout Turbo cost model: fees, daily swap, slippage.

Breakout charges 0.04% fee per side (0.08% round-trip) and 0.033% daily swap
at 00:00 UTC. Slippage is a configurable buffer applied to every sizing,
R:R, and net-expectancy calculation.
"""

from __future__ import annotations

from dataclasses import dataclass


# Breakout published costs
FEE_PER_SIDE = 0.0004  # 0.04%
FEE_ROUND_TRIP = 0.0008  # 0.08%
DAILY_SWAP = 0.00033  # 0.033% charged at 00:00 UTC
DEFAULT_SLIPPAGE_PER_SIDE = 0.0002  # 0.02% buffer (configurable)


@dataclass(frozen=True)
class CostModel:
    fee_per_side: float = FEE_PER_SIDE
    daily_swap: float = DAILY_SWAP
    slippage_per_side: float = DEFAULT_SLIPPAGE_PER_SIDE

    @property
    def round_trip_fee(self) -> float:
        return 2.0 * self.fee_per_side

    @property
    def round_trip_slippage(self) -> float:
        return 2.0 * self.slippage_per_side

    @property
    def round_trip_total(self) -> float:
        """Fee + slippage buffer, both sides (excludes overnight swap)."""
        return self.round_trip_fee + self.round_trip_slippage

    def entry_cost_fraction(self) -> float:
        return self.fee_per_side + self.slippage_per_side

    def exit_cost_fraction(self) -> float:
        return self.fee_per_side + self.slippage_per_side

    def dollar_round_trip(self, notional: float) -> float:
        return notional * self.round_trip_total

    def dollar_fees_only(self, notional: float) -> float:
        return notional * self.round_trip_fee

    def swap_cost(self, notional: float, nights_held: int) -> float:
        """Overnight swap charged at 00:00 UTC per night held."""
        if nights_held <= 0:
            return 0.0
        return notional * self.daily_swap * nights_held

    def cost_in_R(self, entry: float, stop_distance: float, nights_held: int = 0) -> float:
        """Round-trip fee+slip (+ optional swap) expressed in R units."""
        if stop_distance <= 0:
            raise ValueError("stop_distance must be positive")
        frac = self.round_trip_total
        if nights_held > 0:
            frac += self.daily_swap * nights_held
        return frac * entry / stop_distance

    def net_rr(
        self,
        entry: float,
        stop_distance: float,
        reward_multiple: float,
        nights_held: int = 0,
    ) -> tuple[float, float]:
        """Return (R_tp_net, R_sl_net) after fee+slip+optional swap.

        R_sl_net is positive magnitude of a stop loss in R (usually ~1 + cost).
        R_tp_net is net reward in R after costs.
        """
        cost_r = self.cost_in_R(entry, stop_distance, nights_held)
        r_tp_net = reward_multiple - cost_r
        r_sl_net = 1.0 + cost_r
        return r_tp_net, r_sl_net

    def stop_loss_dollars(
        self,
        qty: float,
        entry: float,
        stop: float,
        include_slippage_buffer: bool = True,
    ) -> float:
        """Dollar loss if stop hits, including fees and optional slippage buffer."""
        risk_px = abs(entry - stop)
        pnl = qty * risk_px
        notional_entry = qty * entry
        notional_exit = qty * stop
        fees = self.fee_per_side * (notional_entry + notional_exit)
        slip = 0.0
        if include_slippage_buffer:
            slip = self.slippage_per_side * (notional_entry + notional_exit)
        return pnl + fees + slip
