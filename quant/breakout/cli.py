"""CLI for Breakout Turbo framework: train / shadow / dry-run / risk-check.

Examples:
  python3 -m breakout.cli risk-demo --start 10000
  python3 -m breakout.cli dry-run
  python3 -m breakout.cli train --events path/to/events.parquet --out models/meta.json
  python3 -m breakout.cli shadow-decide --symbol BTCUSDT --side long --entry 100 --stop 98 --p-win 0.45
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

# Allow `python3 -m breakout.cli` from quant/ and `python3 quant/breakout/cli.py`
if __name__ == "__main__" and __package__ is None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "breakout"

from .config import BreakoutTurboConfig, TURBO_10K, TURBO_25K
from .costs import CostModel, expectancy_net
from .decide import CandidateTrade, DecisionEngine
from .execution import ExecMode, PaperAdapter, TicketFileAdapter, execute_decision
from .model import CalibratedMetaModel, MetaModelArtifact, score_probabilities
from .risk import AccountState, OpenPosition, PropRiskEngine, TradeProposal


def _cfg_from_args(args) -> BreakoutTurboConfig:
    start = float(getattr(args, "start", 10_000) or 10_000)
    slip = float(getattr(args, "slippage", 0.0002) or 0.0002)
    return BreakoutTurboConfig(start_balance=start, slippage_per_side=slip)


def cmd_risk_demo(args) -> int:
    for start, label in ((10_000, "10k"), (25_000, "25k")):
        cfg = BreakoutTurboConfig(start_balance=start)
        eng = PropRiskEngine(cfg)
        state = AccountState(
            start_balance=start,
            equity=start,
            balance_at_daily_reset=start,
        )
        print(f"\n=== Breakout Turbo {label} ===")
        print(f"profit target ${cfg.profit_target_equity:,.2f}")
        print(f"static floor  ${cfg.static_floor:,.2f} (never trails)")
        print(f"daily reset   {cfg.daily_reset_hour_utc:02d}:{cfg.daily_reset_minute_utc:02d} UTC")
        prop = TradeProposal(
            symbol="BTCUSDT",
            side="long",
            entry=100_000.0,
            stop=98_500.0,  # 1.5%
            target_r=2.0,
            p_win=0.45,
        )
        d = eng.evaluate(state, prop)
        print(f"sample BTC long 1.5% stop: allowed={d.allowed} qty={d.qty:.6f} "
              f"risk=${d.dollar_risk:.2f} ({d.risk_pct_used}%) stop_total=${d.stop_loss_total:.2f} "
              f"lev={d.leverage_used:.2f}x/{d.leverage_cap:.0f}x")
        # Oversized: 2.8% stop at full-port-like risk should be throttled/refused via room frac
        bad = TradeProposal(
            symbol="HYPEUSDT",
            side="long",
            entry=20.0,
            stop=19.44,  # 2.8%
            risk_pct=2.8,
            p_win=0.5,
        )
        d2 = eng.evaluate(state, bad)
        print(f"oversized HYPE 2.8% @ 2.8% risk: allowed={d2.allowed} reason={d2.reason}")
        # Pass halt
        passed = AccountState(start_balance=start, equity=cfg.profit_target_equity, balance_at_daily_reset=start)
        d3 = eng.evaluate(passed, prop)
        print(f"after +9% pass: allowed={d3.allowed} reason={d3.reason}")
    return 0


def cmd_dry_run(args) -> int:
    cfg = _cfg_from_args(args)
    eng = DecisionEngine(cfg)
    state = AccountState(
        start_balance=cfg.start_balance,
        equity=cfg.start_balance,
        balance_at_daily_reset=cfg.start_balance,
    )
    # Viable candidate: ~45% win, 2R, wide enough stop that fees don't kill EV
    cand = CandidateTrade(
        symbol="BTCUSDT",
        side="short",
        entry=100_000.0,
        stop=101_500.0,
        target_r=2.0,
        p_win=0.48,
        setup_id="demo_B20",
        note="dry-run calibrated meta path",
        features={"s_ema_4h": 0.01, "s_funding_z": -0.5},
    )
    d = eng.decide(state, cand)
    print("decision:", d.reason, f"take={d.take} p={d.p_win:.3f} EV={d.expectancy_r:.4f}R")
    adapter = PaperAdapter()
    result = execute_decision(d, adapter, mode=ExecMode.PAPER)
    print("exec:", json.dumps(result, default=str))

    # Quarantined scalp
    scalp = CandidateTrade(
        symbol="ETHUSDT",
        side="long",
        entry=3000.0,
        stop=2985.0,
        target_r=1.5,
        book="scalp",
        p_win=0.55,
        setup_id="scalp_demo",
    )
    d2 = eng.decide(state, scalp)
    print("scalp quarantine:", d2.reason, f"take={d2.take}")

    # External signal blocked
    ext = CandidateTrade(
        symbol="HYPEUSDT",
        side="long",
        entry=20.0,
        stop=19.7,
        target_r=2.0,
        p_win=0.6,
        is_external_signal=True,
        note="copied from CT — must refuse",
    )
    d3 = eng.decide(state, ext)
    print("external signal:", d3.reason, f"take={d3.take}")

    # Negative EV skip → shadow
    weak = CandidateTrade(
        symbol="BTCUSDT",
        side="long",
        entry=100_000.0,
        stop=99_500.0,  # 0.5% stop → fees eat edge
        target_r=2.0,
        p_win=0.40,
        setup_id="weak",
    )
    d4 = eng.decide(state, weak)
    print("weak EV shadow:", d4.reason, f"EV={d4.expectancy_r:.4f}R shadow={d4.shadow}")
    print("shadow_log_n=", len(eng.shadow_log))
    return 0


def cmd_shadow_decide(args) -> int:
    cfg = _cfg_from_args(args)
    eng = DecisionEngine(cfg)
    state = AccountState(
        start_balance=cfg.start_balance,
        equity=float(args.equity or cfg.start_balance),
        balance_at_daily_reset=float(args.equity or cfg.start_balance),
    )
    cand = CandidateTrade(
        symbol=args.symbol.upper(),
        side=args.side,
        entry=float(args.entry),
        stop=float(args.stop),
        target_r=float(args.target_r),
        p_win=float(args.p_win),
        book=args.book,
        setup_id=args.setup_id or "",
        note=args.note or "",
        is_external_signal=bool(args.external),
    )
    d = eng.decide(state, cand)
    print(json.dumps(d.to_shadow_record() if not d.take else {
        **d.to_shadow_record(),
        "take": True,
        "qty": d.risk.qty if d.risk else 0,
        "notional": d.risk.notional if d.risk else 0,
    }, indent=2))
    if d.take and args.ticket_dir:
        from .execution import decision_to_ticket

        TicketFileAdapter(Path(args.ticket_dir)).submit(
            decision_to_ticket(d, mode=ExecMode.TICKET)
        )
    return 0


def cmd_train(args) -> int:
    """Train L2 logistic + Platt on a parquet/csv of labeled events with feature columns."""
    path = Path(args.events)
    if not path.exists():
        print(f"events file not found: {path}", file=sys.stderr)
        print(
            "Provide a parquet/csv with columns y + META_FEATURES (see breakout.features). "
            "Generate via research pipeline or fixtures.",
            file=sys.stderr,
        )
        return 1
    import pandas as pd

    from .features import META_FEATURES

    if path.suffix == ".parquet":
        E = pd.read_parquet(path)
    else:
        E = pd.read_csv(path)
    cols = [c for c in META_FEATURES if c in E.columns]
    if "y" not in E.columns:
        print("events need binary column y", file=sys.stderr)
        return 1
    X = E[cols].replace([np.inf, -np.inf], np.nan).dropna()
    y = E.loc[X.index, "y"].astype(int).values
    Xv = X.values
    n = len(y)
    cut = int(n * 0.75)
    model = CalibratedMetaModel(C=float(args.C), calibration="platt", feature_names=cols)
    model.fit(Xv[:cut], y[:cut], Xv[cut:], y[cut:])
    p = model.predict_proba(Xv[cut:])
    rep = score_probabilities(y[cut:], p)
    out = Path(args.out)
    model.to_artifact().save(out)
    print(json.dumps({
        "saved": str(out),
        "n": n,
        "features": cols,
        "calib": {
            "brier": rep.brier,
            "brier_skill_vs_base_%": rep.brier_skill_vs_base,
            "auc": rep.auc,
            "ece": rep.ece,
            "mean_p": rep.mean_predicted,
            "base_rate": rep.base_rate,
        },
    }, indent=2))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="breakout", description="Breakout Turbo quant framework")
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("risk-demo", help="print Turbo 10k/25k risk invariants demo")
    r.set_defaults(func=cmd_risk_demo)

    d = sub.add_parser("dry-run", help="end-to-end decision + paper exec smoke test")
    d.add_argument("--start", type=float, default=10_000)
    d.add_argument("--slippage", type=float, default=0.0002)
    d.set_defaults(func=cmd_dry_run)

    s = sub.add_parser("shadow-decide", help="score one candidate (shadow if skipped)")
    s.add_argument("--symbol", default="BTCUSDT")
    s.add_argument("--side", choices=["long", "short"], required=True)
    s.add_argument("--entry", type=float, required=True)
    s.add_argument("--stop", type=float, required=True)
    s.add_argument("--target-r", type=float, default=2.0)
    s.add_argument("--p-win", type=float, required=True)
    s.add_argument("--book", default="swing", choices=["swing", "scalp"])
    s.add_argument("--setup-id", default="")
    s.add_argument("--note", default="")
    s.add_argument("--external", action="store_true")
    s.add_argument("--start", type=float, default=10_000)
    s.add_argument("--equity", type=float, default=None)
    s.add_argument("--ticket-dir", default=None)
    s.set_defaults(func=cmd_shadow_decide)

    t = sub.add_parser("train", help="fit calibrated L2 logistic meta-model")
    t.add_argument("--events", required=True)
    t.add_argument("--out", default="quant/breakout/models/meta_logistic.json")
    t.add_argument("--C", type=float, default=0.05)
    t.set_defaults(func=cmd_train)

    args = ap.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
