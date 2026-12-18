"""Paper trading desk for Binance USDT perps (BTC, ETH, HYPE). Every call is recorded and scored automatically.

Prop rules (Breakout Turbo 1-Step ONLY — breakoutprop.com): pass at +9% of starting balance. FAIL on either:
  max drawdown 3%, STATIC: equity below start*(1-3%) (the floor NEVER trails up with profits)
  daily loss 3%: equity (realized + unrealized) below 97% of the balance at 00:30 UTC (Breakout's daily reset).
The binding floor is the higher of the two. FRACTIONAL RISK (audit upgrade): default 0.75%–1.0% of starting
balance per trade, sized from stop distance; full-port 1x is DISABLED. A hard PropRiskEngine (quant/breakout)
refuses any order whose stop + Breakout fees (0.04%/side) + slippage buffer exceeds remaining room, breaches
the symbol leverage cap, or adds a second correlated crypto directional unit. Challenge pass (+9%) halts new risk.

Two books share one account:
  swing  tested setups (S10/S20/B20 on BTC) + calibrated meta-label gate, ~1% risk, 4h triggers.
  scalp  QUARANTINED by default (audit: 17% win rate, -0.42R avg). Pass --allow-scalp to override for research only.

  python3 paper_desk.py                 # process orders/positions against closed candles, print report
  python3 paper_desk.py add --id A --side long --trigger close_above --level 79732 --stop low_since:2026-10-24T12:00 \
        --target-r 2 --expires 2026-10-26T12:00 --oco G1 --note "reclaim long" --p-win 0.45
  python3 paper_desk.py add --id M --side short --trigger market --stop 80400 --target 78450 --p-win 0.44
  python3 paper_desk.py cancel A
  python3 paper_desk.py close POSITION_ID
  python3 paper_desk.py modify L1 --stop 79500
  python3 paper_desk.py journal "- 1h: ...\\n- DECISION: HOLD ..."
  python3 paper_desk.py shadow --id S1 --side long --entry 80409 --at 2026-10-29T14:15 --stop 79990 --target 81037 \
        --why "filtered by expectancy gate" --p-win 0.38
Shadow trades log calibrated p_win / features / counterfactual R. Lessons: paper/lessons.md.
Framework CLI: python3 -m breakout.cli dry-run | risk-demo | train | shadow-decide

Rules: triggers 'close_above' / 'close_below' fill at the CLOSE of the first candle of --tf (default 4h) beyond the
level; 'limit' fills when a 5m candle trades THROUGH the level. If stop and target are both touched in the same candle
the stop counts (conservative). Fees 0.04% per side (Breakout). Size = (risk% of start) / stop distance.
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from fapi import base  # Binance futures REST, or the local fallback where it is geo-blocked

# Breakout Turbo risk / costs (hard invariants)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from breakout.config import BreakoutTurboConfig, leverage_cap  # noqa: E402
from breakout.costs import CostModel  # noqa: E402
from breakout.risk import (  # noqa: E402
    AccountState,
    OpenPosition,
    PropRiskEngine,
    TradeProposal,
    daily_reset_ms,
)

REST = base()
# Defaults for constants / CLI help; live evaluation always builds per-account config from s["start_equity"]
_DEFAULT_CFG = BreakoutTurboConfig()
FEE = _DEFAULT_CFG.fee_per_side  # 0.04% Breakout
SLIP_BUFFER = _DEFAULT_CFG.slippage_per_side
DAILY_SWAP_PCT = _DEFAULT_CFG.daily_swap_pct
SYMBOLS = ("BTCUSDT", "ETHUSDT", "HYPEUSDT", "XAUUSDT")
SCALP_RISK, SCALP_DAY_STOP, MAX_OPEN = 0.2, 1.0, 1
SCALP_BOOK_ENABLED = False  # quarantine negative-expectancy scalps (audit)
NOTIONAL = None  # retired: size from stop + fractional risk, never full-port notional
FULL_PORT = False  # KILLED — full-port 1x blew accounts 1–3 on a 3% Turbo floor
LEVERAGE = 1.0  # informational only; Breakout symbol caps enforced by PropRiskEngine
TP1_FRAC = 0.5
TRAIL_R = 1.0
MAX_SLIP_R = 0.35
TARGET_PCT = _DEFAULT_CFG.profit_target_pct
MAX_DD_PCT = _DEFAULT_CFG.static_max_dd_pct
DAILY_PCT = _DEFAULT_CFG.daily_loss_pct
DAILY_RESET_HOUR = _DEFAULT_CFG.daily_reset_hour_utc  # 0
DAILY_RESET_MINUTE = _DEFAULT_CFG.daily_reset_minute_utc  # 30 — Breakout, not 00:00 Propr
DEFAULT_RISK_PCT = _DEFAULT_CFG.risk_pct_default  # 1.0% of starting balance
# Swing cost/expectancy hold. Triple-barrier labels use 72h; this stays inside 72–120h.
SWING_HOLD_H = float(_DEFAULT_CFG.default_max_hold_h)


def config_for_account(s, *, allow_scalp: bool = False) -> BreakoutTurboConfig:
    """Per-account Turbo config — start_balance must match the challenge size ($10k/$25k/…)."""
    scalp = bool(allow_scalp or s.get("scalp_book_enabled", SCALP_BOOK_ENABLED))
    return BreakoutTurboConfig(
        start_balance=float(s["start_equity"]),
        scalp_book_enabled=scalp,
    )


def costs_for_account(s, *, allow_scalp: bool = False) -> CostModel:
    return CostModel.from_config(config_for_account(s, allow_scalp=allow_scalp))


def risk_engine_for_account(s, *, allow_scalp: bool = False) -> PropRiskEngine:
    cfg = config_for_account(s, allow_scalp=allow_scalp)
    return PropRiskEngine(cfg, CostModel.from_config(cfg))


def _now_ms():
    return int(time.time() * 1000)


def day_reset_ms(now_ms=None):
    """Most recent Breakout daily reset (00:30 UTC)."""
    return daily_reset_ms(
        now_ms if now_ms is not None else _now_ms(),
        hour=DAILY_RESET_HOUR,
        minute=DAILY_RESET_MINUTE,
    )


def _ledger_balance_at(s, cutoff_ms):
    """Realized ledger equity as of cutoff_ms (closed PnL + partials before cutoff)."""
    bal = s["start_equity"]
    for x in s["closed"]:
        if x["closed_ms"] < cutoff_ms:
            bal += x["pnl"]
        else:
            bal += sum(q["pnl"] for q in x.get("partials", []) if q["at_ms"] < cutoff_ms)
    for p in s["positions"]:
        bal += sum(q["pnl"] for q in p.get("partials", []) if q["at_ms"] < cutoff_ms)
    return bal


def day_start_balance(s, now_ms=None):
    """Equity snapshot at last 00:30 UTC reset (prefer persisted mark snapshot)."""
    day0 = day_reset_ms(now_ms)
    snap = s.get("balance_at_daily_reset")
    if snap is not None and s.get("daily_reset_ms") == day0:
        return float(snap)
    return _ledger_balance_at(s, day0)


def mark_equity(s, prices=None):
    """Equity = cash equity field already includes realized; add unrealized if prices given."""
    eq = s["equity"]
    if not prices:
        return eq
    u = 0.0
    for p in s["positions"]:
        px = prices.get(sym(p))
        if px is None:
            continue
        side = 1 if p["side"] == "long" else -1
        u += (px - p["entry"]) * side * p["qty"]
    return eq + u


def floor(s, now_ms=None, prices=None):
    """Fail if mark-to-market equity breaches static or daily floor (00:30 UTC reset)."""
    static = s["start_equity"] * (1 - MAX_DD_PCT / 100)
    daily = day_start_balance(s, now_ms) * (1 - DAILY_PCT / 100)
    return max(static, daily)


def open_risk(s, *, allow_scalp: bool = False):
    """$ lost if every open position and pending order hit its stop, fees+slip+swap included."""
    costs = costs_for_account(s, allow_scalp=allow_scalp)
    r = 0.0
    for p in s["positions"]:
        r += costs.stop_out_cost_usd(
            p["entry"], p["stop"], p["qty"],
            include_slippage=True,
            hold_hours=float(p.get("max_hold_h", SWING_HOLD_H)),
        )
    return r + sum(pending_risk(s, o, allow_scalp=allow_scalp) for o in s["orders"])


def pending_risk(s, o, *, allow_scalp: bool = False):
    """Estimated dollar risk of a pending order including fee + slippage + expected swap."""
    costs = costs_for_account(s, allow_scalp=allow_scalp)
    risk_pct = o.get("risk_pct") or s.get("risk_pct") or DEFAULT_RISK_PCT
    start = s["start_equity"]
    hold = float(o.get("max_hold_h", SWING_HOLD_H))
    if isinstance(o.get("stop"), (int, float)) and o.get("level"):
        dollar = start * risk_pct / 100
        risk_px = abs(o["level"] - o["stop"])
        if risk_px > 0:
            qty = dollar / risk_px
            return costs.stop_out_cost_usd(
                o["level"], o["stop"], qty, include_slippage=True, hold_hours=hold
            )
    return start * risk_pct / 100 * 1.2


def account_state_from_desk(s, prices=None, now_ms=None, *, allow_scalp: bool = False,
                            exclude_pending_id=None):
    """Build breakout.AccountState from paper_desk JSON state (MTM when prices given)."""
    now_ms = now_ms if now_ms is not None else _now_ms()
    eq = mark_equity(s, prices)
    positions = []
    for p in s["positions"]:
        u = 0.0
        if prices and sym(p) in prices:
            side = 1 if p["side"] == "long" else -1
            u = (prices[sym(p)] - p["entry"]) * side * p["qty"]
        positions.append(
            OpenPosition(
                symbol=sym(p),
                side=p["side"],
                entry=p["entry"],
                stop=p["stop"],
                qty=p["qty"],
                book=p.get("book", "swing"),
                unrealized_pnl=u,
                is_crypto=sym(p) != "XAUUSDT",
                max_hold_h=float(p.get("max_hold_h", SWING_HOLD_H)),
                opened_ms=p.get("opened_ms"),
            )
        )
    start = s["start_equity"]
    cfg = config_for_account(s, allow_scalp=allow_scalp)
    passed = eq >= cfg.profit_target_equity or bool(s.get("challenge_passed"))
    # Sticky fail from state OR current breach (<= floor)
    failed = bool(s.get("account_failed")) or eq <= floor(s, now_ms, prices)
    pending = sum(
        pending_risk(s, o, allow_scalp=allow_scalp)
        for o in s["orders"]
        if exclude_pending_id is None or o.get("id") != exclude_pending_id
    )
    return AccountState(
        start_balance=start,
        equity=eq,
        balance_at_daily_reset=day_start_balance(s, now_ms),
        positions=positions,
        pending_risk_usd=pending,
        challenge_passed=passed,
        account_failed=failed,
        now_ms=now_ms,
    )


def fetch_mark_prices(s, extra_symbols=None):
    """Live/mark prices for ALL open + pending (+ extra) symbols. Never returns None."""
    syms = {"BTCUSDT"}
    for p in s.get("positions", []) + s.get("orders", []):
        syms.add(sym(p))
    if extra_symbols:
        syms |= {x.upper() for x in extra_symbols}
    return {x: price_now(x) for x in sorted(syms)}


def persist_daily_reset(s, prices, now_ms=None, events=None):
    """Write balance_at_daily_reset = max(ledger, mark equity) at each new 00:30 UTC."""
    now_ms = now_ms if now_ms is not None else _now_ms()
    day0 = day_reset_ms(now_ms)
    if s.get("daily_reset_ms") == day0 and s.get("balance_at_daily_reset") is not None:
        return s
    ledger = _ledger_balance_at(s, day0)
    mark = mark_equity(s, prices)
    snap = max(ledger, mark)
    s["daily_reset_ms"] = day0
    s["balance_at_daily_reset"] = snap
    if events is not None:
        events.append(f"DAILY RESET 00:30 UTC: balance_at_daily_reset ${snap:,.2f} (max ledger/mark)")
    return s


def _utc_midnights_in_open_interval(lo_ms, now_ms):
    """Return 00:00 UTC timestamps strictly in (lo_ms, now_ms]."""
    if now_ms is None or lo_ms is None or now_ms <= lo_ms:
        return []
    dt = datetime.fromtimestamp(lo_ms / 1000.0, tz=timezone.utc)
    mid = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if int(mid.timestamp() * 1000) <= lo_ms:
        mid = mid + timedelta(days=1)
    out = []
    while True:
        ms = int(mid.timestamp() * 1000)
        if ms > now_ms:
            break
        out.append(ms)
        mid = mid + timedelta(days=1)
    return out


def charge_daily_swap(s, now_ms=None, events=None):
    """Accrue 0.033% daily swap per open position for each 00:00 UTC midnight crossed.

    Counts midnights strictly in (max(opened_ms, last_swap_ms), now_ms] so a position
    opened after today's 00:00 is not charged until the next rollover, and multi-day
    gaps charge the exact number of nights missed.
    """
    now_ms = now_ms if now_ms is not None else _now_ms()
    charged = 0.0
    nights_total = 0
    for p in s["positions"]:
        opened = int(p.get("opened_ms") or 0)
        last = int(p.get("last_swap_ms") or 0)
        lo = max(opened, last)
        mids = _utc_midnights_in_open_interval(lo, now_ms)
        if not mids:
            continue
        notional = abs(p["entry"] * p["qty"])
        night_fee = notional * DAILY_SWAP_PCT
        fee = night_fee * len(mids)
        charged += fee
        nights_total += len(mids)
        swaps = p.setdefault("swaps", [])
        for mid in mids:
            swaps.append({"at_ms": mid, "usd": night_fee})
        p["last_swap_ms"] = mids[-1]
    if charged:
        s["equity"] -= charged
        if events is not None:
            events.append(
                f"SWAP 00:00 UTC: −${charged:,.2f} ({nights_total} night(s) on "
                f"{sum(1 for p in s['positions'] if p.get('swaps'))} pos, 0.033%/day)"
            )
    from breakout.risk import midnight_utc_ms

    s["last_swap_ms"] = midnight_utc_ms(now_ms)
    return s


STATE = Path(os.environ.get("PAPER_STATE", Path(__file__).parent / "paper" / "state.json"))
JOURNAL = STATE.parent / "journal.md"
META_MODEL_PATH = Path(
    os.environ.get(
        "BREAKOUT_META_MODEL",
        str(Path(__file__).resolve().parent / "breakout" / "models" / "meta_logistic.json"),
    )
)
# Back-compat aliases used by older tests / report helpers
BREAKOUT_CFG = _DEFAULT_CFG
COSTS = CostModel.from_config(_DEFAULT_CFG)
RISK_ENGINE = PropRiskEngine(_DEFAULT_CFG, COSTS)


def get(url, tries=3):
    # retry transient resets/timeouts so a flaky connection doesn't kill the run
    for i in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return json.load(r)
        except (OSError, ValueError):
            if i == tries - 1:
                raise
            time.sleep(2 * (i + 1))


def px(x):  # BTC 80,000.0 ... HYPE 86.123
    return f"{x:,.1f}" if abs(x) >= 1000 else f"{x:,.3f}" if abs(x) >= 10 else f"{x:,.4f}"


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def parse_time(s):
    return int(datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp() * 1000)


def klines(interval, start_ms, symbol="BTCUSDT"):
    out, now = [], time.time() * 1000
    while True:
        k = get(f"{REST}/fapi/v1/klines?symbol={symbol}&interval={interval}&limit=1500&startTime={int(start_ms)}")
        # Binance kline: [open_time, o, h, l, c, volume, close_time, ..., taker_buy_base (idx 9)]
        out += [
            {
                "t": x[0],
                "T": x[6],
                "o": float(x[1]),
                "h": float(x[2]),
                "l": float(x[3]),
                "c": float(x[4]),
                "v": float(x[5]),
                "tbv": float(x[9]) if len(x) > 9 else float(x[5]) * 0.5,
            }
            for x in k
        ]
        if len(k) < 1500:
            break
        start_ms = k[-1][0] + 1
    return [b for b in out if b["T"] < now]  # closed candles only


def load():
    if STATE.exists():
        return json.loads(STATE.read_text())
    return {
        "start_equity": 10000.0,
        "equity": 10000.0,
        "risk_pct": DEFAULT_RISK_PCT,
        "firm": "breakout_turbo",
        "orders": [],
        "positions": [],
        "closed": [],
        "shadow": [],
    }


def save(s):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(s, indent=2))


def price_now(symbol="BTCUSDT"):
    return float(get(f"{REST}/fapi/v1/ticker/price?symbol={symbol}")["price"])


def fetch_recent_funding(symbol: str, *, timeout: float = 8.0):
    """Recent funding prints for ``symbol``.

    Returns ``(funding_t, funding_rate)`` arrays, or ``(None, None)`` when the
    endpoint is unreachable or the payload is empty. Callers then fill funding
    features with 0.0 so a dead endpoint cannot block a score.
    """
    url = f"{REST}/fapi/v1/fundingRate?symbol={symbol.upper()}&limit=1000"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.load(r)
    except Exception as exc:
        print(
            f"WARNING: funding endpoint unreachable for {symbol} ({exc.__class__.__name__}); using funding 0.0",
            file=sys.stderr,
        )
        return None, None
    if not isinstance(data, list) or not data:
        print(
            f"WARNING: funding endpoint returned no rates for {symbol}; using funding 0.0",
            file=sys.stderr,
        )
        return None, None
    try:
        ft = np.array([int(x["fundingTime"]) for x in data], dtype=np.int64)
        fr = np.array([float(x["fundingRate"]) for x in data], dtype=float)
    except (KeyError, TypeError, ValueError) as exc:
        print(
            f"WARNING: funding payload unusable for {symbol} ({exc.__class__.__name__}); using funding 0.0",
            file=sys.stderr,
        )
        return None, None
    return ft, fr


def model_entry_blocked(scored, *, manual: bool = False, allow_off_setup: bool = False) -> bool:
    """True when an automated model entry is off the setup the model was trained on.

    An explicit manual ``--p-win`` and ``--allow-off-setup`` are the discretionary
    overrides. Models that were not setup-conditioned are never blocked here.
    """
    if manual or allow_off_setup or not scored:
        return False
    if "entry_allowed" in scored:
        return not bool(scored["entry_allowed"])
    return bool(scored.get("setup_required")) and not bool(scored.get("setup_active"))


def log_off_setup_shadow(s, *, order_id, symbol, side, entry, stop, target, p_win, features, at_ms=None):
    """Record a model-driven entry refused because the live bar is off-setup."""
    rec = {
        "id": f"SH_{order_id}_{int(at_ms if at_ms is not None else time.time() * 1000)}",
        "symbol": symbol,
        "side": side,
        "entry": float(entry),
        "at_ms": int(at_ms if at_ms is not None else time.time() * 1000),
        "stop": float(stop),
        "target": float(target),
        "why": "setup_active is false (confluence_trend model); discretionary override is --allow-off-setup",
        "result": None,
        "R": None,
        "max_hold_h": SWING_HOLD_H,
        "p_win": p_win,
        "setup_active": False,
        "features": features,
    }
    s.setdefault("shadow", []).append(rec)
    return rec


def try_score_live(symbol: str, side: str, entry: float = None):
    """Score calibrated p_win from BREAKOUT_META_MODEL artifact + recent 1h features.

    Returns dict with p_win, features, and ``setup_active`` (the shared
    confluence_trend predicate on the latest closed bar), or None if the
    artifact or non-funding features are unavailable.

    Does NOT invent a fake expectancy_r (PropRiskEngine recomputes EV from the real
    stop/target; a hardcoded 1.5%/2R EV would incorrectly min()-cap wider stops).

    Funding is fetched from the recent funding endpoint so ``s_funding_z`` matches
    training. If that endpoint is unreachable, rates fall back to 0.0 with a warning.
    Any other NaN → None.

    ``entry_allowed`` is false when the artifact is setup-conditioned and this bar
    is not a confluence_trend setup. Callers gate automated entries on that flag
    and may override it for a discretionary check.
    """
    if not META_MODEL_PATH.exists():
        return None
    try:
        from breakout.features import build_features_from_ohlcv, side_align
        from breakout.model import CalibratedMetaModel, MetaModelArtifact
        from breakout.setups import is_confluence_trend_setup, model_requires_setup

        art = MetaModelArtifact.load(META_MODEL_PATH)
        model = CalibratedMetaModel.from_artifact(art)
        start_ms = int(time.time() * 1000) - 800 * 3600_000
        bars = klines("1h", start_ms, symbol)
        if len(bars) < 60:
            return None
        t = np.array([b["t"] for b in bars], dtype=np.int64)
        o = np.array([b["o"] for b in bars], dtype=float)
        h = np.array([b["h"] for b in bars], dtype=float)
        l = np.array([b["l"] for b in bars], dtype=float)
        c = np.array([b["c"] for b in bars], dtype=float)
        v = np.array([b.get("v", 1.0) for b in bars], dtype=float)
        tbv = np.array([b.get("tbv", b.get("v", 1.0) * 0.5) for b in bars], dtype=float)
        ft, fr = fetch_recent_funding(symbol)
        X = build_features_from_ohlcv(t, o, h, l, c, v, tbv, funding_t=ft, funding_rate=fr)
        side_i = 1 if side == "long" else -1
        Xs = side_align(X, np.full(len(X), side_i))
        cols = list(art.feature_names)
        missing = [f for f in cols if f not in Xs.columns]
        if missing:
            raise ValueError(f"score missing feature columns: {sorted(missing)}")
        row = Xs.iloc[[-1]][cols].replace([np.inf, -np.inf], np.nan).copy()
        for col in cols:
            if "funding" in col:
                row[col] = row[col].fillna(0.0)
        if row.isna().any().any():
            return None  # non-funding NaN (warmup / gap)
        p = float(model.predict_proba(row.values)[0])
        setup_active = bool(is_confluence_trend_setup(X.iloc[-1], side))
        setup_required = bool(model_requires_setup(art))
        return {
            "p_win": p,
            "features": {k: float(row.iloc[0][k]) for k in cols},
            "model_path": str(META_MODEL_PATH),
            "setup_active": setup_active,
            "setup_required": setup_required,
            "entry_allowed": (not setup_required) or setup_active,
        }
    except Exception:
        return None


def sym(x):
    return x.get("symbol", "BTCUSDT")


def resolve_stop(spec, side, upto_ms, symbol="BTCUSDT"):
    if isinstance(spec, (int, float)):
        return float(spec)
    kind, since = spec.split(":", 1)
    bars = [b for b in klines("1h", parse_time(since), symbol) if b["T"] <= upto_ms]
    if kind == "low_since":
        return min(b["l"] for b in bars) * 0.999
    if kind == "high_since":
        return max(b["h"] for b in bars) * 1.001
    raise ValueError(spec)


def open_position(s, o, entry, at_ms, events, prices=None):
    side = 1 if o["side"] == "long" else -1
    stop = resolve_stop(o["stop"], side, at_ms, sym(o))
    risk_px = (entry - stop) * side
    if risk_px <= entry * 0.0005:
        events.append(f"SKIPPED {o['id']}: stop {px(stop)} is on the wrong side of (or too close to) entry {px(entry)}")
        return
    target = o.get("target") or entry + side * o["target_r"] * risk_px
    allow_scalp = bool(o.get("allow_scalp") or s.get("scalp_book_enabled") or SCALP_BOOK_ENABLED)
    if o.get("book") == "scalp" and not allow_scalp:
        events.append(f"SKIPPED {o['id']}: scalp book quarantined (Breakout Turbo — negative expectancy path)")
        return
    # Mark ALL open symbols to market before risk eval (never prices=None)
    if prices is None:
        prices = fetch_mark_prices(s, extra_symbols=[sym(o)])
    persist_daily_reset(s, prices, now_ms=at_ms, events=events)
    charge_daily_swap(s, now_ms=at_ms, events=events)
    eng = risk_engine_for_account(s, allow_scalp=allow_scalp)
    st = account_state_from_desk(
        s, prices=prices, now_ms=at_ms, allow_scalp=allow_scalp, exclude_pending_id=o.get("id")
    )
    risk_pct = o.get("risk_pct") or s.get("risk_pct") or DEFAULT_RISK_PCT
    # Meta-gated trades default to fixed SL/TP so payoffs match triple-barrier labels
    is_meta = o.get("p_win") is not None
    manage = o.get("manage")
    if manage is None:
        manage = "fixed" if is_meta else "tp1_trail"
    prop = TradeProposal(
        symbol=sym(o),
        side=o["side"],
        entry=entry,
        stop=stop,
        target=target,
        target_r=o.get("target_r") or (abs(target - entry) / risk_px if risk_px else 2.0),
        book=o.get("book", "swing"),
        risk_pct=risk_pct,
        p_win=o.get("p_win"),
        expectancy_r=o.get("expectancy_r"),
        is_external_signal=bool(o.get("external_signal")),
        is_crypto=sym(o) != "XAUUSDT",
        note=o.get("note", ""),
        max_hold_h=float(o.get("max_hold_h", SWING_HOLD_H)),
        require_p_win=False if o.get("research") else None,
    )
    decision = eng.evaluate(st, prop)
    if not decision.allowed:
        events.append(f"SKIPPED {o['id']}: risk engine — {decision.message}")
        s.setdefault("shadow", []).append({
            "id": f"SH_{o['id']}_{int(at_ms)}",
            "symbol": sym(o),
            "side": o["side"],
            "entry": entry,
            "at_ms": at_ms,
            "stop": stop,
            "target": target,
            "why": f"risk refused: {decision.message}",
            "result": None,
            "R": None,
            "p_win": o.get("p_win"),
            "expectancy_r": o.get("expectancy_r"),
            "features": o.get("features"),
            "setup_active": o.get("setup_active"),
            "max_hold_h": o.get("max_hold_h", SWING_HOLD_H),
        })
        return
    if st.account_failed:
        s["account_failed"] = True
    if st.challenge_passed:
        s["challenge_passed"] = True
    qty = decision.qty
    risk_pct = decision.risk_pct_used
    p = {"id": o["id"], "symbol": sym(o), "book": o.get("book", "swing"), "side": o["side"], "entry": entry, "stop": stop,
         "target": target, "qty": qty, "risk_pct": risk_pct, "opened_ms": at_ms, "note": o.get("note", ""),
         "max_hold_h": o.get("max_hold_h", SWING_HOLD_H), "conf": o.get("conf"), "p_win": o.get("p_win"),
         "setup_active": o.get("setup_active"),
         "expectancy_r": decision.expectancy_r if decision.expectancy_r else o.get("expectancy_r"),
         "features": o.get("features"),
         "manage": manage, "orig_qty": qty, "orig_stop": stop, "partials": [], "checked_ms": at_ms,
         "leverage_cap": decision.leverage_cap, "stop_loss_total": decision.stop_loss_total}
    s["positions"].append(p)
    events.append(
        f"ENTERED {p['book']} {p['side'].upper()} {p['id']} {p['symbol']} @ {px(entry)} | stop {px(stop)} | target {px(target)} | "
        f"size {qty:.4f} {p['symbol'][:-4]} (${qty * entry:,.0f} notional, risk ${decision.dollar_risk:,.0f}, {risk_pct:.2f}% of start) | "
        f"lev {decision.leverage_used:.2f}x/{decision.leverage_cap:.0f}x | manage={manage}"
        + (f" | p_win {o['p_win']:.3f}" if o.get("p_win") is not None else "")
        + f" | {iso(at_ms)}"
    )
    if o.get("oco"):
        for other in [x for x in s["orders"] if x.get("oco") == o["oco"] and x["id"] != o["id"]]:
            s["orders"].remove(other)
            events.append(f"CANCELLED {other['id']} (OCO with {o['id']})")


def close_position(s, p, exit_px, at_ms, reason, events):
    side = 1 if p["side"] == "long" else -1
    pnl = (exit_px - p["entry"]) * side * p["qty"] - FEE * (p["entry"] + exit_px) * p["qty"]
    s["equity"] += pnl  # price+fee only; swaps already deducted by charge_daily_swap
    swap_paid = sum(x["usd"] for x in p.get("swaps", []))
    # closed pnl must match equity delta (partials already in equity; swaps already deducted)
    total = pnl + sum(x["pnl"] for x in p.get("partials", [])) - swap_paid
    risk_usd = abs(p["entry"] - p.get("orig_stop", p["stop"])) * p.get("orig_qty", p["qty"])
    s["positions"].remove(p)
    s["closed"].append({**p, "exit": exit_px, "closed_ms": at_ms, "reason": reason, "pnl": total,
                        "swap_usd": swap_paid, "R": total / risk_usd if risk_usd else 0.0})
    part = f" (runner ${pnl:+,.2f} + partials ${total + swap_paid - pnl:+,.2f})" if p.get("partials") else ""
    swap_note = f" −swap ${swap_paid:,.2f}" if swap_paid else ""
    events.append(f"CLOSED {p.get('book', 'swing')} {p['side'].upper()} {p['id']} {sym(p)} @ {px(exit_px)} ({reason}) | PnL ${total:+,.2f}{part}{swap_note} = "
                  f"{total / risk_usd:+.2f}R | equity ${s['equity']:,.2f} | {iso(at_ms)}")


def take_tp1(s, p, b, events):
    """TP1 hit: close TP1_FRAC at the target, stop to breakeven, the runner trails from here on."""
    side = 1 if p["side"] == "long" else -1
    q = p["qty"] * TP1_FRAC
    pnl = (p["target"] - p["entry"]) * side * q - FEE * (p["entry"] + p["target"]) * q
    s["equity"] += pnl
    p["partials"].append({"px": p["target"], "qty": q, "pnl": pnl, "at_ms": b["T"] + 1})
    p["qty"] -= q
    p["tp1_done"], p["best"], p["stop"] = True, p["target"], p["entry"]
    events.append(f"TP1 {p['id']} {sym(p)}: closed {TP1_FRAC:.0%} @ {px(p['target'])} (${pnl:+,.2f}); stop -> breakeven {px(p['entry'])}, "
                  f"runner {p['qty']:.4f} trails {TRAIL_R:g}R | equity ${s['equity']:,.2f} | {iso(b['T'] + 1)}")


def process(s):
    events = []
    now = time.time() * 1000
    # Accrue swap (00:00 UTC) and persist 00:30 UTC daily reset before fills
    try:
        prices0 = fetch_mark_prices(s)
    except Exception:
        prices0 = {}
    if prices0:
        persist_daily_reset(s, prices0, now_ms=now, events=events)
    charge_daily_swap(s, now_ms=now, events=events)
    # 1) pending orders vs closed 4h candles
    for o in list(s["orders"]):
        if o not in s["orders"]:
            continue  # removed by OCO
        end = o.get("expires_ms") or float("inf")  # candles that closed before expiry still count, even if this run is late
        if o.get("arm") and not o.get("armed_ms"):
            for b in klines("4h", o["created_ms"] - 4 * 3600e3, sym(o)):
                if b["T"] <= o["created_ms"]:
                    continue
                if b["T"] > end:
                    break
                a = o["arm"]
                if (a["trigger"] == "close_below" and b["c"] < a["level"]) or (a["trigger"] == "close_above" and b["c"] > a["level"]):
                    o["armed_ms"] = b["T"]
                    events.append(f"ARMED {o['id']}: 4h close {b['c']:,.1f} {a['trigger'].replace('_', ' ')} {a['level']:,.1f} at {iso(b['T'] + 1)}")
                    break
            if not o.get("armed_ms"):
                continue
        if o.get("tag") and not o.get("tagged_ms"):  # lessons rule 27: the level must be TAGGED before the close trigger counts
            for b in klines("5m", max(o["created_ms"], o.get("armed_ms") or 0) - 300e3, sym(o)):
                if b["t"] < max(o["created_ms"], o.get("armed_ms") or 0):
                    continue
                if b["t"] >= end:
                    break
                if (o["side"] == "long" and b["l"] <= o["tag"]) or (o["side"] == "short" and b["h"] >= o["tag"]):
                    o["tagged_ms"] = b["T"] + 1
                    o["tag_extreme"] = b["l"] if o["side"] == "long" else b["h"]
                    events.append(f"TAGGED {o['id']}: {sym(o)} traded {px(o['tag'])} at {iso(b['T'] + 1)}; now waiting for a {o.get('tf', '4h')} "
                                  f"{o['trigger'].replace('_', ' ')} {px(o['level'])}")
                    break
            if not o.get("tagged_ms"):
                continue
        start = max(o.get("armed_ms") or 0, o.get("tagged_ms") or 0) or o["created_ms"]
        if o["trigger"] == "limit":  # fills at the level when a 5m candle (opened after placement) trades through it
            for b in klines("5m", start - 300e3, sym(o)):
                if b["t"] < start:
                    continue
                if b["t"] >= end:
                    break
                # trade THROUGH the level (a bare touch may not fill a real resting order at the back of the queue)
                if (o["side"] == "long" and b["l"] < o["level"]) or (o["side"] == "short" and b["h"] > o["level"]):
                    s["orders"].remove(o)
                    prices = fetch_mark_prices(s, extra_symbols=[sym(o)])
                    open_position(s, o, o["level"], b["t"], events, prices=prices)
                    break
            continue
        tf = o.get("tf", "4h")
        for b in klines(tf, start - 4 * 3600e3, sym(o)):
            if b["T"] <= start:
                continue
            if b["T"] > end:
                break
            if isinstance(o["stop"], (int, float)) and (
                    (o["side"] == "short" and b["h"] >= o["stop"]) or (o["side"] == "long" and b["l"] <= o["stop"])):
                # rule 36: a retest order whose stop trades BEFORE it fills is void - a later fill would sit with its
                # stop inside the squeeze/flush extreme (SW53 HYPE 2026-11-29: stop 62.6, squeezed to 62.9; SW54 BTC: stop 59,740, squeezed to 60,086).
                # Applies to every close-trigger order, tagged or not (SW64 gold 2026-12-02: stop 3,656, spiked to 3,687.5 untagged)
                s["orders"].remove(o)
                events.append(f"VOID {o['id']}: {tf} candle traded {px(b['h'] if o['side'] == 'short' else b['l'])} through the stop "
                              f"{px(o['stop'])} before any fill at {iso(b['T'] + 1)} - setup invalidated, order cancelled (log a shadow)")
                break
            hit = (o["trigger"] == "close_above" and b["c"] > o["level"]) or (o["trigger"] == "close_below" and b["c"] < o["level"])
            if hit and o.get("tag") and isinstance(o["stop"], (int, float)):
                # rule 27 retest orders: no chase. A close far past the level stretches the stop (SW48 filled 250 and
                # SW49 523 below the level -> 2.0% / 2.5% risk). Only fill while the close is within MAX_SLIP_R of the
                # planned risk (level -> stop); otherwise keep waiting for a close nearer the level (or expiry).
                planned = abs(o["stop"] - o["level"])
                slip = abs(b["c"] - o["level"])
                if planned > 0 and slip > MAX_SLIP_R * planned:
                    if not o.get("slip_noted"):
                        o["slip_noted"] = True
                        events.append(f"NO FILL {o['id']}: {tf} close {px(b['c'])} is {slip / planned:.2f}R past the level "
                                      f"{px(o['level'])} (max {MAX_SLIP_R}R) - waiting for a close nearer the level")
                    continue
            if hit:
                s["orders"].remove(o)
                prices = fetch_mark_prices(s, extra_symbols=[sym(o)])
                open_position(s, o, b["c"], b["T"] + 1, events, prices=prices)
                break
    for o in [o for o in s["orders"] if o.get("expires_ms") and now > o["expires_ms"]]:
        s["orders"].remove(o)
        events.append(f"EXPIRED {o['id']} (no trigger by {iso(o['expires_ms'])})")
    # 2) open positions vs closed 5m candles (swings too, since 2026-11-20: on 1h candles a stop or target
    #    that traded early in the hour was only booked at the hour's close - SW42, SW43)
    for p in list(s["positions"]):
        side = 1 if p["side"] == "long" else -1
        tf, ms = "5m", 300e3
        risk_px = abs(p["entry"] - p.get("orig_stop", p["stop"]))
        for b in klines(tf, p["opened_ms"] - ms, sym(p)):
            if b["t"] < max(p["opened_ms"], p.get("checked_ms", 0)):
                continue  # candles from the one opening at/after the fill (a limit's fill candle counts: stop first); each candle once
            p["checked_ms"] = b["T"] + 1
            stop_hit = b["l"] <= p["stop"] if side == 1 else b["h"] >= p["stop"]
            if stop_hit:
                why = "stop" if not p.get("tp1_done") else ("breakeven stop" if p["stop"] == p["entry"] else "trailing stop")
                close_position(s, p, p["stop"], b["T"] + 1, why, events)
                break
            fav = b["h"] if side == 1 else b["l"]
            if p.get("tp1_done"):  # runner: trail TRAIL_R x the original risk behind the best price (from the next candle)
                p["best"] = max(p["best"], fav) if side == 1 else min(p["best"], fav)
                trail = p["best"] - side * TRAIL_R * risk_px
                if (trail - p["stop"]) * side > 0:
                    p["stop"] = trail
            elif (fav - p["target"]) * side >= 0:
                if p.get("manage", "fixed") == "tp1_trail":
                    take_tp1(s, p, b, events)
                else:
                    close_position(s, p, p["target"], b["T"] + 1, "target", events)
                    break
            if b["T"] - p["opened_ms"] >= p["max_hold_h"] * 3600e3:
                close_position(s, p, b["c"], b["T"] + 1, "time limit", events)
                break
    # 3) shadow trades (skipped or cancelled plan trades): resolve on 5m candles, R only
    for x in [x for x in s.get("shadow", []) if x.get("result") is None]:
        side = 1 if x["side"] == "long" else -1
        for b in klines("5m", x["at_ms"], sym(x)):
            if b["t"] < x["at_ms"]:
                continue
            if x.get("limit") and not x.get("filled"):  # a resting limit only counts once price trades at its entry
                if b["l"] <= x["entry"] <= b["h"]:
                    x["filled"] = b["T"] + 1
                elif b["T"] - x["at_ms"] >= x.get("max_hold_h", 24) * 3600e3:
                    x["result"], x["R"] = "no fill", 0.0
                    events.append(f"SHADOW {x['id']} {sym(x)} {x['side']} resolved: limit {px(x['entry'])} never filled (0R)")
                    break
                continue
            if (b["l"] <= x["stop"]) if side == 1 else (b["h"] >= x["stop"]):
                x["result"], x["R"] = "stop", -1.0
            elif (b["h"] >= x["target"]) if side == 1 else (b["l"] <= x["target"]):
                x["result"], x["R"] = "target", abs(x["target"] - x["entry"]) / abs(x["entry"] - x["stop"])
            elif b["T"] - x["at_ms"] >= x.get("max_hold_h", 24) * 3600e3:
                x["result"], x["R"] = "time", (b["c"] - x["entry"]) * side / abs(x["entry"] - x["stop"])
            if x.get("result"):
                events.append(f"SHADOW {x['id']} {sym(x)} {x['side']} resolved: {x['result']} {x['R']:+.2f}R ({x['why']})")
                break
    return events


def report(s, events):
    prices = fetch_mark_prices(s)
    persist_daily_reset(s, prices, events=events)
    cfg = config_for_account(s)
    print("   ".join(f"{k[:-4]} {px(v)}" for k, v in prices.items()) + f"   |   {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    for e in events:
        print(f"EVENT: {e}")
    mark = mark_equity(s, prices)
    risk_pct = s.get("risk_pct") or DEFAULT_RISK_PCT
    scalp_on = bool(s.get("scalp_book_enabled", SCALP_BOOK_ENABLED))
    print(f"\nBreakout Turbo | start ${cfg.start_balance:,.0f} | mark equity ${mark:,.2f} (ledger ${s['equity']:,.2f}, "
          f"{(s['equity'] / s['start_equity'] - 1) * 100:+.2f}%, "
          f"target +{cfg.profit_target_pct:.0f}% = ${cfg.profit_target_equity:,.0f}; "
          f"fractional risk {risk_pct}% of start; scalps {'ON' if scalp_on else 'QUARANTINED'})")
    static = cfg.static_floor
    daily_ref = day_start_balance(s)
    daily = daily_ref * (1 - cfg.daily_loss_pct / 100)
    fl = floor(s, prices=prices)
    room = mark - fl
    print(f"floor ${fl:,.2f} ({'daily: 97% of 00:30 UTC equity' if daily >= static else 'static: start - 3% (never trails)'}; "
          f"static ${static:,.0f}, daily ${daily:,.2f} from reset bal ${daily_ref:,.2f}): "
          f"room ${room:,.2f} | open+pending risk ${open_risk(s):,.2f} "
          f"(max {cfg.max_room_fraction_per_trade:.0%} of room/trade; aggregate ≤{cfg.max_aggregate_room_fraction:.0%}; "
          f"circuit @ -{cfg.daily_circuit_breaker_pct}% daily)"
          + ("   *** ACCOUNT FAILED ***" if mark <= fl or s.get("account_failed") else "")
          + ("   *** CHALLENGE PASSED — halt new risk ***" if mark >= cfg.profit_target_equity or s.get("challenge_passed") else ""))
    print("open positions:" if s["positions"] else "open positions: none")
    for p in s["positions"]:
        side = 1 if p["side"] == "long" else -1
        u = (prices[sym(p)] - p["entry"]) * side * p["qty"] + sum(x["pnl"] for x in p.get("partials", []))
        r = u / (abs(p["entry"] - p.get("orig_stop", p["stop"])) * p.get("orig_qty", p["qty"]))
        tgt = (f"TP1 {px(p['target'])} TAKEN, runner {p['qty']:.4f} trailing {TRAIL_R:g}R (best {px(p['best'])})" if p.get("tp1_done")
               else f"{'TP1' if p.get('manage') == 'tp1_trail' else 'target'} {px(p['target'])}")
        print(f"  {p['id']} [{p.get('book', 'swing')}] {sym(p)} {p['side'].upper()} entry {px(p['entry'])} stop {px(p['stop'])} {tgt} "
              f"| unrealised ${u:+,.2f} ({r:+.2f}R) | since {iso(p['opened_ms'])} | {p['note']}")
    print("pending orders:" if s["orders"] else "pending orders: none")
    for o in s["orders"]:
        tgt = f"target {px(o['target'])}" if o.get("target") else f"target {o['target_r']}R"
        arm = f"[{'armed' if o.get('armed_ms') else 'arms on 4h ' + o['arm']['trigger'].replace('_', ' ') + ' ' + format(o['arm']['level'], ',.0f')}] " if o.get("arm") else ""
        trig = f"limit {px(o['level'])}" if o["trigger"] == "limit" else f"{o.get('tf', '4h')} {o['trigger'].replace('_', ' ')} {px(o['level'])}"
        print(f"  {o['id']} [{o.get('book', 'swing')}] {sym(o)} {arm}{o['side'].upper()} on {trig} | stop {o['stop']} | {tgt}"
              f" | expires {iso(o['expires_ms']) if o.get('expires_ms') else 'never'}{' | OCO ' + o['oco'] if o.get('oco') else ''} | {o.get('note', '')}")
    c = s["closed"]
    if c:
        for book in ("swing", "scalp"):
            cb = [x for x in c if x.get("book", "swing") == book]
            if cb:
                rs = [x["R"] for x in cb]
                print(f"track record {book}: {len(cb)} closed | win {sum(r > 0 for r in rs) / len(rs):.0%} | total {sum(rs):+.2f}R | "
                      f"avg {sum(rs) / len(rs):+.2f}R | PnL ${sum(x['pnl'] for x in cb):+,.2f}")
        for x in c[-6:]:
            print(f"  {x['id']} [{x.get('book', 'swing')}] {sym(x)} {x['side']} {px(x['entry'])}->{px(x['exit'])} {x['reason']} {x['R']:+.2f}R  ({iso(x['closed_ms'])})")
    else:
        print("track record: no closed trades yet")
    sh = s.get("shadow", [])
    if sh:
        done = [x for x in sh if x.get("result")]
        print(f"shadow (skipped/cancelled plan trades): {len(sh)} logged, {len(done)} resolved, total {sum(x['R'] for x in done):+.2f}R "
              f"= what my overrides cost (+) or saved (-)")
        for x in sh[-4:]:
            print(f"  {x['id']} {sym(x)} {x['side']} {px(x['entry'])} stop {px(x['stop'])} target {px(x['target'])}: "
                  f"{x.get('result') or 'open'}{'' if x.get('R') is None else f' {x[chr(82)]:+.2f}R'} | {x['why']}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("add")
    a.add_argument("--id", required=True)
    a.add_argument("--side", choices=["long", "short"], required=True)
    a.add_argument("--trigger", choices=["close_above", "close_below", "limit", "market"], required=True)
    a.add_argument("--tf", choices=["5m", "15m", "1h", "4h"], default="4h", help="candle for close_above/close_below")
    a.add_argument("--symbol", default="BTCUSDT", type=str.upper, choices=SYMBOLS)
    a.add_argument("--book", choices=["swing", "scalp"], default="swing")
    a.add_argument("--risk-pct", type=float, help="%% of starting balance risked (default 1.0; band 0.75–1.0)")
    a.add_argument("--notional", type=float, help="DEPRECATED — ignored; size is stop-based fractional risk")
    a.add_argument("--level", type=float)
    a.add_argument("--stop", required=True, help="price, or low_since:ISO / high_since:ISO")
    a.add_argument("--target", type=float)
    a.add_argument("--target-r", type=float, help="TP1 in R: 50%% closes there, stop to breakeven, the rest trails 1R")
    a.add_argument("--fixed-target", action="store_true",
                   help="fixed SL/TP (default for meta-gated trades so payoffs match triple-barrier labels)")
    a.add_argument("--tp1-trail", action="store_true",
                   help="opt-in TP1+trail (WARNING: p_win was trained on fixed barriers)")
    a.add_argument("--expires")
    a.add_argument("--p-win", type=float,
                   help="calibrated win probability; if omitted, score from BREAKOUT_META_MODEL artifact")
    a.add_argument("--expectancy-r", type=float, help="advisory only; never raises computed E[R_net]")
    a.add_argument("--conf", type=float, help="DEPRECATED Rule-23 vote%% — ignored for gating")
    a.add_argument("--external-signal", action="store_true", help="mark as third-party/social idea (always refused)")
    a.add_argument("--allow-scalp", action="store_true", help="override scalp quarantine (research only)")
    a.add_argument("--research", action="store_true", help="relax require_p_win for offline research")
    a.add_argument("--allow-off-setup", action="store_true",
                   help="discretionary override: allow a setup-conditioned model entry when setup_active is false")
    a.add_argument("--oco")
    a.add_argument("--max-hold-h", type=int, help="default 120 swing (72–120h horizon), 24 scalp")
    a.add_argument("--note", default="")
    a.add_argument("--arm-trigger", choices=["close_above", "close_below"], help="order only arms after this 4h close")
    a.add_argument("--arm-level", type=float)
    a.add_argument("--tag", type=float, help="rule 27: the close trigger only counts after price first trades this level")
    a.add_argument("--created", help="ISO time the order counts from (default now)")
    c = sub.add_parser("cancel")
    c.add_argument("id")
    cl = sub.add_parser("close")
    cl.add_argument("id")
    m = sub.add_parser("modify", help="tighten a position's stop (never widen) and/or change its target")
    m.add_argument("id")
    m.add_argument("--stop", type=float)
    m.add_argument("--target", type=float)
    sh = sub.add_parser("shadow", help="log a plan trade that was skipped or cancelled, to score the override")
    sh.add_argument("--id", required=True)
    sh.add_argument("--symbol", default="BTCUSDT", type=str.upper, choices=SYMBOLS)
    sh.add_argument("--side", choices=["long", "short"], required=True)
    sh.add_argument("--entry", type=float, required=True)
    sh.add_argument("--at", required=True, help="ISO time the plan would have entered")
    sh.add_argument("--stop", type=float, required=True)
    sh.add_argument("--target", type=float, required=True)
    sh.add_argument("--why", required=True, help="why it was skipped")
    sh.add_argument("--p-win", type=float, help="calibrated p_win at skip time (shadow audit)")
    sh.add_argument("--expectancy-r", type=float, help="counterfactual E[R_net] at skip time")
    sh.add_argument("--max-hold-h", type=float, default=24, help="time exit, hours: 24 for scalps, 120 for swings (72–120h horizon)")
    sh.add_argument("--limit", action="store_true", help="the plan was a resting limit: it only counts once price trades at --entry")
    na = sub.add_parser("new-account", help="archive a failed (or finished) account and start a fresh Breakout Turbo account")
    na.add_argument("--why", required=True)
    na.add_argument("--start", type=float, default=10_000.0, help="starting balance for the new Turbo account")
    j = sub.add_parser("journal", help="append an entry (heading with UTC time + price is added)")
    j.add_argument("text", help="entry body; literal \\n becomes a newline")
    args = ap.parse_args()

    s = load()
    events = process(s)
    if args.cmd == "add":
        if any(x["id"] == args.id for x in s["orders"] + s["positions"] + s["closed"]):
            sys.exit(f"id {args.id} already used")
        if not (args.target or args.target_r):
            sys.exit("give --target or --target-r")
        if args.notional:
            print("WARNING: --notional is deprecated under Breakout Turbo fractional risk; ignored")
        if args.conf is not None and args.p_win is None:
            print("WARNING: --conf (Rule-23 vote%) is retired; use calibrated --p-win / meta-model score")
        # --allow-scalp is scoped to this command/order only — do NOT persist into state.json
        if args.book == "scalp" and not (args.allow_scalp or s.get("scalp_book_enabled") or SCALP_BOOK_ENABLED):
            sys.exit("refused: scalp book is quarantined on Breakout Turbo (audit: -0.42R avg). "
                     "Use swing + calibrated p_win, or pass --allow-scalp for research-only overrides")
        if args.external_signal:
            sys.exit("refused: Breakout prohibits copying third-party / social-media trade ideas")
        prices = fetch_mark_prices(s, extra_symbols=[args.symbol])
        persist_daily_reset(s, prices, events=events)
        charge_daily_swap(s, events=events)
        allow_scalp = bool(args.allow_scalp or s.get("scalp_book_enabled") or SCALP_BOOK_ENABLED)
        eng = risk_engine_for_account(s, allow_scalp=allow_scalp)
        st = account_state_from_desk(s, prices=prices, allow_scalp=allow_scalp)
        if st.account_failed:
            s["account_failed"] = True
            save(s)
            sys.exit("refused: equity is at or below the Breakout Turbo floor (account failed: run new-account)")
        if st.challenge_passed:
            s["challenge_passed"] = True
            save(s)
            sys.exit("refused: +9% profit target hit — halt new risk (challenge passed)")
        risk_pct = args.risk_pct or (SCALP_RISK if args.book == "scalp" else (s.get("risk_pct") or DEFAULT_RISK_PCT))
        p_win = args.p_win
        manual_p_win = args.p_win is not None
        # Caller --expectancy-r is advisory only; never pass a scorer-invented EV that min()-caps real stops
        expectancy_r = args.expectancy_r
        scored = None
        # Auto-score from trained artifact when --p-win omitted (live/paper default)
        if p_win is None and not args.research:
            scored = try_score_live(args.symbol, args.side, prices[args.symbol])
            if scored is not None:
                p_win = scored["p_win"]
                events.append(
                    f"SCORE {args.symbol}: p_win={p_win:.3f} setup_active={scored.get('setup_active')} "
                    f"from {META_MODEL_PATH.name}"
                )
            else:
                sys.exit("refused: calibrated p_win required — pass --p-win or train/score a meta-model "
                         f"at {META_MODEL_PATH} (or set BREAKOUT_META_MODEL). Use --research to bypass.")
        if model_entry_blocked(scored, manual=manual_p_win, allow_off_setup=bool(args.allow_off_setup)):
            stop_num = float(args.stop) if str(args.stop).replace(".", "", 1).isdigit() else None
            entry_px = args.level or prices.get(args.symbol)
            side_i = 1 if args.side == "long" else -1
            if stop_num is not None and entry_px is not None:
                risk_px = abs(float(entry_px) - stop_num)
                target_px = args.target
                if target_px is None and risk_px > 0:
                    target_px = float(entry_px) + side_i * float(args.target_r or 2.0) * risk_px
                if target_px is not None and risk_px > 0:
                    log_off_setup_shadow(
                        s,
                        order_id=args.id,
                        symbol=args.symbol,
                        side=args.side,
                        entry=float(entry_px),
                        stop=stop_num,
                        target=float(target_px),
                        p_win=p_win,
                        features=scored.get("features") if scored else None,
                    )
                    events.append(
                        f"SHADOW {args.id}: setup_active is false — model entry refused "
                        f"(pass --allow-off-setup for a discretionary override)"
                    )
            save(s)
            sys.exit(
                "refused: setup_active is false for this setup-conditioned model. "
                "Pass --p-win for a manual check or --allow-off-setup to override."
            )
        stop_num = float(args.stop) if args.stop.replace(".", "", 1).isdigit() else None
        ref = args.level or (prices[args.symbol] if args.trigger == "market" else None)
        if stop_num and ref:
            pre = eng.evaluate(
                st,
                TradeProposal(
                    symbol=args.symbol,
                    side=args.side,
                    entry=ref,
                    stop=stop_num,
                    target=args.target,
                    target_r=args.target_r or 2.0,
                    book=args.book,
                    risk_pct=risk_pct,
                    p_win=p_win,
                    expectancy_r=expectancy_r,  # explicit --expectancy-r only; never from try_score_live
                    is_external_signal=False,
                    is_crypto=args.symbol != "XAUUSDT",
                    max_hold_h=float(args.max_hold_h or (24 if args.book == "scalp" else SWING_HOLD_H)),
                    require_p_win=False if args.research else None,
                ),
            )
            if not pre.allowed:
                sys.exit(f"refused by PropRiskEngine: {pre.message}")
        if args.book == "scalp":
            if not args.note:
                sys.exit("a scalp needs --note: the thesis and what invalidates it")
            if sum(p.get("book") == "scalp" for p in s["positions"]) >= MAX_OPEN:
                sys.exit(f"refused: already {MAX_OPEN} open scalps")
        stop = float(args.stop) if args.stop.replace(".", "", 1).isdigit() else args.stop
        # Meta path → fixed barriers by default; --tp1-trail is explicit opt-in
        if args.tp1_trail and not args.fixed_target:
            print("WARNING: --tp1-trail opt-in — p_win was trained on fixed triple-barrier labels")
            manage = "tp1_trail"
        elif args.fixed_target or p_win is not None:
            manage = "fixed"
        else:
            manage = "tp1_trail"
        o = {"id": args.id, "symbol": args.symbol, "book": args.book, "side": args.side, "trigger": args.trigger,
             "tf": args.tf, "level": args.level, "stop": stop, "target": args.target, "target_r": args.target_r,
             "manage": manage,
             "oco": args.oco, "note": args.note, "conf": args.conf, "p_win": p_win,
             "expectancy_r": expectancy_r, "external_signal": False,
             "allow_scalp": allow_scalp, "research": bool(args.research),
             "risk_pct": risk_pct, "notional": None, "full_port": False,
             "setup_active": None if scored is None else scored.get("setup_active"),
             "features": None if scored is None else scored.get("features"),
             "max_hold_h": args.max_hold_h or (24 if args.book == "scalp" else SWING_HOLD_H),
             "created_ms": parse_time(args.created) if args.created else time.time() * 1000,
             "arm": {"trigger": args.arm_trigger, "level": args.arm_level} if args.arm_trigger else None,
             "tag": args.tag,
             "expires_ms": parse_time(args.expires) if args.expires else
                           (time.time() * 1000 + 2 * 3600e3 if args.book == "scalp" and args.trigger != "market" else None)}
        if args.trigger == "market":
            open_position(s, o, prices[args.symbol], time.time() * 1000, events, prices=prices)
        else:
            if args.level is None:
                sys.exit("--level required for close_above / close_below / limit")
            s["orders"].append(o)
            events.append(f"PLACED {o['id']} [{o['book']}] {o['symbol']} {o['side'].upper()} on "
                          f"{'limit' if o['trigger'] == 'limit' else o['tf'] + ' ' + o['trigger']} {px(o['level'])}"
                          + (f" | p_win {p_win:.3f}" if p_win is not None else "")
                          + f" | manage={manage}")
    elif args.cmd == "cancel":
        before = len(s["orders"])
        s["orders"] = [o for o in s["orders"] if o["id"] != args.id]
        events.append(f"CANCELLED {args.id}" if len(s["orders"]) < before else f"no pending order {args.id}")
    elif args.cmd == "close":
        p = next((x for x in s["positions"] if x["id"] == args.id), None)
        if p:
            close_position(s, p, price_now(sym(p)), time.time() * 1000, "manual", events)
        else:
            events.append(f"no open position {args.id}")
    elif args.cmd == "modify":
        p = next((x for x in s["positions"] if x["id"] == args.id), None)
        if not p:
            sys.exit(f"no open position {args.id}")
        side = 1 if p["side"] == "long" else -1
        now_px = price_now(sym(p))
        if args.stop is not None:
            if (args.stop - p["stop"]) * side < 0:
                sys.exit(f"refused: {px(args.stop)} would WIDEN the stop ({px(p['stop'])}); only tightening is allowed")
            if (now_px - args.stop) * side <= 0:
                sys.exit(f"refused: stop {px(args.stop)} is already through the current price {px(now_px)}; use close instead")
            p.setdefault("orig_stop", p["stop"])  # R stays measured against the original risk
            events.append(f"MODIFIED {p['id']}: stop {px(p['stop'])} -> {px(args.stop)}")
            p["stop"] = args.stop
        if args.target is not None:
            if (args.target - now_px) * side <= 0:
                sys.exit(f"refused: target {px(args.target)} is on the wrong side of the current price {px(now_px)}")
            events.append(f"MODIFIED {p['id']}: target {px(p['target'])} -> {px(args.target)}")
            p["target"] = args.target
    elif args.cmd == "shadow":
        s.setdefault("shadow", []).append({"id": args.id, "symbol": args.symbol, "side": args.side, "entry": args.entry,
                                           "at_ms": parse_time(args.at), "stop": args.stop, "target": args.target,
                                           "why": args.why, "result": None, "R": None, "max_hold_h": args.max_hold_h,
                                           "limit": args.limit, "p_win": args.p_win, "expectancy_r": args.expectancy_r})
        events.append(f"SHADOW logged {args.id}: {args.side} {args.symbol} @ {px(args.entry)} "
                      f"p_win={args.p_win} ({args.why})")
    elif args.cmd == "new-account":
        if s["positions"]:
            sys.exit("refused: close the open position first")
        arch = STATE.parent / "accounts"
        arch.mkdir(exist_ok=True)
        n = len(list(arch.glob("account_*.json"))) + 1
        s["ended_ms"], s["ended_why"] = time.time() * 1000, args.why
        (arch / f"account_{n}.json").write_text(json.dumps(s, indent=2))
        start = float(args.start)
        events.append(f"NEW ACCOUNT: account {n} archived at ${s['equity']:,.2f} ({args.why}); "
                      f"fresh Breakout Turbo ${start:,.0f} account started")
        s = {"start_equity": start, "equity": start, "risk_pct": DEFAULT_RISK_PCT, "firm": "breakout_turbo",
             "orders": [], "positions": [], "closed": [],
             "shadow": [], "account_no": n + 1, "started_ms": time.time() * 1000}
    elif args.cmd == "journal":
        body = args.text.replace("\\n", "\n").strip()
        head = f"## {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} — price {price_now():,.0f}"
        if not JOURNAL.exists():
            JOURNAL.write_text("# BTC paper desk journal\n")
        with JOURNAL.open("a") as f:
            f.write(f"\n{head}\n{body}\n")
        events.append(f"JOURNAL: appended {len(body.splitlines())} lines to {JOURNAL.name}")
    save(s)
    report(s, events)


if __name__ == "__main__":
    main()
