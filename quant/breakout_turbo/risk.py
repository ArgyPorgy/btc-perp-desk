"""Hard Prop-Firm Risk Engine for Breakout Turbo 1-Step.

Replaces full-port 1x sizing. Every order must pass pre-trade assertions:
  - fractional risk (0.75%–1.0% of starting balance, throttled near floors)
  - stop_loss_dollars + RT fees + slippage fits remaining daily AND static room
  - correlated crypto directional exposure ≤ 1 full risk unit
  - leverage + max-position caps enforced
  - halt new risk on challenge pass, hard fail, or circuit breaker
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from .costs import CostModel
from .leverage import leverage_cap, qty_from_risk
from .rules import AccountState, BreakoutTurboRules


CRYPTO_CORR_GROUP = "crypto_directional"


@dataclass
class RiskDecision:
    allowed: bool
    reason: str
    qty: float = 0.0
    notional: float = 0.0
    risk_pct: float = 0.0
    risk_dollars: float = 0.0
    stop_loss_dollars: float = 0.0
    room_static: float = 0.0
    room_daily: float = 0.0
    room_binding: float = 0.0
    leverage_cap: float = 0.0
    details: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "allowed": self.allowed,
            "reason": self.reason,
            "qty": self.qty,
            "notional": self.notional,
            "risk_pct": self.risk_pct,
            "risk_dollars": self.risk_dollars,
            "stop_loss_dollars": self.stop_loss_dollars,
            "room_static": self.room_static,
            "room_daily": self.room_daily,
            "room_binding": self.room_binding,
            "leverage_cap": self.leverage_cap,
            "details": self.details,
        }


def _side_sign(side: str) -> int:
    s = side.lower()
    if s in ("long", "buy", "1"):
        return 1
    if s in ("short", "sell", "-1"):
        return -1
    raise ValueError(f"unknown side: {side}")


def _corr_unit(position: dict) -> float:
    """Fractional correlated risk units already open (1.0 = full unit)."""
    return float(position.get("corr_units", 1.0))


class PropFirmRiskEngine:
    """Breakout Turbo risk guard — unbreakable pre-trade assertions."""

    def __init__(
        self,
        rules: BreakoutTurboRules,
        costs: Optional[CostModel] = None,
    ):
        self.rules = rules
        self.costs = costs or CostModel()

    # ----- floors / rooms -------------------------------------------------

    def rooms(self, state: AccountState) -> dict[str, float]:
        static_floor = self.rules.static_floor
        daily_floor = self.rules.daily_floor(state.day_start_equity)
        binding = max(static_floor, daily_floor)
        return {
            "static_floor": static_floor,
            "daily_floor": daily_floor,
            "binding_floor": binding,
            "room_static": state.equity - static_floor,
            "room_daily": state.equity - daily_floor,
            "room_binding": state.equity - binding,
            "circuit_daily_floor": self.rules.daily_circuit_floor(state.day_start_equity),
            "buffered_static_floor": self.rules.buffered_static_floor,
        }

    def mark_to_market_equity(
        self,
        state: AccountState,
        marks: dict[str, float],
    ) -> float:
        """Equity = start + closed PnL + unrealised (for daily-loss evaluation)."""
        eq = state.start_equity
        for t in state.closed_trades:
            eq += float(t.get("pnl", 0.0))
        for p in state.open_positions:
            px = marks.get(p["symbol"], p.get("mark", p["entry"]))
            side = _side_sign(p["side"])
            u = (px - p["entry"]) * side * p["qty"]
            eq += u + sum(float(q.get("pnl", 0.0)) for q in p.get("partials", []))
        return eq

    # ----- throttling -----------------------------------------------------

    def effective_risk_pct(self, state: AccountState, p_win_boost: float = 1.0) -> float:
        """Base risk throttled as equity approaches daily or static floor."""
        r = self.rooms(state)
        start = self.rules.starting_balance
        base = self.rules.base_risk_pct * 100.0  # percent units for callers
        # Remaining room vs starting balance
        room_frac_static = r["room_static"] / start
        room_frac_daily = r["room_daily"] / state.day_start_equity if state.day_start_equity > 0 else 0.0
        room_frac = min(room_frac_static, room_frac_daily)

        # Full base while >1.5% room on both; linear throttle down to min_risk
        if room_frac >= 0.015:
            risk = self.rules.base_risk_pct
        elif room_frac <= 0.005:
            risk = self.rules.min_risk_pct
        else:
            # interpolate between min and base as room goes 0.5% -> 1.5%
            t = (room_frac - 0.005) / 0.010
            risk = self.rules.min_risk_pct + t * (self.rules.base_risk_pct - self.rules.min_risk_pct)

        # Modest size-up only when far from floors and boost requested
        if p_win_boost > 1.0 and room_frac >= 0.02:
            risk = min(self.rules.max_risk_pct, risk * p_win_boost)
        return risk * 100.0  # return as percent (e.g. 1.0)

    # ----- correlation ----------------------------------------------------

    def open_corr_units(self, state: AccountState, side: str) -> float:
        """Sum of correlated crypto directional units already open on this side."""
        want = _side_sign(side)
        total = 0.0
        for p in list(state.open_positions) + list(state.pending_orders):
            if p.get("corr_group", CRYPTO_CORR_GROUP) != CRYPTO_CORR_GROUP:
                continue
            if _side_sign(p["side"]) == want:
                total += _corr_unit(p)
        return total

    # ----- halt conditions ------------------------------------------------

    def halt_check(self, state: AccountState) -> Optional[str]:
        rules = self.rules
        if state.trading_halted:
            return state.halt_reason or "trading_halted"
        if state.challenge_passed or rules.passed(state.equity):
            return "challenge_passed_halt_new_risk"
        if rules.failed(state.equity, state.day_start_equity):
            return "account_failed_below_floor"
        r = self.rooms(state)
        if state.equity <= r["circuit_daily_floor"]:
            return (
                f"daily_circuit_breaker: equity ${state.equity:,.2f} <= "
                f"soft day floor ${r['circuit_daily_floor']:,.2f} "
                f"(-{rules.daily_circuit_breaker_pct * 100:.2f}% from 00:30 UTC)"
            )
        if state.equity <= rules.buffered_static_floor:
            return (
                f"static_buffer: equity ${state.equity:,.2f} <= "
                f"buffered static floor ${rules.buffered_static_floor:,.2f}"
            )
        return None

    # ----- main pre-trade gate --------------------------------------------

    def assert_trade(
        self,
        state: AccountState,
        *,
        symbol: str,
        side: str,
        entry: float,
        stop: float,
        risk_pct: Optional[float] = None,
        corr_units: float = 1.0,
        p_win_boost: float = 1.0,
        max_position_notional: Optional[float] = None,
    ) -> RiskDecision:
        """Refuse any order that violates Breakout Turbo risk invariants."""
        rooms = self.rooms(state)
        halt = self.halt_check(state)
        if halt:
            return RiskDecision(
                allowed=False,
                reason=halt,
                room_static=rooms["room_static"],
                room_daily=rooms["room_daily"],
                room_binding=rooms["room_binding"],
                leverage_cap=leverage_cap(symbol),
            )

        stop_dist = abs(entry - stop)
        if stop_dist <= 0 or entry <= 0:
            return RiskDecision(allowed=False, reason="invalid_entry_or_stop", **{
                "room_static": rooms["room_static"],
                "room_daily": rooms["room_daily"],
                "room_binding": rooms["room_binding"],
                "leverage_cap": leverage_cap(symbol),
            })

        # Wrong-side stop
        sgn = _side_sign(side)
        if (entry - stop) * sgn <= 0:
            return RiskDecision(
                allowed=False,
                reason="stop_on_wrong_side_of_entry",
                room_static=rooms["room_static"],
                room_daily=rooms["room_daily"],
                room_binding=rooms["room_binding"],
                leverage_cap=leverage_cap(symbol),
            )

        # Correlated exposure
        open_u = self.open_corr_units(state, side)
        if open_u + corr_units > self.rules.max_correlated_units + 1e-9:
            return RiskDecision(
                allowed=False,
                reason=(
                    f"correlated_exposure: open {open_u:.2f} + new {corr_units:.2f} "
                    f"> max {self.rules.max_correlated_units:.2f} crypto directional units"
                ),
                room_static=rooms["room_static"],
                room_daily=rooms["room_daily"],
                room_binding=rooms["room_binding"],
                leverage_cap=leverage_cap(symbol),
                details={"open_corr_units": open_u, "new_corr_units": corr_units},
            )

        eff_pct = risk_pct if risk_pct is not None else self.effective_risk_pct(state, p_win_boost)
        # Risk is of STARTING balance (audit recommendation), not current equity
        risk_dollars = self.rules.starting_balance * (eff_pct / 100.0)

        qty, notional, lev_note = qty_from_risk(
            equity=state.equity,
            risk_pct=(risk_dollars / state.equity) * 100.0,  # convert to % of current equity for qty helper
            entry=entry,
            stop=stop,
            symbol=symbol,
            max_position_notional=max_position_notional,
        )

        # Actual dollar risk at this qty
        actual_risk = qty * stop_dist
        stop_loss = self.costs.stop_loss_dollars(qty, entry, stop, include_slippage_buffer=True)

        # If leverage capped the size below intended risk, that's fine — less risk.
        # But refuse if stop_loss cannot fit in remaining room.
        max_allowed = rooms["room_binding"] * self.rules.max_room_fraction
        if stop_loss > max_allowed + 1e-9:
            return RiskDecision(
                allowed=False,
                reason=(
                    f"oversized: stop_loss+fees+slip ${stop_loss:,.2f} exceeds "
                    f"{self.rules.max_room_fraction:.0%} of binding room "
                    f"(${max_allowed:,.2f}); room_binding=${rooms['room_binding']:,.2f}"
                ),
                qty=qty,
                notional=notional,
                risk_pct=eff_pct,
                risk_dollars=actual_risk,
                stop_loss_dollars=stop_loss,
                room_static=rooms["room_static"],
                room_daily=rooms["room_daily"],
                room_binding=rooms["room_binding"],
                leverage_cap=leverage_cap(symbol),
                details={"lev_note": lev_note},
            )

        # Also refuse if stop_loss would breach either hard floor outright
        if state.equity - stop_loss < rooms["binding_floor"]:
            return RiskDecision(
                allowed=False,
                reason=(
                    f"stop_would_breach_floor: equity ${state.equity:,.2f} - "
                    f"stop_loss ${stop_loss:,.2f} < binding ${rooms['binding_floor']:,.2f}"
                ),
                qty=qty,
                notional=notional,
                risk_pct=eff_pct,
                risk_dollars=actual_risk,
                stop_loss_dollars=stop_loss,
                room_static=rooms["room_static"],
                room_daily=rooms["room_daily"],
                room_binding=rooms["room_binding"],
                leverage_cap=leverage_cap(symbol),
            )

        # Static floor never trails — double-check against absolute static floor
        if state.equity - stop_loss < self.rules.static_floor:
            return RiskDecision(
                allowed=False,
                reason="stop_would_breach_static_floor",
                qty=qty,
                notional=notional,
                risk_pct=eff_pct,
                risk_dollars=actual_risk,
                stop_loss_dollars=stop_loss,
                room_static=rooms["room_static"],
                room_daily=rooms["room_daily"],
                room_binding=rooms["room_binding"],
                leverage_cap=leverage_cap(symbol),
            )

        return RiskDecision(
            allowed=True,
            reason="ok",
            qty=qty,
            notional=notional,
            risk_pct=eff_pct,
            risk_dollars=actual_risk,
            stop_loss_dollars=stop_loss,
            room_static=rooms["room_static"],
            room_daily=rooms["room_daily"],
            room_binding=rooms["room_binding"],
            leverage_cap=leverage_cap(symbol),
            details={"lev_note": lev_note, "corr_units": corr_units},
        )

    def on_equity_update(self, state: AccountState) -> AccountState:
        """Mark challenge pass / fail and halt flags after equity changes."""
        if self.rules.passed(state.equity):
            state.challenge_passed = True
            state.trading_halted = True
            state.halt_reason = "challenge_passed_halt_new_risk"
        elif self.rules.failed(state.equity, state.day_start_equity):
            state.trading_halted = True
            state.halt_reason = "account_failed_below_floor"
        elif state.equity <= self.rules.daily_circuit_floor(state.day_start_equity):
            state.trading_halted = True
            state.halt_reason = "daily_circuit_breaker"
        return state

    def maybe_roll_daily(
        self,
        state: AccountState,
        now_ms: int,
        last_reset_ms: Optional[int] = None,
    ) -> tuple[AccountState, int]:
        """Roll day_start_equity at 00:30 UTC. Returns (state, new_reset_ms)."""
        reset_ms = self.rules.daily_reset_ms(now_ms)
        if last_reset_ms is None or reset_ms > last_reset_ms:
            state.day_start_equity = state.equity
            # Clear daily circuit halt on new day (static fail / pass remain)
            if state.halt_reason == "daily_circuit_breaker":
                state.trading_halted = False
                state.halt_reason = ""
            return state, reset_ms
        return state, last_reset_ms if last_reset_ms is not None else reset_ms
