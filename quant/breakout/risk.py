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

from .config import BreakoutTurboConfig, leverage_cap
from .costs import CostModel


class RiskRejectReason(str, Enum):
    ACCOUNT_FAILED = "account_failed"
    CHALLENGE_PASSED = "challenge_passed_halt_new_risk"
    DAILY_CIRCUIT_BREAKER = "daily_circuit_breaker"
    STATIC_BUFFER = "static_buffer_exhausted"
    OVERSIZED_VS_ROOM = "stop_plus_costs_exceed_room"
    OVERSIZED_VS_ROOM_FRAC = "uses_more_than_max_room_fraction"
    LEVERAGE_CAP = "exceeds_symbol_leverage_cap"
    MAX_NOTIONAL = "exceeds_max_position_notional"
    CORRELATED_EXPOSURE = "correlated_crypto_directional_cap"
    SCALP_QUARANTINED = "scalp_book_quarantined"
    EXTERNAL_SIGNAL = "third_party_or_social_signal_prohibited"
    INVALID_STOP = "invalid_or_zero_stop_distance"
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
    expectancy_r: Optional[float] = None
    is_external_signal: bool = False
    is_crypto: bool = True
    note: str = ""


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reason: Optional[RiskRejectReason]
    message: str
    qty: float = 0.0
    notional: float = 0.0
    dollar_risk: float = 0.0
    stop_loss_total: float = 0.0  # stop $ + fees + slip
    risk_pct_used: float = 0.0
    room_static: float = 0.0
    room_daily: float = 0.0
    room_binding: float = 0.0
    leverage_used: float = 0.0
    leverage_cap: float = 0.0


def utc_ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc)


def daily_reset_ms(now_ms: int, hour: int = 0, minute: int = 30) -> int:
    """Most recent Breakout daily reset (00:30 UTC) at or before now_ms."""
    dt = utc_ms_to_dt(now_ms)
    reset = dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if dt < reset:
        # before today's reset → use yesterday's
        from datetime import timedelta

        reset = reset - timedelta(days=1)
    return int(reset.timestamp() * 1000)


