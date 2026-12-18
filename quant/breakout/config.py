"""Breakout Turbo 1-Step account rules and desk defaults.

Configurable for any starting balance ($10k, $25k, $50k, …). Values mirror
Breakout Prop Turbo challenge terms as of the 2026 audit (breakoutprop.com).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Mapping


# Breakout auto-applies these leverage caps; they cannot be raised by the trader.
LEVERAGE_CAPS: Dict[str, float] = {
    "BTCUSDT": 10.0,
    "BTC": 10.0,
    "ETHUSDT": 5.0,
    "ETH": 5.0,
    "SOLUSDT": 5.0,
    "SOL": 5.0,
    "XRPUSDT": 5.0,
    "XRP": 5.0,
    "HYPEUSDT": 3.0,
    "HYPE": 3.0,
    "XAUUSDT": 5.0,
    "XAU": 5.0,
}

# Mid-cap / small-cap defaults when symbol is unknown
DEFAULT_MID_CAP_LEVERAGE = 3.0
DEFAULT_SMALL_CAP_LEVERAGE = 2.0

# Champion meta-model (2020–2026 confluence_trend walk-forward).
# Swing cost checks use a hold inside the 72h label horizon .. 120h swap buffer.
DEFAULT_MODEL_C = 0.002
DEFAULT_CALIBRATION = "none"  # none | platt | isotonic
DEFAULT_SWING_STOP_MULT = 2.0
DEFAULT_SWING_RR = 2.0
DEFAULT_SWING_HORIZON = 72
DEFAULT_SETUP_MIN_GAP = 12
DEFAULT_MAX_HOLD_H = 120.0

# Major alts that share the 5x bucket with ETH/SOL/XRP
MAJOR_5X = frozenset(
    {
        "BNBUSDT",
        "ADAUSDT",
        "DOGEUSDT",
        "AVAXUSDT",
        "LINKUSDT",
        "DOTUSDT",
        "LTCUSDT",
        "BCHUSDT",
        "MATICUSDT",
        "NEARUSDT",
        "UNIUSDT",
        "ATOMUSDT",
    }
)


def leverage_cap(symbol: str) -> float:
    """Return Breakout's hard leverage cap for a symbol."""
    s = symbol.upper().replace("-", "").replace("_", "")
    if not s.endswith("USDT") and s not in ("BTC", "ETH", "SOL", "XRP", "HYPE", "XAU"):
        s = s + "USDT" if len(s) <= 5 else s
    if s in LEVERAGE_CAPS:
        return LEVERAGE_CAPS[s]
    base = s.replace("USDT", "")
    if base in LEVERAGE_CAPS:
        return LEVERAGE_CAPS[base]
    if s in MAJOR_5X or base + "USDT" in MAJOR_5X:
        return 5.0
    # Unknown mid/small: use the stricter 2x small-cap default
    return DEFAULT_SMALL_CAP_LEVERAGE


@dataclass(frozen=True)
class BreakoutTurboConfig:
    """Immutable Turbo 1-Step challenge parameters for one account size."""

    start_balance: float = 10_000.0
    profit_target_pct: float = 9.0  # +9% of starting balance
    static_max_dd_pct: float = 3.0  # fixed floor; NEVER trails up
    daily_loss_pct: float = 3.0  # of balance at daily reset
    daily_reset_hour_utc: int = 0
    daily_reset_minute_utc: int = 30  # Breakout: 00:30 UTC (not 00:00)

    # Costs (Breakout)
    fee_per_side: float = 0.0004  # 0.04%
    daily_swap_pct: float = 0.00033  # 0.033% at 00:00 UTC
    slippage_per_side: float = 0.0002  # configurable buffer (default 2 bps/side)

    # Fractional risk (replaces full-port 1x)
    risk_pct_min: float = 0.75
    risk_pct_max: float = 1.0
    risk_pct_default: float = 1.0
    # Internal circuit breakers (soft stops before hard 3% breach)
    daily_circuit_breaker_pct: float = 2.25  # stop new risk for the day
    static_buffer_pct: float = 0.50  # keep ≥0.5% of start above static floor
    max_room_fraction_per_trade: float = 0.50  # stop+fees+slip ≤ 50% of remaining room

    # Correlated exposure: one full crypto directional risk unit
    max_crypto_directional_units: float = 1.0

    # Expectancy gate
    min_edge_r: float = 0.05  # E[R_net] > this after fees+slip
    min_p_win: float = 0.0  # optional absolute floor; expectancy is primary
    require_p_win: bool = True  # live/paper entries must supply calibrated p_win

    # Quarantine negative-expectancy paths
    scalp_book_enabled: bool = False  # audit: scalps 17% WR, -0.42R avg

    # Third-party / social signal copying is prohibited on Breakout
    allow_external_signals: bool = False

    # Stop / cost guards
    min_stop_pct: float = 0.004  # 0.4% of entry (matches setup_scan MIN_RISK)
    max_cost_r: float = 0.25  # reject if fee+slip+expected swap > 0.25R
    max_aggregate_room_fraction: float = 0.50  # all open risk ≤ 50% of binding room
    # Expected-swap window for swing checks. Stays inside the 72h–120h swing horizon
    # (triple-barrier label is 72h; 120h is the conservative overnight buffer).
    default_max_hold_h: float = DEFAULT_MAX_HOLD_H

    # Meta-model — direct log-loss logistic; Platt on small slices failed the ECE gate
    model_C: float = DEFAULT_MODEL_C  # L2 logistic inverse regularization
    calibration: str = DEFAULT_CALIBRATION  # none | platt | isotonic
    embargo_hours: float = 24.0

    # Max notional as multiple of equity (safety; leverage cap also binds)
    max_position_notional_mult: float = 10.0

    extra_leverage_caps: Mapping[str, float] = field(default_factory=dict)

    @property
    def profit_target_equity(self) -> float:
        return self.start_balance * (1.0 + self.profit_target_pct / 100.0)

    @property
    def static_floor(self) -> float:
        """Fixed dollar floor from starting balance; never moves with profits."""
        return self.start_balance * (1.0 - self.static_max_dd_pct / 100.0)

    @property
    def round_trip_fee_pct(self) -> float:
        return 2.0 * self.fee_per_side

    @property
    def round_trip_slip_pct(self) -> float:
        return 2.0 * self.slippage_per_side

    @property
    def round_trip_cost_pct(self) -> float:
        return self.round_trip_fee_pct + self.round_trip_slip_pct

    def leverage_for(self, symbol: str) -> float:
        s = symbol.upper()
        if s in self.extra_leverage_caps:
            return float(self.extra_leverage_caps[s])
        return leverage_cap(s)


# Sensible presets
TURBO_10K = BreakoutTurboConfig(start_balance=10_000.0)
TURBO_25K = BreakoutTurboConfig(start_balance=25_000.0)
TURBO_50K = BreakoutTurboConfig(start_balance=50_000.0)
