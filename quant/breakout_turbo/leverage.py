"""Per-symbol leverage caps auto-applied by Breakout (cannot be changed).

Always size from stop distance and dollar risk — never from leverage.
Leverage caps only constrain the maximum notional.
"""

from __future__ import annotations

from typing import Optional

# Breakout Turbo leverage caps (auto-applied by the platform)
BTC_CAP = 10.0
MAJOR_CAP = 5.0  # ETH, SOL, XRP, and other majors
MID_CAP = 3.0  # HYPE and mid-caps
SMALL_CAP = 2.0

MAJORS = frozenset({
    "ETHUSDT", "ETHUSD", "SOLUSDT", "SOLUSD", "XRPUSDT", "XRPUSD",
    "BNBUSDT", "ADAUSDT", "DOGEUSDT", "AVAXUSDT", "LINKUSDT", "DOTUSDT",
    "LTCUSDT", "BCHUSDT", "ATOMUSDT", "NEARUSDT", "UNIUSDT", "AAVEUSDT",
})
MID_CAPS = frozenset({
    "HYPEUSDT", "HYPEUSD", "SUIUSDT", "APTUSDT", "ARBUSDT", "OPUSDT",
    "INJUSDT", "TIAUSDT", "SEIUSDT", "WIFUSDT", "PEPEUSDT", "WLDUSDT",
})


def normalize_symbol(symbol: str) -> str:
    return symbol.upper().replace("-", "").replace("_", "").replace("/", "")


def leverage_cap(symbol: str) -> float:
    """Return Breakout's hard leverage cap for the symbol."""
    s = normalize_symbol(symbol)
    if s.startswith("BTC"):
        return BTC_CAP
    if s in MAJORS or s.startswith("ETH") or s.startswith("SOL") or s.startswith("XRP"):
        return MAJOR_CAP
    if s in MID_CAPS or s.startswith("HYPE"):
        return MID_CAP
    return SMALL_CAP


def max_notional(equity: float, symbol: str, override_cap: Optional[float] = None) -> float:
    """Maximum position notional = equity × leverage_cap."""
    cap = override_cap if override_cap is not None else leverage_cap(symbol)
    return equity * cap


def qty_from_risk(
    equity: float,
    risk_pct: float,
    entry: float,
    stop: float,
    symbol: str,
    max_position_notional: Optional[float] = None,
) -> tuple[float, float, str]:
    """Size qty from dollar risk / stop distance, then enforce leverage + max position.

    Returns (qty, notional, note). qty may be reduced to fit the leverage cap;
    if the reduced size cannot deliver the intended risk, the caller must refuse.
    """
    stop_dist = abs(entry - stop)
    if stop_dist <= 0 or entry <= 0:
        raise ValueError("invalid entry/stop for sizing")
    risk_dollars = equity * (risk_pct / 100.0)
    qty = risk_dollars / stop_dist
    notional = qty * entry
    cap_notional = max_notional(equity, symbol)
    if max_position_notional is not None:
        cap_notional = min(cap_notional, max_position_notional)
    note = "ok"
    if notional > cap_notional:
        qty = cap_notional / entry
        notional = cap_notional
        note = f"capped_by_leverage_{leverage_cap(symbol):g}x"
    return qty, notional, note