def crypto_directional_units(positions: Sequence[OpenPosition], side: str) -> float:
    """Count open crypto risk units on the same side (long or short)."""
    units = 0.0
    for p in positions:
        if not p.is_crypto:
            continue
        if p.side == side:
            units += 1.0
    return units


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
        """Update challenge_passed / account_failed flags from equity."""
        failed = state.equity < self.binding_floor(state) or state.equity <= self.static_floor()
        # Static floor is absolute; also fail if below static even if daily is higher
        failed = state.equity < self.static_floor() or state.equity < self.daily_floor(
            state.balance_at_daily_reset
        )
        passed = state.equity >= self.cfg.profit_target_equity
        return replace(state, account_failed=failed, challenge_passed=passed or state.challenge_passed)

    def throttled_risk_pct(self, state: AccountState) -> float:
        """Fractional risk, throttled as equity approaches daily or static floors."""
        cfg = self.cfg
        base = cfg.risk_pct_default
        rs, rd, rb = self.rooms(state)
        start = cfg.start_balance
        # Soft daily circuit: if daily drawdown from reset already ≥ breaker, risk → 0
        daily_dd_pct = (
            (state.balance_at_daily_reset - state.equity) / state.balance_at_daily_reset * 100.0
            if state.balance_at_daily_reset > 0
            else 0.0
        )
        if daily_dd_pct >= cfg.daily_circuit_breaker_pct:
            return 0.0
        # Static buffer: require start * static_buffer_pct room above static floor
        min_static_room = start * cfg.static_buffer_pct / 100.0
        if rs <= min_static_room:
            return 0.0
        # Throttle linearly as remaining binding room shrinks below 2× default dollar risk
        default_dollar = start * base / 100.0
        if rb < 2.0 * default_dollar:
            scale = max(0.0, rb / (2.0 * default_dollar))
            return max(0.0, min(base, cfg.risk_pct_min) * scale)
        # Slightly reduce toward min when daily dd approaches breaker
        if daily_dd_pct > 0:
            headroom = max(0.0, cfg.daily_circuit_breaker_pct - daily_dd_pct)
            frac = headroom / cfg.daily_circuit_breaker_pct
            return cfg.risk_pct_min + (base - cfg.risk_pct_min) * frac
        return base

    def size_from_stop(
        self, entry: float, stop: float, dollar_risk: float
    ) -> float:
        risk_px = abs(entry - stop)
        if risk_px <= 0 or entry <= 0:
            return 0.0
        return dollar_risk / risk_px

    def evaluate(self, state: AccountState, proposal: TradeProposal) -> RiskDecision:
        """Pre-trade risk assertion. Returns allow/deny with full audit fields."""
        cfg = self.cfg
        state = self.check_pass_fail(state)
        rs, rd, rb = self.rooms(state)
        lev_cap = cfg.leverage_for(proposal.symbol)

        def deny(reason: RiskRejectReason, msg: str) -> RiskDecision:
            return RiskDecision(
                allowed=False,
                reason=reason,
                message=msg,
                room_static=rs,
                room_daily=rd,
                room_binding=rb,
                leverage_cap=lev_cap,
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

        risk_px = abs(proposal.entry - proposal.stop)
        if risk_px <= proposal.entry * 1e-6 or risk_px <= 0:
            return deny(RiskRejectReason.INVALID_STOP, "stop distance is zero or on wrong side")

        # Expectancy gate when calibrated p_win provided
        if proposal.p_win is not None:
            from .costs import expectancy_net

            rr = proposal.target_r
            if proposal.target is not None and risk_px > 0:
                rr = abs(proposal.target - proposal.entry) / risk_px
            r_tp, r_sl, _ = self.costs.net_r_targets(proposal.entry, proposal.stop, rr)
            ev = (
                proposal.expectancy_r
                if proposal.expectancy_r is not None
                else expectancy_net(proposal.p_win, r_tp, r_sl)
            )
            if ev <= cfg.min_edge_r:
                return deny(
                    RiskRejectReason.NEGATIVE_EXPECTANCY,
                    f"E[R_net]={ev:.4f}R ≤ min_edge {cfg.min_edge_r}R (p_win={proposal.p_win:.3f})",
                )

        risk_pct = proposal.risk_pct if proposal.risk_pct is not None else self.throttled_risk_pct(state)
        if risk_pct <= 0:
            daily_dd = (
                (state.balance_at_daily_reset - state.equity) / state.balance_at_daily_reset * 100.0
                if state.balance_at_daily_reset > 0
                else 0.0
            )
            if daily_dd >= cfg.daily_circuit_breaker_pct:
                return deny(
                    RiskRejectReason.DAILY_CIRCUIT_BREAKER,
                    f"daily drawdown {daily_dd:.2f}% ≥ circuit breaker {cfg.daily_circuit_breaker_pct}%",
                )
            return deny(
                RiskRejectReason.STATIC_BUFFER,
                "insufficient room above static floor buffer; no new risk",
            )
        if not (0 < risk_pct <= cfg.risk_pct_max + 1e-9):
            return deny(
                RiskRejectReason.RISK_PCT_OUT_OF_BOUNDS,
                f"risk_pct {risk_pct}% outside (0, {cfg.risk_pct_max}%]",
            )

        # Correlated crypto directional cap
        if proposal.is_crypto:
            units = crypto_directional_units(state.positions, proposal.side)
            if units >= cfg.max_crypto_directional_units:
                return deny(
                    RiskRejectReason.CORRELATED_EXPOSURE,
                    f"already {units:.0f} crypto {proposal.side} unit(s) open; max {cfg.max_crypto_directional_units}",
                )

        dollar_risk = cfg.start_balance * risk_pct / 100.0
        qty = self.size_from_stop(proposal.entry, proposal.stop, dollar_risk)
        notional = qty * proposal.entry
        stop_loss_total = self.costs.stop_out_cost_usd(
            proposal.entry, proposal.stop, qty, include_slippage=True
        )

        # Remaining room must cover stop + fees + slip (and pending)
        remaining = rb - state.pending_risk_usd
        if stop_loss_total > remaining + 1e-9:
            return deny(
                RiskRejectReason.OVERSIZED_VS_ROOM,
                f"stop+fees+slip ${stop_loss_total:,.2f} > remaining room ${remaining:,.2f}",
            )
        if remaining > 0 and stop_loss_total > cfg.max_room_fraction_per_trade * remaining + 1e-9:
            return deny(
                RiskRejectReason.OVERSIZED_VS_ROOM_FRAC,
                f"trade uses {stop_loss_total / remaining:.0%} of room; max {cfg.max_room_fraction_per_trade:.0%}",
            )

        # Leverage cap
        equity = max(state.equity, 1e-9)
        lev_used = notional / equity
        if lev_used > lev_cap + 1e-9:
            # Downsize to leverage cap rather than silently overshoot
            max_notional = equity * lev_cap
            qty = max_notional / proposal.entry
            notional = max_notional
            dollar_risk = qty * risk_px
            stop_loss_total = self.costs.stop_out_cost_usd(
                proposal.entry, proposal.stop, qty, include_slippage=True
            )
            lev_used = lev_cap
            if stop_loss_total > remaining + 1e-9 or dollar_risk <= 0:
                return deny(
                    RiskRejectReason.LEVERAGE_CAP,
                    f"leverage cap {lev_cap}x forces size that still fails room checks",
                )

        max_notional = equity * cfg.max_position_notional_mult
        if notional > max_notional + 1e-9:
            return deny(
                RiskRejectReason.MAX_NOTIONAL,
                f"notional ${notional:,.0f} > max ${max_notional:,.0f}",
            )

        return RiskDecision(
            allowed=True,
            reason=None,
            message="ok",
            qty=qty,
            notional=notional,
            dollar_risk=dollar_risk,
            stop_loss_total=stop_loss_total,
            risk_pct_used=risk_pct,
            room_static=rs,
            room_daily=rd,
            room_binding=rb,
            leverage_used=lev_used,
            leverage_cap=lev_cap,
        )


def assert_static_floor_never_trails(
    start_balance: float, static_dd_pct: float, peak_equity: float
) -> float:
    """Static floor is a function of start only — peak equity must not raise it."""
    floor = start_balance * (1.0 - static_dd_pct / 100.0)
    # Explicitly ignore peak_equity
    _ = peak_equity
    return floor
