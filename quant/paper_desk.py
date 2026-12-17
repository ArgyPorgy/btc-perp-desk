"""Paper trading desk for Binance USDT perps — Breakout Prop Turbo 1-Step ONLY.

Breakout Turbo rules (breakoutprop.com; configurable for any start, e.g. $10k/$25k/$50k):
  pass at +9% of starting balance (e.g. $10,000 → $10,900).
  FAIL on either:
    static max drawdown 3%: equity below 97% of start (floor NEVER trails up with profits)
    daily loss 3%: equity (realized + unrealized) below 97% of the balance at **00:30 UTC**
      (Breakout's actual daily reset — not Propr's legacy 00:00 UTC).
The binding floor is the higher of the two. On pass, halt new risk.

Sizing (audit fix — full-port KILLED): fractional risk 0.75%–1.0% of STARTING balance,
stop-based qty, Breakout leverage caps enforced (BTC 10x, majors 5x, HYPE/mid 3x, small 2x).
Costs: 0.04% fee/side (0.08% RT) + configurable slippage buffer; 0.033% daily swap at 00:00 UTC.
Pre-trade: PropFirmRiskEngine asserts stop_loss+fees+slip fit remaining room; max 1 crypto
directional risk unit; circuit breaker ~-2.25% daily before the hard 3% breach.

Books:
  swing  tested primary setups + calibrated meta-label gate (p_win + net EV after fees).
  scalp  QUARANTINED by default (audit: 17% WR, -0.42R). Pass --allow-scalp to override.

Decision probabilities come from the calibrated meta-model (`breakout_turbo`), NEVER from
Rule-23 vote-as-% or VLM/LLM self-reported confidence. Third-party / social signal copy is
disabled (Breakout compliance).

  python3 paper_desk.py
  python3 paper_desk.py add --id A --side long --trigger close_above --level 79732 --stop 79000 \\
        --target-r 2 --p-win 0.44 --note "B20 + meta"
  python3 -m breakout_turbo dry-run --side short --entry 95000 --stop 96500 --p-win 0.44
See quant/breakout_turbo/ and paper/lessons.md.
"""
import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from fapi import base  # Binance futures REST, or the local fallback where it is geo-blocked

# Breakout Turbo risk / costs / gate
from breakout_turbo.costs import CostModel, FEE_PER_SIDE
from breakout_turbo.leverage import leverage_cap
from breakout_turbo.risk import PropFirmRiskEngine
from breakout_turbo.rules import AccountState, BreakoutTurboRules
from breakout_turbo.decide import TradeGate
from breakout_turbo.shadow import ShadowLog

REST = base()
COST = CostModel()
FEE = FEE_PER_SIDE  # Breakout: 0.04% per side (was 0.05% conservative Propr-era)
SLIP = COST.slippage_per_side
SYMBOLS = ("BTCUSDT", "ETHUSDT", "HYPEUSDT", "XAUUSDT", "SOLUSDT", "XRPUSDT")
SCALP_RISK, SCALP_DAY_STOP, MAX_OPEN = 0.2, 1.0, 3
# FULL PORT KILLED — audit: every finished account died on 1–2.8% stops against a 3% floor
FULL_PORT = False
LEVERAGE = 1.0  # informational only; size from stop distance, then enforce Breakout caps
NOTIONAL = None  # unused; fractional risk sizing is the default
TP1_FRAC = 0.5
TRAIL_R = 1.0
MAX_SLIP_R = 0.35
TARGET_PCT, MAX_DD_PCT, DAILY_PCT = 9.0, 3.0, 3.0  # Breakout Turbo 1-Step
DAILY_RESET_HOUR, DAILY_RESET_MINUTE = 0, 30  # Breakout: 00:30 UTC
BASE_RISK_PCT = 1.0  # % of starting balance
SCALPS_ENABLED = False  # quarantine negative-expectancy scalp path
ALLOW_EXTERNAL_SIGNALS = False

STATE = Path(os.environ.get("PAPER_STATE", Path(__file__).parent / "paper" / "state.json"))
JOURNAL = STATE.parent / "journal.md"
SHADOW_PATH = STATE.parent / "shadow.jsonl"


