"""Hard Prop-Firm Risk Engine for Breakout Turbo 1-Step.

Every order must pass pre-trade assertions before a ticket can be emitted.
Static floor NEVER trails up. Daily floor resets at 00:30 UTC on equity
(realized + unrealized). Fractional risk replaces full-port 1x sizing.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional, Sequence

from .config import BreakoutTurboConfig
from .costs import CostModel, expectancy_net


class RiskRejectReason(str, Enum):
    ACCOUNT_FAILED = "account_failed"
    CHALLENGE_PASSED = "challenge_passed_halt_new_risk"
    DAILY_CIRCUIT_BREAKER = "daily_circuit_breaker"
    STATIC_BUFFER = "static_buffer_exhausted"
    OVERSIZED_VS_ROOM = "stop_plus_costs_exceed_room"
    OVERSIZED_VS_ROOM_FRAC = "uses_more_than_max_room_fraction"
    AGGREGATE_OPEN_RISK = "aggregate_open_risk_exceeds_room_cap"
    LEVERAGE_CAP = "exceeds_symbol_leverage_cap"
    MAX_NOTIONAL = "exceeds_max_position_notional"
    CORRELATED_EXPOSURE = "correlated_crypto_directional_cap"
    SCALP_QUARANTINED = "scalp_book_quarantined"
    EXTERNAL_SIGNAL = "third_party_or_social_signal_prohibited"
    INVALID_STOP = "invalid_or_zero_stop_distance"
    INVALID_TARGET = "invalid_target_side_or_distance"
    STOP_TOO_TIGHT = "stop_below_minimum_distance"
    COST_TOO_HIGH = "round_trip_cost_exceeds_max_r"
    MISSING_P_WIN = "calibrated_p_win_required"
    NEGATIVE_EXPECTANCY = "net_expectancy_below_min_edge"
    RISK_PCT_OUT_OF_BOUNDS = "risk_pct_outside_allowed_band"


@dataclass
class OpenPosition:
    symbol: str
    side: str  # "long" | "short"
    entry: float
    stop: float
    qty: float
    book: str = "swing"
    unrealized_pnl: float = 0.0
    is_crypto: bool = True
    max_hold_h: float = 120.0
    opened_ms: Optional[int] = None


@dataclass
class AccountState:
    """Live account snapshot used by the risk engine."""

    start_balance: float
    equity: float  # realized + mark-to-market unrealized
    balance_at_daily_reset: float  # equity snapshot at last 00:30 UTC
    positions: List[OpenPosition] = field(default_factory=list)
    pending_risk_usd: float = 0.0
    challenge_passed: bool = False
    account_failed: bool = False
    now_ms: Optional[int] = None

    @property
    def realized_equity_proxy(self) -> float:
        return self.equity


@dataclass(frozen=True)
class TradeProposal:
    symbol: str
    side: str
    entry: float
    stop: float
    target: Optional[float] = None
    target_r: float = 2.0
    book: str = "swing"
    risk_pct: Optional[float] = None  # of starting balance; None → config default
    p_win: Optional[float] = None
    expectancy_r: Optional[float] = None  # advisory only; never raises computed EV
    is_external_signal: bool = False
    is_crypto: bool = True
    note: str = ""
    max_hold_h: float = 120.0
    require_p_win: Optional[bool] = None  # None → use config.require_p_win


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reason: Optional[RiskRejectReason]
    message: str
    qty: float = 0.0
    notional: float = 0.0
    dollar_risk: float = 0.0
    stop_loss_total: float = 0.0  # stop $ + fees + slip + expected swap
    risk_pct_used: float = 0.0
    room_static: float = 0.0
    room_daily: float = 0.0
    room_binding: float = 0.0
    leverage_used: float = 0.0
    leverage_cap: float = 0.0
    expectancy_r: float = 0.0
    open_risk_usd: float = 0.0


def utc_ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)


def daily_reset_ms(now_ms: int, hour: int = 0, minute: int = 30) -> int:
    """Most recent Breakout daily reset (00:30 UTC) at or before now_ms."""
    from datetime import timedelta

    dt = utc_ms_to_dt(now_ms)
    reset = dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if dt < reset:
        reset = reset - timedelta(days=1)
    return int(reset.timestamp() * 1000)


def midnight_utc_ms(now_ms: int) -> int:
    """Most recent 00:00 UTC at or before now_ms (swap accrual boundary)."""
    from datetime import timedelta

    dt = utc_ms_to_dt(now_ms)
    mid = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if dt < mid:
        mid = mid - timedelta(days=1)
    return int(mid.timestamp() * 1000)


def crypto_directional_units(positions: Sequence[OpenPosition], side: str) -> float:
    """Count open crypto risk units on the same side (long or short)."""
    units = 0.0
    for p in positions:
        if not p.is_crypto:
            continue
        if p.side == side:
            units += 1.0
    return units


def stop_side_ok(side: str, entry: float, stop: float) -> bool:
    if side == "long":
        return stop < entry
    if side == "short":
        return stop > entry
    return False


def target_side_ok(side: str, entry: float, target: float) -> bool:
    if side == "long":
        return target > entry
    if side == "short":
        return target < entry
    return False


class PropRiskEngine:
    """Enforce Breakout Turbo invariants before any order can be placed."""

    def __init__(
        self,
        config: Optional[BreakoutTurboConfig] = None,
        costs: Optional[CostModel] = None,
    ):
        self.cfg = config or BreakoutTurboConfig()
        self.costs = costs or CostModel.from_config(self.cfg)

    def static_floor(self) -> float:
        return self.cfg.static_floor

    def daily_floor(self, balance_at_reset: float) -> float:
        return balance_at_reset * (1.0 - self.cfg.daily_loss_pct / 100.0)

    def binding_floor(self, state: AccountState) -> float:
        return max(self.static_floor(), self.daily_floor(state.balance_at_daily_reset))

    def rooms(self, state: AccountState) -> tuple[float, float, float]:
        """Return (room_static, room_daily, room_binding)."""
        rs = state.equity - self.static_floor()
        rd = state.equity - self.daily_floor(state.balance_at_daily_reset)
        return rs, rd, min(rs, rd)

    def check_pass_fail(self, state: AccountState) -> AccountState:
        """Update challenge_passed / account_failed. Sticky fail; floor uses <=."""
        # Equity exactly on the floor fails the account (Breakout: breach = fail)
        breached = state.equity <= self.static_floor() or state.equity <= self.daily_floor(
            state.balance_at_daily_reset
        )
        # Sticky: once failed, stay failed even if mark recovers (challenge already blown)
        failed = True if state.account_failed else breached
        passed = state.equity >= self.cfg.profit_target_equity or state.challenge_passed
        return replace(state, account_failed=failed, challenge_passed=passed)

    def daily_dd_pct(self, state: AccountState) -> float:
        if state.balance_at_daily_reset <= 0:
            return 0.0
        return (state.balance_at_daily_reset - state.equity) / state.balance_at_daily_reset * 100.0

    def throttled_risk_pct(self, state: AccountState) -> float:
        """Fractional risk ceiling after circuit breaker / static buffer / room scale."""
        cfg = self.cfg
        base = cfg.risk_pct_default
        rs, _, rb = self.rooms(state)
        start = cfg.start_balance
        daily_dd = self.daily_dd_pct(state)
        if daily_dd >= cfg.daily_circuit_breaker_pct:
            return 0.0
        min_static_room = start * cfg.static_buffer_pct / 100.0
        if rs <= min_static_room:
            return 0.0
        default_dollar = start * base / 100.0
        if rb < 2.0 * default_dollar:
            scale = max(0.0, rb / (2.0 * default_dollar))
            return max(0.0, min(base, cfg.risk_pct_min) * scale)
        if daily_dd > 0:
            headroom = max(0.0, cfg.daily_circuit_breaker_pct - daily_dd)
            frac = headroom / cfg.daily_circuit_breaker_pct
            return cfg.risk_pct_min + (base - cfg.risk_pct_min) * frac
        return base

    def open_positions_risk_usd(self, state: AccountState) -> float:
        """Stop-out $ for every open position (fees + slip + expected remaining swap)."""
        total = 0.0
        now = state.now_ms
        for p in state.positions:
            hold_left = float(p.max_hold_h or self.cfg.default_max_hold_h)
            if now is not None and p.opened_ms is not None:
                elapsed_h = max(0.0, (now - p.opened_ms) / 3_600_000.0)
                hold_left = max(0.0, hold_left - elapsed_h)
            total += self.costs.stop_out_cost_usd(
                p.entry, p.stop, p.qty, include_slippage=True, hold_hours=hold_left
            )
        return total

    def size_from_stop(self, entry: float, stop: float, dollar_risk: float) -> float:
        risk_px = abs(entry - stop)
        if risk_px <= 0 or entry <= 0:
            return 0.0
        return dollar_risk / risk_px

    def evaluate(self, state: AccountState, proposal: TradeProposal) -> RiskDecision:
        """Pre-trade risk assertion. Returns allow/deny with full audit fields."""
        cfg = self.cfg
        state = self.check_pass_fail(state)
        rs, rd, rb = self.rooms(state)
        open_risk = self.open_positions_risk_usd(state)
        lev_cap = cfg.leverage_for(proposal.symbol)
        hold_h = proposal.max_hold_h if proposal.max_hold_h is not None else cfg.default_max_hold_h

        def deny(reason: RiskRejectReason, msg: str, **extra) -> RiskDecision:
            return RiskDecision(
                allowed=False,
                reason=reason,
                message=msg,
                room_static=rs,
                room_daily=rd,
                room_binding=rb,
                leverage_cap=lev_cap,
                open_risk_usd=open_risk,
                **extra,
            )

        if state.account_failed:
            return deny(RiskRejectReason.ACCOUNT_FAILED, "equity at or below Breakout Turbo floor")
        if state.challenge_passed:
            return deny(
                RiskRejectReason.CHALLENGE_PASSED,
                f"profit target hit (${cfg.profit_target_equity:,.2f}); halt new risk",
            )
        if proposal.is_external_signal and not cfg.allow_external_signals:
            return deny(
                RiskRejectReason.EXTERNAL_SIGNAL,
                "Breakout prohibits copying third-party / social-media trade ideas",
            )
        if proposal.book == "scalp" and not cfg.scalp_book_enabled:
            return deny(
                RiskRejectReason.SCALP_QUARANTINED,
                "scalp book quarantined (negative expectancy after fees); swing/meta path only",
            )

        # --- Directional stop / target ---
        if not stop_side_ok(proposal.side, proposal.entry, proposal.stop):
            return deny(
                RiskRejectReason.INVALID_STOP,
                f"stop {proposal.stop} is on the wrong side of entry {proposal.entry} for {proposal.side}",
            )
        risk_px = abs(proposal.entry - proposal.stop)
        if risk_px <= 0:
            return deny(RiskRejectReason.INVALID_STOP, "stop distance is zero")

        min_stop = cfg.min_stop_pct * proposal.entry
        if risk_px < min_stop - 1e-12:
            return deny(
                RiskRejectReason.STOP_TOO_TIGHT,
                f"stop {risk_px / proposal.entry * 100:.3f}% < min {cfg.min_stop_pct * 100:.2f}% of entry",
            )

        rr = proposal.target_r
        target = proposal.target
        if target is not None:
            if not target_side_ok(proposal.side, proposal.entry, target):
                return deny(
                    RiskRejectReason.INVALID_TARGET,
                    f"target {target} is on the wrong side of entry {proposal.entry} for {proposal.side}",
                )
            rr = abs(target - proposal.entry) / risk_px
        else:
            side = 1 if proposal.side == "long" else -1
            target = proposal.entry + side * rr * risk_px

        # --- Always-on circuit breaker / static buffer / throttle ---
        throttled = self.throttled_risk_pct(state)
        daily_dd = self.daily_dd_pct(state)
        if daily_dd >= cfg.daily_circuit_breaker_pct or throttled <= 0:
            if daily_dd >= cfg.daily_circuit_breaker_pct:
                return deny(
                    RiskRejectReason.DAILY_CIRCUIT_BREAKER,
                    f"daily drawdown {daily_dd:.2f}% ≥ circuit breaker {cfg.daily_circuit_breaker_pct}%",
                )
            return deny(
                RiskRejectReason.STATIC_BUFFER,
                "insufficient room above static floor buffer; no new risk",
            )

        requested = proposal.risk_pct if proposal.risk_pct is not None else cfg.risk_pct_default
        if not (0 < requested <= cfg.risk_pct_max + 1e-9):
            return deny(
                RiskRejectReason.RISK_PCT_OUT_OF_BOUNDS,
                f"risk_pct {requested}% outside (0, {cfg.risk_pct_max}%]",
            )
        # Hard: never exceed the throttled ceiling
        risk_pct = min(requested, throttled)

        # --- Expectancy: p_win required for live/paper ---
        need_p = cfg.require_p_win if proposal.require_p_win is None else proposal.require_p_win
        if need_p and proposal.p_win is None:
            return deny(
                RiskRejectReason.MISSING_P_WIN,
                "calibrated p_win required for live/paper entries (use score / meta-model)",
            )

        r_tp, r_sl, cost_r = self.costs.net_r_targets(
            proposal.entry, proposal.stop, rr, hold_hours=hold_h
        )
        if cost_r > cfg.max_cost_r + 1e-12:
            return deny(
                RiskRejectReason.COST_TOO_HIGH,
                f"fee+slip+swap cost {cost_r:.3f}R > max {cfg.max_cost_r}R",
            )

        computed_ev = 0.0
        if proposal.p_win is not None:
            computed_ev = expectancy_net(proposal.p_win, r_tp, r_sl)
            # Never let a caller-supplied expectancy raise the gate
            if proposal.expectancy_r is not None:
                computed_ev = min(computed_ev, float(proposal.expectancy_r))
            if computed_ev <= cfg.min_edge_r:
                return deny(
                    RiskRejectReason.NEGATIVE_EXPECTANCY,
                    f"E[R_net]={computed_ev:.4f}R ≤ min_edge {cfg.min_edge_r}R (p_win={proposal.p_win:.3f})",
                    expectancy_r=computed_ev,
                )

        # Correlated crypto directional cap
        if proposal.is_crypto:
            units = crypto_directional_units(state.positions, proposal.side)
            if units >= cfg.max_crypto_directional_units:
                return deny(
                    RiskRejectReason.CORRELATED_EXPOSURE,
                    f"already {units:.0f} crypto {proposal.side} unit(s) open; "
                    f"max {cfg.max_crypto_directional_units}",
                )

        dollar_risk = cfg.start_balance * risk_pct / 100.0
        qty = self.size_from_stop(proposal.entry, proposal.stop, dollar_risk)
        notional = qty * proposal.entry
        stop_loss_total = self.costs.stop_out_cost_usd(
            proposal.entry,
            proposal.stop,
            qty,
            include_slippage=True,
            hold_hours=hold_h,
        )

        # Remaining room = binding room − open positions − other pending
        remaining = rb - open_risk - state.pending_risk_usd
        if stop_loss_total > remaining + 1e-9:
            return deny(
                RiskRejectReason.OVERSIZED_VS_ROOM,
                f"stop+fees+slip+swap ${stop_loss_total:,.2f} > remaining room ${remaining:,.2f} "
                f"(open ${open_risk:,.2f} + pending ${state.pending_risk_usd:,.2f})",
                expectancy_r=computed_ev,
            )
        if remaining > 0 and stop_loss_total > cfg.max_room_fraction_per_trade * remaining + 1e-9:
            return deny(
                RiskRejectReason.OVERSIZED_VS_ROOM_FRAC,
                f"trade uses {stop_loss_total / remaining:.0%} of remaining room; "
                f"max {cfg.max_room_fraction_per_trade:.0%}",
                expectancy_r=computed_ev,
            )
        # Aggregate open-risk cap across ALL open positions (incl. gold) + this trade
        aggregate = open_risk + stop_loss_total
        if rb > 0 and aggregate > cfg.max_aggregate_room_fraction * rb + 1e-9:
            return deny(
                RiskRejectReason.AGGREGATE_OPEN_RISK,
                f"aggregate open risk ${aggregate:,.2f} > {cfg.max_aggregate_room_fraction:.0%} "
                f"of binding room ${rb:,.2f}",
                expectancy_r=computed_ev,
            )

        # Leverage cap (downsize, then re-check room)
        equity = max(state.equity, 1e-9)
        lev_used = notional / equity
        if lev_used > lev_cap + 1e-9:
            max_notional = equity * lev_cap
            qty = max_notional / proposal.entry
            notional = max_notional
            dollar_risk = qty * risk_px
            stop_loss_total = self.costs.stop_out_cost_usd(
                proposal.entry, proposal.stop, qty, include_slippage=True, hold_hours=hold_h
            )
            lev_used = lev_cap
            risk_pct = dollar_risk / cfg.start_balance * 100.0
            remaining = rb - open_risk - state.pending_risk_usd
            if stop_loss_total > remaining + 1e-9 or dollar_risk <= 0:
                return deny(
                    RiskRejectReason.LEVERAGE_CAP,
                    f"leverage cap {lev_cap}x forces size that still fails room checks",
                    expectancy_r=computed_ev,
                )
            aggregate = open_risk + stop_loss_total
            if rb > 0 and aggregate > cfg.max_aggregate_room_fraction * rb + 1e-9:
                return deny(
                    RiskRejectReason.AGGREGATE_OPEN_RISK,
                    f"after leverage cap, aggregate open risk still exceeds room fraction",
                    expectancy_r=computed_ev,
                )

        max_notional = equity * cfg.max_position_notional_mult
        if notional > max_notional + 1e-9:
            return deny(
                RiskRejectReason.MAX_NOTIONAL,
                f"notional ${notional:,.0f} > max ${max_notional:,.0f}",
                expectancy_r=computed_ev,
            )

        return RiskDecision(
            allowed=True,
            reason=None,
            message="ok",
            qty=qty,
            notional=notional,
            dollar_risk=dollar_risk,
            stop_loss_total=stop_loss_total,
            risk_pct_used=risk_pct,  # post-throttle / post-leverage-cap
            room_static=rs,
            room_daily=rd,
            room_binding=rb,
            leverage_used=lev_used,
            leverage_cap=lev_cap,
            expectancy_r=computed_ev,
            open_risk_usd=open_risk,
        )


def assert_static_floor_never_trails(
    start_balance: float, static_dd_pct: float, peak_equity: float
) -> float:
    """Static floor is a function of start only — peak equity must not raise it."""
    _ = peak_equity
    return start_balance * (1.0 - static_dd_pct / 100.0)
