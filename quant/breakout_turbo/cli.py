"""CLI for Breakout Turbo: train / score / shadow / dry-run / ticket.

Examples:
  python -m quant.breakout_turbo.cli rules --balance 25000
  python -m quant.breakout_turbo.cli train --events path/to/events.parquet
  python -m quant.breakout_turbo.cli dry-run --symbol BTCUSDT --side short \\
      --entry 95000 --stop 96500 --target 92000 --p-win 0.44
  python -m quant.breakout_turbo.cli ticket --outbox ./tickets ...
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

# Allow `python quant/breakout_turbo/cli.py` from repo root / quant/
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "quant") not in sys.path:
    sys.path.insert(0, str(_ROOT / "quant"))

from breakout_turbo.config import DeskConfig
from breakout_turbo.costs import CostModel
from breakout_turbo.cv import calibration_split, expanding_quarterly_folds
from breakout_turbo.decide import TradeGate
from breakout_turbo.execution import BreakoutTerminalAdapter, DeskRuntime, PaperExecutor
from breakout_turbo.features import MODEL_FEATURES, H1_MS
from breakout_turbo.model import CalibratedMetaModel, score_probabilities
from breakout_turbo.risk import PropFirmRiskEngine
from breakout_turbo.rules import AccountState, BreakoutTurboRules
from breakout_turbo.shadow import ShadowLog


def _rules_from_args(args) -> BreakoutTurboRules:
    return BreakoutTurboRules(starting_balance=float(args.balance))


def cmd_rules(args):
    r = _rules_from_args(args)
    print(json.dumps({
        "starting_balance": r.starting_balance,
        "profit_target": r.profit_target,
        "static_floor": r.static_floor,
        "daily_reset": f"{r.daily_reset_hour_utc:02d}:{r.daily_reset_minute_utc:02d} UTC",
        "daily_loss_pct": r.daily_loss_pct,
        "base_risk_pct": r.base_risk_pct,
        "daily_circuit_breaker_pct": r.daily_circuit_breaker_pct,
        "note": "Breakout Turbo 1-Step ONLY",
    }, indent=2))


def cmd_train(args):
    """Fit champion L2 logistic (+ Platt) on a prepared events parquet.

    Expected columns: MODEL_FEATURES + y (+ close_t, t_exit for purged CV).
    """
    path = Path(args.events)
    E = pd.read_parquet(path) if path.suffix == ".parquet" else pd.read_csv(path)
    for c in MODEL_FEATURES + ["y"]:
        if c not in E.columns:
            sys.exit(f"missing column {c}")
    if "close_t" not in E.columns or "t_exit" not in E.columns:
        # Fit on full sample without walk-forward (research only)
        print("WARN: no close_t/t_exit — fitting on full sample (no purged CV)")
        n = len(E)
        cut = int(n * 0.75)
        model = CalibratedMetaModel(C=args.C, use_platt=True)
        model.fit(E.iloc[:cut], E.y.values[:cut], E.iloc[cut:], E.y.values[cut:])
        p = model.predict_proba(E)
        rep = score_probabilities(E.y.values, p)
    else:
        start_ms = E["close_t"].values.astype(np.int64)
        end_ms = E["t_exit"].values.astype(np.int64)
        preds = np.full(len(E), np.nan)
        last_model = None
        for fold in expanding_quarterly_folds(start_ms, end_ms, embargo_hours=24, min_test=args.min_test):
            fit_idx, cal_idx = calibration_split(
                fold.train_idx, end_ms, start_ms, embargo_ms=24 * H1_MS
            )
            if len(fit_idx) < 100:
                continue
            m = CalibratedMetaModel(C=args.C, use_platt=True)
            Xcal = E.iloc[cal_idx] if len(cal_idx) else None
            ycal = E.y.values[cal_idx] if len(cal_idx) else None
            m.fit(E.iloc[fit_idx], E.y.values[fit_idx], Xcal, ycal)
            preds[fold.test_idx] = m.predict_proba(E.iloc[fold.test_idx])
            last_model = m
            print(f"fold {fold.fold_id}: train {len(fold.train_idx)} test {len(fold.test_idx)}")
        mask = np.isfinite(preds)
        rep = score_probabilities(E.y.values[mask], preds[mask])
        model = last_model
        if model is None:
            sys.exit("no folds produced a model")
    out = Path(args.out)
    art = model.to_artifact(rep)
    art.save(out)
    print(json.dumps(rep.as_dict(), indent=2))
    print(f"saved {out}")


def cmd_dry_run(args):
    rules = _rules_from_args(args)
    costs = CostModel()
    state = AccountState.fresh(rules.starting_balance)
    if args.equity:
        state.equity = float(args.equity)
        state.day_start_equity = float(args.day_equity or args.equity)
    runtime = DeskRuntime(rules, PaperExecutor(costs), costs=costs)
    target = float(args.target) if args.target is not None else (
        float(args.entry) + (1 if args.side == "long" else -1) * abs(float(args.entry) - float(args.stop)) * float(args.target_r)
    )
    result = runtime.propose(
        state,
        id=args.id,
        symbol=args.symbol.upper(),
        side=args.side,
        entry=float(args.entry),
        stop=float(args.stop),
        target=target,
        p_win=float(args.p_win),
        book=args.book,
        source=args.source,
        features={"prob_source": args.prob_source},
        note=args.note,
        dry_run=True,
    )
    print(json.dumps(result, indent=2, default=float))


def cmd_ticket(args):
    rules = _rules_from_args(args)
    costs = CostModel()
    state = AccountState.fresh(rules.starting_balance)
    adapter = BreakoutTerminalAdapter(args.outbox)
    runtime = DeskRuntime(rules, adapter, costs=costs)
    target = float(args.target) if args.target is not None else (
        float(args.entry) + (1 if args.side == "long" else -1) * abs(float(args.entry) - float(args.stop)) * float(args.target_r)
    )
    result = runtime.propose(
        state,
        id=args.id,
        symbol=args.symbol.upper(),
        side=args.side,
        entry=float(args.entry),
        stop=float(args.stop),
        target=target,
        p_win=float(args.p_win),
        book=args.book,
        source=args.source,
        features={"prob_source": "calibrated_meta"},
        note=args.note,
        dry_run=False,
    )
    print(json.dumps(result, indent=2, default=float))


def cmd_shadow_stats(args):
    path = Path(args.path)
    if not path.exists():
        sys.exit(f"no shadow log at {path}")
    rows = [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    print(f"shadow records: {len(rows)}")
    reasons = {}
    for r in rows:
        reasons[r.get("reason", "?")] = reasons.get(r.get("reason", "?"), 0) + 1
    for k, v in sorted(reasons.items(), key=lambda x: -x[1]):
        print(f"  {v:4d}  {k}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="breakout_turbo", description="Breakout Turbo quant framework CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("rules", help="print Turbo rules for an account size")
    p.add_argument("--balance", type=float, default=10000)
    p.set_defaults(func=cmd_rules)

    p = sub.add_parser("train", help="train calibrated meta-model (purged walk-forward when timestamps present)")
    p.add_argument("--events", required=True)
    p.add_argument("--out", default="quant/breakout_turbo/artifacts/meta_model.json")
    p.add_argument("--C", type=float, default=0.05)
    p.add_argument("--min-test", type=int, default=50)
    p.set_defaults(func=cmd_train)

    for name, help_ in (("dry-run", "evaluate a candidate without executing"),
                        ("ticket", "emit a Breakout Terminal trade ticket if gate passes")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--balance", type=float, default=10000)
        p.add_argument("--equity", type=float)
        p.add_argument("--day-equity", type=float)
        p.add_argument("--id", default="T1")
        p.add_argument("--symbol", default="BTCUSDT")
        p.add_argument("--side", choices=["long", "short"], required=True)
        p.add_argument("--entry", type=float, required=True)
        p.add_argument("--stop", type=float, required=True)
        p.add_argument("--target", type=float)
        p.add_argument("--target-r", type=float, default=2.0)
        p.add_argument("--p-win", type=float, required=True)
        p.add_argument("--book", choices=["swing", "scalp"], default="swing")
        p.add_argument("--source", default="desk")
        p.add_argument("--prob-source", default="calibrated_meta")
        p.add_argument("--note", default="")
        if name == "ticket":
            p.add_argument("--outbox", default="quant/breakout_turbo/tickets")
            p.set_defaults(func=cmd_ticket)
        else:
            p.set_defaults(func=cmd_dry_run)

    p = sub.add_parser("shadow-stats", help="summarize a shadow JSONL log")
    p.add_argument("--path", default="quant/paper/shadow.jsonl")
    p.set_defaults(func=cmd_shadow_stats)

    args = ap.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