def _rules(s) -> BreakoutTurboRules:
    return BreakoutTurboRules(starting_balance=float(s.get("start_equity", 10000.0)))


def _engine(s) -> PropFirmRiskEngine:
    return PropFirmRiskEngine(_rules(s), COST)


def _account_state(s, marks=None) -> AccountState:
    st = AccountState(
        start_equity=float(s["start_equity"]),
        equity=float(s["equity"]),
        day_start_equity=float(s.get("day_start_equity") or day_start_balance(s)),
        open_positions=list(s.get("positions", [])),
        pending_orders=list(s.get("orders", [])),
        closed_trades=list(s.get("closed", [])),
        challenge_passed=bool(s.get("challenge_passed")),
        trading_halted=bool(s.get("trading_halted")),
        halt_reason=s.get("halt_reason", ""),
    )
    if marks:
        st.equity = _engine(s).mark_to_market_equity(st, marks)
    return st


def day_reset_ms(now_ms=None):
    """Most recent Breakout daily reset (00:30 UTC)."""
    return _rules({"start_equity": 10000.0}).daily_reset_ms(now_ms)


def day_start_balance(s, now_ms=None):
    """Equity snapshot at 00:30 UTC: closed P&L + realised partials before the reset.

    Daily loss is evaluated on equity (realized + unrealized) vs this snapshot.
    The snapshot itself uses realised balances at the reset boundary.
    """
    if s.get("day_start_equity") is not None and now_ms is None:
        # Prefer explicitly rolled value when present (updated each process())
        pass
    day0 = day_reset_ms(now_ms)
    bal = s["start_equity"]
    for x in s["closed"]:
        if x["closed_ms"] < day0:
            bal += x["pnl"]
        else:
            bal += sum(q["pnl"] for q in x.get("partials", []) if q["at_ms"] < day0)
    for p in s["positions"]:
        bal += sum(q["pnl"] for q in p.get("partials", []) if q["at_ms"] < day0)
    return bal


def floor(s):
    """Equity below this fails: max(static 3% under start, 3% under 00:30 UTC balance)."""
    return max(
        s["start_equity"] * (1 - MAX_DD_PCT / 100),
        day_start_balance(s) * (1 - DAILY_PCT / 100),
    )


def open_risk(s):
    """$ lost if every open position and pending order hit its stop (fees + slip included)."""
    r = 0.0
    for p in s["positions"]:
        r += COST.stop_loss_dollars(p["qty"], p["entry"], p["stop"], include_slippage_buffer=True)
    return r + sum(pending_risk(s, o) for o in s["orders"])


def pending_risk(s, o):
    """Estimated dollar risk of a pending order including fees + slippage buffer."""
    if o.get("qty") and isinstance(o.get("stop"), (int, float)) and o.get("level"):
        return COST.stop_loss_dollars(o["qty"], o["level"], o["stop"], include_slippage_buffer=True)
    if o.get("notional") and isinstance(o.get("stop"), (int, float)) and o.get("level"):
        qty = o["notional"] / o["level"]
        return COST.stop_loss_dollars(qty, o["level"], o["stop"], include_slippage_buffer=True)
    risk_pct = o.get("risk_pct") or s.get("risk_pct") or BASE_RISK_PCT
    return s["start_equity"] * risk_pct / 100 * 1.2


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
        out += [{"t": x[0], "T": x[6], "o": float(x[1]), "h": float(x[2]), "l": float(x[3]), "c": float(x[4])} for x in k]
        if len(k) < 1500:
            break
        start_ms = k[-1][0] + 1
    return [b for b in out if b["T"] < now]  # closed candles only


def load():
    if STATE.exists():
        s = json.loads(STATE.read_text())
        s.setdefault("risk_pct", BASE_RISK_PCT)
        s.setdefault("day_start_equity", s.get("equity", s.get("start_equity", 10000.0)))
        s.setdefault("challenge_passed", False)
        s.setdefault("trading_halted", False)
        s.setdefault("halt_reason", "")
        s.setdefault("venue", "breakout_turbo")
        return s
    return {
        "start_equity": 10000.0, "equity": 10000.0, "day_start_equity": 10000.0,
        "risk_pct": BASE_RISK_PCT, "orders": [], "positions": [], "closed": [],
        "challenge_passed": False, "trading_halted": False, "halt_reason": "",
        "venue": "breakout_turbo",
    }


