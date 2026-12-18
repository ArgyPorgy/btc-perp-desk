"""Breakout Turbo cost model: fees, swap, slippage."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .config import BreakoutTurboConfig


@dataclass(frozen=True)
class CostModel:
    fee_per_side: float = 0.0004
    slippage_per_side: float = 0.0002
    daily_swap_pct: float = 0.00033

    @classmethod
    def from_config(cls, cfg: BreakoutTurboConfig) -> "CostModel":
        return cls(
            fee_per_side=cfg.fee_per_side,
            slippage_per_side=cfg.slippage_per_side,
            daily_swap_pct=cfg.daily_swap_pct,
        )

    @property
    def round_trip_pct(self) -> float:
        return 2.0 * (self.fee_per_side + self.slippage_per_side)

    def entry_exit_fee_usd(self, entry: float, exit_px: float, qty: float) -> float:
        return self.fee_per_side * (entry + exit_px) * abs(qty)

    def entry_exit_slip_usd(self, entry: float, exit_px: float, qty: float) -> float:
        return self.slippage_per_side * (entry + exit_px) * abs(qty)

    def round_trip_usd(self, entry: float, exit_px: float, qty: float) -> float:
        return self.entry_exit_fee_usd(entry, exit_px, qty) + self.entry_exit_slip_usd(
            entry, exit_px, qty
        )

    def swap_usd(self, notional: float, nights: float = 1.0) -> float:
        return abs(notional) * self.daily_swap_pct * max(0.0, float(nights))

    def expected_nights(self, max_hold_h: float) -> float:
        """UTC midnight rollovers expected over a hold of max_hold_h hours (conservative ceil)."""
        import math

        return float(math.ceil(max(0.0, max_hold_h) / 24.0)) if max_hold_h > 0 else 0.0

    def stop_out_cost_usd(
        self,
        entry: float,
        stop: float,
        qty: float,
        *,
        include_slippage: bool = True,
        hold_hours: float = 0.0,
    ) -> float:
        """Dollar loss if stop is hit, including fees (+ slip) + expected swap."""
        px_loss = abs(entry - stop) * abs(qty)
        fee = self.fee_per_side * (entry + stop) * abs(qty)
        slip = self.slippage_per_side * (entry + stop) * abs(qty) if include_slippage else 0.0
        swap = self.swap_usd(entry * abs(qty), self.expected_nights(hold_hours))
        return px_loss + fee + slip + swap

    def cost_in_r(
        self,
        entry: float,
        stop: float,
        rr: float = 2.0,
        *,
        hold_hours: float = 0.0,
    ) -> float:
        """Round-trip fee+slip (+ expected swap) expressed in R."""
        risk_px = abs(entry - stop)
        if risk_px <= 0:
            return float("inf")
        fee_slip_r = self.round_trip_pct * entry / risk_px
        nights = self.expected_nights(hold_hours)
        swap_r = (self.daily_swap_pct * nights * entry) / risk_px if nights else 0.0
        return fee_slip_r + swap_r

    def net_r_targets(
        self,
        entry: float,
        stop: float,
        rr: float = 2.0,
        *,
        hold_hours: float = 0.0,
    ) -> tuple[float, float, float]:
        """Return (R_tp_net, R_sl_net, cost_R) after fees+slip+expected swap."""
        cost_r = self.cost_in_r(entry, stop, rr, hold_hours=hold_hours)
        r_tp_net = rr - cost_r
        r_sl_net = 1.0 + cost_r
        return r_tp_net, r_sl_net, cost_r


def round_trip_cost_pct(
    fee_per_side: float = 0.0004, slippage_per_side: float = 0.0002
) -> float:
    return 2.0 * (fee_per_side + slippage_per_side)


def expectancy_net(
    p_win: float,
    r_tp_net: float,
    r_sl_net: float,
) -> float:
    """E[R_net] = p * R_tp_net - (1-p) * R_sl_net."""
    p = float(p_win)
    return p * r_tp_net - (1.0 - p) * r_sl_net