def save(s):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(s, indent=2))


def price_now(symbol="BTCUSDT"):
    return float(get(f"{REST}/fapi/v1/ticker/price?symbol={symbol}")["price"])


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


def open_position(s, o, entry, at_ms, events):
    side = 1 if o["side"] == "long" else -1
    stop = resolve_stop(o["stop"], side, at_ms, sym(o))
    risk_px = (entry - stop) * side
    if risk_px <= entry * 0.0005:
        events.append(f"SKIPPED {o['id']}: stop {px(stop)} is on the wrong side of (or too close to) entry {px(entry)}")
        return
    target = o.get("target") or entry + side * o["target_r"] * risk_px

    # Roll / sync day-start equity at Breakout 00:30 UTC
    eng = _engine(s)
    st = _account_state(s)
    st, reset_ms = eng.maybe_roll_daily(st, int(at_ms), s.get("last_daily_reset_ms"))
    s["day_start_equity"] = st.day_start_equity
    s["last_daily_reset_ms"] = reset_ms
    s["challenge_passed"] = st.challenge_passed
    s["trading_halted"] = st.trading_halted
    s["halt_reason"] = st.halt_reason

    # Full-port is permanently disabled on Breakout Turbo
    if o.get("full_port"):
        events.append(f"SKIPPED {o['id']}: full-port sizing is disabled on Breakout Turbo (use fractional risk)")
        return

    risk_pct = o.get("risk_pct")
    decision = eng.assert_trade(
        st,
        symbol=sym(o),
        side=o["side"],
        entry=entry,
        stop=stop,
        risk_pct=risk_pct,
        corr_units=float(o.get("corr_units", 1.0)),
    )
    if not decision.allowed:
        events.append(f"SKIPPED {o['id']}: risk engine refused — {decision.reason}")
        try:
            from breakout_turbo.shadow import ShadowRecord
            raw_p = o.get("p_win")
            if raw_p is None and o.get("conf") is not None:
                raw_p = float(o["conf"]) / 100.0
            ShadowLog(SHADOW_PATH).log(ShadowRecord(
                id=f"SH-{o['id']}", symbol=sym(o), side=o["side"], entry=entry, stop=stop,
                target=target, book=o.get("book", "swing"), reason=decision.reason,
                p_win=float(raw_p or 0.0),
                ev_r=0.0, r_tp_net=0.0, r_sl_net=0.0,
                features={"prob_source": o.get("prob_source", "unknown"), "risk": decision.as_dict()},
                at_ms=int(at_ms),
            ))
        except Exception:
            pass
        return

    qty = decision.qty
    risk_pct = decision.risk_pct
    p = {"id": o["id"], "symbol": sym(o), "book": o.get("book", "swing"), "side": o["side"], "entry": entry, "stop": stop,
         "target": target, "qty": qty, "risk_pct": risk_pct, "opened_ms": at_ms, "note": o.get("note", ""),
         "max_hold_h": o.get("max_hold_h", 168), "conf": o.get("conf"), "p_win": o.get("p_win"),
         "corr_group": "crypto_directional", "corr_units": float(o.get("corr_units", 1.0)),
         "manage": o.get("manage", "tp1_trail"), "orig_qty": qty, "orig_stop": stop, "partials": [], "checked_ms": at_ms,
         "leverage_cap": decision.leverage_cap, "stop_loss_dollars": decision.stop_loss_dollars}
    s["positions"].append(p)
    events.append(
        f"ENTERED {p['book']} {p['side'].upper()} {p['id']} {p['symbol']} @ {px(entry)} | stop {px(stop)} | "
        f"target {px(target)} | size {qty:.6f} (${qty * entry:,.0f} notional, risk ${decision.risk_dollars:,.2f}, "
        f"{risk_pct:.3f}% of start, lev cap {decision.leverage_cap:g}x) | {iso(at_ms)}"
    )
    if o.get("oco"):
        for other in [x for x in s["orders"] if x.get("oco") == o["oco"] and x["id"] != o["id"]]:
            s["orders"].remove(other)
            events.append(f"CANCELLED {other['id']} (OCO with {o['id']})")


def close_position(s, p, exit_px, at_ms, reason, events):
    side = 1 if p["side"] == "long" else -1
    # Breakout fee only on the close leg here; entry fee was conceptually paid at open.
    # Use round-trip fee on notional for parity with CostModel (entry+exit).
    pnl = (exit_px - p["entry"]) * side * p["qty"] - FEE * (p["entry"] + exit_px) * p["qty"]
    s["equity"] += pnl
    total = pnl + sum(x["pnl"] for x in p.get("partials", []))  # partials were added to equity when taken
    risk_usd = abs(p["entry"] - p.get("orig_stop", p["stop"])) * p.get("orig_qty", p["qty"])
    s["positions"].remove(p)
    s["closed"].append({**p, "exit": exit_px, "closed_ms": at_ms, "reason": reason, "pnl": total,
                        "R": total / risk_usd if risk_usd else 0.0})
    # Challenge pass / fail halt
    eng = _engine(s)
    st = _account_state(s)
    eng.on_equity_update(st)
    s["challenge_passed"] = st.challenge_passed
    s["trading_halted"] = st.trading_halted
    s["halt_reason"] = st.halt_reason
    part = f" (runner ${pnl:+,.2f} + partials ${total - pnl:+,.2f})" if p.get("partials") else ""
    events.append(f"CLOSED {p.get('book', 'swing')} {p['side'].upper()} {p['id']} {sym(p)} @ {px(exit_px)} ({reason}) | PnL ${total:+,.2f}{part} = "
                  f"{total / risk_usd:+.2f}R | equity ${s['equity']:,.2f} | {iso(at_ms)}")
    if st.challenge_passed:
        events.append(f"CHALLENGE PASSED at ${s['equity']:,.2f} — new risk HALTED")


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
                    open_position(s, o, o["level"], b["t"], events)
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
                open_position(s, o, b["c"], b["T"] + 1, events)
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
    prices = {x: price_now(x) for x in sorted({"BTCUSDT"} | {sym(p) for p in s["positions"] + s["orders"]})}
    print("   ".join(f"{k[:-4]} {px(v)}" for k, v in prices.items()) + f"   |   {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    for e in events:
        print(f"EVENT: {e}")
    # Sync day-start at 00:30 UTC each report
    eng = _engine(s)
    st = _account_state(s)
    now_ms = int(time.time() * 1000)
    st, reset_ms = eng.maybe_roll_daily(st, now_ms, s.get("last_daily_reset_ms"))
    s["day_start_equity"] = st.day_start_equity
    s["last_daily_reset_ms"] = reset_ms
    eng.on_equity_update(st)
    s["challenge_passed"] = st.challenge_passed
    s["trading_halted"] = st.trading_halted
    s["halt_reason"] = st.halt_reason

    risk_pct = s.get("risk_pct", BASE_RISK_PCT)
    print(f"\nequity ${s['equity']:,.2f} ({(s['equity'] / s['start_equity'] - 1) * 100:+.2f}%, "
          f"Breakout Turbo target +{TARGET_PCT:.0f}% = ${s['start_equity'] * (1 + TARGET_PCT / 100):,.0f}; "
          f"risk {risk_pct}% of start, scalps {'ON' if SCALPS_ENABLED else 'QUARANTINED'})")
    room = s["equity"] - floor(s)
    static, daily = s["start_equity"] * (1 - MAX_DD_PCT / 100), day_start_balance(s) * (1 - DAILY_PCT / 100)
    print(f"floor ${floor(s):,.2f} ({'daily: 97% of 00:30 UTC balance' if daily >= static else 'static: start - 3% (never trails)'}; "
          f"static ${static:,.0f}, daily ${daily:,.2f}): "
          f"room ${room:,.2f} | open+pending risk ${open_risk(s):,.2f} "
          f"(fractional risk; max {int(_rules(s).max_room_fraction * 100)}% of binding room; fee {FEE * 100:.2f}%/side)"
          + ("   *** CHALLENGE PASSED — new risk halted ***" if s.get("challenge_passed")
             else ("   *** ACCOUNT FAILED ***" if room <= 0
                   else ("   *** DAILY CIRCUIT BREAKER ***" if s.get("trading_halted") else ""))))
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
    a.add_argument("--risk-pct", type=float, help="%% of STARTING balance risked (default 1.0; throttled near floors)")
    a.add_argument("--notional", type=float, help="(discouraged) fixed USD notional; prefer --risk-pct")
    a.add_argument("--level", type=float)
    a.add_argument("--stop", required=True, help="price, or low_since:ISO / high_since:ISO")
    a.add_argument("--target", type=float)
    a.add_argument("--target-r", type=float, help="TP1 in R: 50%% closes there, stop to breakeven, the rest trails 1R")
    a.add_argument("--fixed-target", action="store_true", help="close everything at the target (no TP1/trail)")
    a.add_argument("--expires")
    a.add_argument("--p-win", type=float, help="calibrated win probability from meta-model (0-1); required for live gate")
    a.add_argument("--conf", type=float, help="DEPRECATED Rule-23 vote%% — ignored for gating; use --p-win")
    a.add_argument("--prob-source", default="calibrated_meta",
                   help="calibrated_meta | rule23_vote_as_pct (refused) | vlm_chart (refused) | llm_confidence (refused)")
    a.add_argument("--source", default="desk", help="desk | external|social|ct (external refused on Breakout)")
    a.add_argument("--allow-scalp", action="store_true", help="override scalp quarantine (not recommended)")
    a.add_argument("--oco")
    a.add_argument("--max-hold-h", type=int, help="default 168 swing, 24 scalp")
    a.add_argument("--note", default="")
    a.add_argument("--arm-trigger", choices=["close_above", "close_below"], help="order only arms after this 4h close")
    a.add_argument("--arm-level", type=float)
    a.add_argument("--tag", type=float, help="rule 27: the close trigger only counts after price first trades this level (low <= tag for longs, high >= tag for shorts)")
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
    sh.add_argument("--max-hold-h", type=float, default=24, help="time exit, hours: 24 for scalps, the plan's hold (168) for swings")
    sh.add_argument("--limit", action="store_true", help="the plan was a resting limit: it only counts once price trades at --entry")
    na = sub.add_parser("new-account", help="archive a failed (or finished) account and start a fresh $10,000 one")
    na.add_argument("--why", required=True)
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
        if s.get("challenge_passed") or s.get("trading_halted"):
            sys.exit(f"refused: trading halted ({s.get('halt_reason') or 'challenge_passed / circuit breaker'})")
        room = s["equity"] - floor(s)
        if room <= 0:
            sys.exit("refused: equity is at or below the max-drawdown / daily-loss floor (account failed: run new-account)")

        # Breakout compliance + quarantine gates
        allow_scalp = bool(getattr(args, "allow_scalp", False)) or SCALPS_ENABLED
        gate = TradeGate(_engine(s), COST, scalps_enabled=allow_scalp,
                         allow_external_signals=ALLOW_EXTERNAL_SIGNALS)
        stop_num = float(args.stop) if args.stop.replace(".", "", 1).isdigit() else None
        ref = args.level or (price_now(args.symbol) if args.trigger == "market" else None)
        p_win = args.p_win
        if p_win is None and args.conf is not None:
            print("WARNING: --conf is deprecated Rule-23 vote%%; not used as a probability. Pass --p-win from the meta-model.")
            p_win = None
        if p_win is None:
            # Allow pending placement without p_win, but market entries need a calibrated probability
            if args.trigger == "market":
                sys.exit("refused: market entries require --p-win (calibrated meta-model probability)")
            p_win = 0.0
        if ref is not None and stop_num is not None:
            tgt = args.target
            if tgt is None:
                side_s = 1 if args.side == "long" else -1
                tgt = ref + side_s * args.target_r * abs(ref - stop_num)
            gd = gate.evaluate(
                _account_state(s),
                symbol=args.symbol,
                side=args.side,
                entry=ref,
                stop=stop_num,
                target_r=abs(tgt - ref) / abs(ref - stop_num),
                p_win=float(p_win),
                book=args.book,
                source=args.source,
                features={"prob_source": args.prob_source},
            )
            if not gd.take and args.trigger == "market":
                ShadowLog(SHADOW_PATH).from_gate(
                    gd, id=f"SH-{args.id}", symbol=args.symbol, side=args.side,
                    entry=ref, stop=stop_num, target=tgt, book=args.book,
                )
                sys.exit(f"refused by TradeGate: {gd.reason}")
            if not gd.take:
                events.append(f"GATE WARNING {args.id}: {gd.reason} (order still placed for shadow/pending; fill will re-check risk)")

        if args.book == "scalp" and not allow_scalp:
            sys.exit("refused: scalp book is QUARANTINED on Breakout Turbo (audit: 17% WR, -0.42R). "
                     "Pass --allow-scalp only for research.")
        if args.book == "scalp":
            if not args.note:
                sys.exit("a scalp needs --note: the thesis and what invalidates it")
            if sum(p.get("book") == "scalp" for p in s["positions"]) >= MAX_OPEN:
                sys.exit(f"refused: already {MAX_OPEN} open scalps")
            day0 = day_reset_ms()
            lost = -sum(x["pnl"] for x in s["closed"] if x.get("book") == "scalp" and x["closed_ms"] >= day0)
            if lost >= s["equity"] * SCALP_DAY_STOP / 100:
                sys.exit(f"refused: scalp book is down ${lost:,.0f} today (limit {SCALP_DAY_STOP}%); "
                         f"no new scalps until 00:30 UTC")

        risk_pct = args.risk_pct or (SCALP_RISK if args.book == "scalp" else s.get("risk_pct", BASE_RISK_PCT))
        stop = float(args.stop) if args.stop.replace(".", "", 1).isdigit() else args.stop
        o = {"id": args.id, "symbol": args.symbol, "book": args.book, "side": args.side, "trigger": args.trigger,
             "tf": args.tf, "level": args.level, "stop": stop, "target": args.target, "target_r": args.target_r,
             "manage": "fixed" if args.fixed_target else "tp1_trail",
             "oco": args.oco, "note": args.note, "conf": args.conf, "p_win": args.p_win,
             "prob_source": args.prob_source, "source": args.source,
             "risk_pct": risk_pct, "notional": args.notional, "full_port": False,
             "corr_units": 1.0,
             "max_hold_h": args.max_hold_h or (24 if args.book == "scalp" else 168),
             "created_ms": parse_time(args.created) if args.created else time.time() * 1000,
             "arm": {"trigger": args.arm_trigger, "level": args.arm_level} if args.arm_trigger else None,
             "tag": args.tag,
             "expires_ms": parse_time(args.expires) if args.expires else
                           (time.time() * 1000 + 2 * 3600e3 if args.book == "scalp" and args.trigger != "market" else None)}
        if args.trigger == "market":
            open_position(s, o, price_now(args.symbol), time.time() * 1000, events)
        else:
            if args.level is None:
                sys.exit("--level required for close_above / close_below / limit")
            s["orders"].append(o)
            events.append(f"PLACED {o['id']} [{o['book']}] {o['symbol']} {o['side'].upper()} on "
                          f"{'limit' if o['trigger'] == 'limit' else o['tf'] + ' ' + o['trigger']} {px(o['level'])}")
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
                                           "limit": args.limit})
        events.append(f"SHADOW logged {args.id}: {args.side} {args.symbol} @ {px(args.entry)} ({args.why})")
    elif args.cmd == "new-account":
        if s["positions"]:
            sys.exit("refused: close the open position first")
        arch = STATE.parent / "accounts"
        arch.mkdir(exist_ok=True)
        n = len(list(arch.glob("account_*.json"))) + 1
        s["ended_ms"], s["ended_why"] = time.time() * 1000, args.why
        (arch / f"account_{n}.json").write_text(json.dumps(s, indent=2))
        events.append(f"NEW ACCOUNT: account {n} archived at ${s['equity']:,.2f} ({args.why}); fresh $10,000 account started")
        s = {"start_equity": 10000.0, "equity": 10000.0, "day_start_equity": 10000.0,
             "risk_pct": BASE_RISK_PCT, "orders": [], "positions": [], "closed": [],
             "shadow": [], "account_no": n + 1, "started_ms": time.time() * 1000,
             "challenge_passed": False, "trading_halted": False, "halt_reason": "",
             "venue": "breakout_turbo", "last_daily_reset_ms": day_reset_ms()}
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
