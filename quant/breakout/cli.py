"""CLI for Breakout Turbo framework: build-events / train / score / shadow / dry-run.

Examples:
  python3 -m breakout.cli risk-demo --start 10000
  python3 -m breakout.cli dry-run
  python3 -m breakout.cli build-events --ohlcv path/to/1h.csv --out events.parquet
  python3 -m breakout.cli train --events events.parquet --out models/meta_logistic.json
  python3 -m breakout.cli score --ohlcv path/to/1h.csv --side long --model models/meta_logistic.json
  python3 -m breakout.cli shadow-decide --symbol BTCUSDT --side long --entry 100 --stop 98.5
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

from .config import (
    DEFAULT_CALIBRATION,
    DEFAULT_MAX_HOLD_H,
    DEFAULT_MODEL_C,
    DEFAULT_SETUP_MIN_GAP,
    DEFAULT_SWING_HORIZON,
    DEFAULT_SWING_RR,
    DEFAULT_SWING_STOP_MULT,
    BreakoutTurboConfig,
    TURBO_10K,
    TURBO_25K,
)
from .costs import CostModel, expectancy_net
from .decide import CandidateTrade, DecisionEngine
from .execution import ExecMode, PaperAdapter, TicketFileAdapter, execute_decision
from .features import META_FEATURES, build_features_from_ohlcv, side_align
from .labels import label_y_hit_tp, triple_barrier_from_frame
from .model import CalibratedMetaModel, MetaModelArtifact, score_probabilities
from .risk import AccountState, OpenPosition, PropRiskEngine, TradeProposal
from .setups import is_confluence_trend_setup, model_requires_setup, select_confluence_trend_indices


def _cfg_from_args(args) -> BreakoutTurboConfig:
    start = float(getattr(args, "start", 10_000) or 10_000)
    slip = float(getattr(args, "slippage", 0.0002) or 0.0002)
    scalp = bool(getattr(args, "allow_scalp", False))
    return BreakoutTurboConfig(
        start_balance=start,
        slippage_per_side=slip,
        scalp_book_enabled=scalp,
    )


def _load_ohlcv(path: Path):
    """Load OHLCV CSV/parquet. Required: t (or open_time_ms), O/H/L/C/V (case-insensitive)."""
    import pandas as pd

    if path.suffix == ".parquet":
        df = pd.read_parquet(path)
    else:
        df = pd.read_csv(path)
    colmap = {c.lower(): c for c in df.columns}

    def col(*names):
        for n in names:
            if n.lower() in colmap:
                return df[colmap[n.lower()]].values
        raise SystemExit(f"OHLCV missing column (tried {names}); have {list(df.columns)}")

    t = col("t", "open_time_ms", "open_time", "timestamp")
    o = col("o", "open").astype(float)
    h = col("h", "high").astype(float)
    l = col("l", "low").astype(float)
    c = col("c", "close").astype(float)
    v = col("v", "volume").astype(float)
    if "tbv" in colmap or "taker_buy_volume" in colmap:
        tbv = col("tbv", "taker_buy_volume").astype(float)
    else:
        tbv = v * 0.5
    # Optional funding
    ft = fr = None
    if "funding_t" in colmap and "funding_rate" in colmap:
        ft = df[colmap["funding_t"]].values
        fr = df[colmap["funding_rate"]].values.astype(float)
    return t.astype(np.int64), o, h, l, c, v, tbv, ft, fr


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

    weak = CandidateTrade(
        symbol="BTCUSDT",
        side="long",
        entry=100_000.0,
        stop=99_500.0,
        target_r=2.0,
        p_win=0.40,
        setup_id="weak",
    )
    d4 = eng.decide(state, weak)
    print("weak EV shadow:", d4.reason, f"EV={d4.expectancy_r:.4f}R shadow={d4.shadow}")
    print("shadow_log_n=", len(eng.shadow_log))
    return 0


def _setup_active_value(row, side: str):
    """Shared predicate result, or None when the row lacks closed-bar setup columns."""
    try:
        return bool(is_confluence_trend_setup(row, side))
    except (KeyError, TypeError, ValueError):
        return None


def cmd_build_events(args) -> int:
    """OHLCV → features → setup filter → side_align → triple_barrier → events.

    Binary y = 1 iff TP is hit BEFORE stop AND before the vertical barrier;
    timeouts and stop-outs are y = 0 (conservative — p_win = P(hit TP)).

    ``--setup confluence_trend`` (default) keeps only causal swing setups with
    a greedy ``--min-gap`` per symbol. ``--setup stride`` keeps the old every
    Nth-bar sampler for ablation.
    """
    import pandas as pd

    path = Path(args.ohlcv)
    if not path.exists():
        print(f"ohlcv not found: {path}", file=sys.stderr)
        return 1
    t, o, h, l, c, v, tbv, ft, fr = _load_ohlcv(path)
    X = build_features_from_ohlcv(t, o, h, l, c, v, tbv, funding_t=ft, funding_rate=fr)
    horizon = int(args.horizon)
    warm = max(200, horizon + 10)
    end = len(X) - horizon - 1
    setup = str(args.setup)
    if setup == "confluence_trend":
        idx_arr, side_arr = select_confluence_trend_indices(
            X,
            min_gap=int(args.min_gap),
            side=args.side,
            start=warm,
            end=end,
        )
        idx = idx_arr.tolist()
        sides = side_arr.astype(int)
    elif setup == "stride":
        # Ablation sampler: finite ATR after warmup, every `stride` bars
        stride = int(args.stride)
        idx = [i for i in range(warm, end, stride) if np.isfinite(X["atr"].iloc[i])]
        if args.side == "auto":
            sides = np.where(X["S"].iloc[idx].values >= 0, 1, -1).astype(int) if idx else np.zeros(0, dtype=int)
        else:
            sides = np.full(len(idx), 1 if args.side == "long" else -1, dtype=int)
    else:
        print(f"ERROR: unknown --setup {setup!r}", file=sys.stderr)
        return 1
    if not idx:
        print("no event indices after warmup", file=sys.stderr)
        return 1

    costs = CostModel.from_config(BreakoutTurboConfig())
    lab = triple_barrier_from_frame(
        X,
        idx,
        sides,
        stop_mult=float(args.stop_mult),
        rr=float(args.rr),
        horizon=horizon,
        costs=costs,
        bar_hours=float(args.bar_hours),
    )
    # y = 1 iff hit_tp (TP before stop and before vertical barrier); timeouts → 0
    y = label_y_hit_tp(lab["hit_tp"].values)
    Xs = side_align(X.loc[idx].reset_index(drop=True), sides)
    # Preserve funding NaNs as 0 after side-align (do NOT dropna the whole frame)
    for col in list(Xs.columns):
        if col.startswith("s_funding") or col in ("funding", "funding_z", "s_funding", "s_funding_z"):
            Xs[col] = Xs[col].fillna(0.0)

    events = Xs.copy()
    events["event_start_ms"] = X.loc[idx, "close_t"].values.astype(np.int64)
    # Vertical barrier end (or earlier exit from label)
    end_idx = lab["j_exit"].values.astype(int)
    events["event_end_ms"] = X["close_t"].values[end_idx]
    events["net_r"] = lab["R"].values
    events["R_gross"] = lab["R_gross"].values
    events["hit_tp"] = lab["hit_tp"].values.astype(int)
    events["y"] = y
    events["side"] = sides
    events["setup"] = setup

    # Fail loudly if required META_FEATURES missing
    missing = [c for c in META_FEATURES if c not in events.columns]
    if missing:
        print(f"ERROR: missing required feature columns: {missing}", file=sys.stderr)
        return 1

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix == ".parquet":
        events.to_parquet(out, index=False)
    else:
        events.to_csv(out, index=False)
    print(json.dumps({
        "saved": str(out),
        "n_events": int(len(events)),
        "y_rate": float(np.nanmean(y)),
        "setup": setup,
        "min_gap": int(args.min_gap) if setup == "confluence_trend" else None,
        "stop_mult": float(args.stop_mult),
        "rr": float(args.rr),
        "horizon": horizon,
        "timeout_as_y0": True,
        "note": "y=1 iff TP before stop and before vertical barrier; timeouts are y=0",
        "features": META_FEATURES,
    }, indent=2))
    return 0


def cmd_train(args) -> int:
    """Purged walk-forward L2 logistic. Brier/ECE/AUC are computed on OOS test only.

    ``--calibration none`` (default) fits each fold on ``train_idx ∪ calib_idx``,
    both still strictly purged and embargoed against ``test_idx``, and writes one
    final artifact fit on every cleaned row. ``platt`` / ``isotonic`` keep the
    calibrator on the purged calib slice and never refit it on the test block.
    """
    path = Path(args.events)
    if not path.exists():
        print(f"events file not found: {path}", file=sys.stderr)
        return 1
    import pandas as pd

    from .cv import assert_no_label_leakage, fit_indices_for_fold, quarterly_walk_forward

    if path.suffix == ".parquet":
        E = pd.read_parquet(path)
    else:
        E = pd.read_csv(path)

    # Fail loudly on missing required columns (never silently drop)
    required = list(META_FEATURES) + ["y", "event_start_ms", "event_end_ms"]
    missing = [c for c in required if c not in E.columns]
    if missing:
        print(f"ERROR: events missing required columns: {missing}", file=sys.stderr)
        return 1

    # Sort strictly by timestamp
    E = E.sort_values("event_start_ms").reset_index(drop=True)
    # Funding NaNs → 0; do not dropna() the whole dataset
    for col in META_FEATURES:
        if "funding" in col:
            E[col] = E[col].fillna(0.0)
    feat_ok = E[META_FEATURES].replace([np.inf, -np.inf], np.nan)
    bad = feat_ok.isna().any(axis=1)
    if bad.any():
        # Drop only rows with non-funding NaNs after funding fill — report count
        print(f"WARNING: dropping {int(bad.sum())} rows with NaN/inf in non-funding features", file=sys.stderr)
        E = E.loc[~bad].reset_index(drop=True)
    if len(E) < 50:
        print(f"ERROR: too few events after clean ({len(E)})", file=sys.stderr)
        return 1

    y_all = E["y"].astype(int).values
    X_all = E[META_FEATURES].values.astype(float)
    start_ms = E["event_start_ms"].values.astype(np.int64)
    end_ms = E["event_end_ms"].values.astype(np.int64)

    # Span of data → choose walk-forward window that yields ≥1 fold
    t0 = pd.Timestamp(start_ms.min(), unit="ms", tz="UTC")
    t1 = pd.Timestamp(start_ms.max(), unit="ms", tz="UTC")
    first_test = (t0 + pd.DateOffset(months=3)).strftime("%Y-%m-%d")
    last_end = (t1 + pd.DateOffset(months=3)).strftime("%Y-%m-%d")
    embargo_h = float(args.embargo_hours)

    folds = list(
        quarterly_walk_forward(
            start_ms,
            end_ms,
            first_test=first_test,
            last_test_end=last_end,
            embargo_hours=embargo_h,
            min_test=max(1, int(args.min_test)),
            calib_frac=float(args.calib_frac),
        )
    )
    if not folds:
        # Fallback: single purged chronological split when span is short (fixtures)
        print("WARNING: no quarterly folds — using single purged chronological split", file=sys.stderr)
        n = len(E)
        cut_te = int(n * 0.70)
        cut_cal = int(cut_te * (1.0 - float(args.calib_frac)))
        train_idx = np.arange(0, cut_cal)
        calib_idx = np.arange(cut_cal, cut_te)
        test_idx = np.arange(cut_te, n)
        te_start = start_ms[test_idx].min() if len(test_idx) else start_ms[-1]
        embargo_ms = int(embargo_h * 3_600_000)
        # Purge train/calib whose labels overlap the test embargo window
        train_idx = train_idx[end_ms[train_idx] < te_start - embargo_ms]
        calib_idx = calib_idx[end_ms[calib_idx] < te_start - embargo_ms]
        # Also purge train labels overlapping calib_start - embargo
        if len(calib_idx):
            calib_start = int(start_ms[calib_idx].min())
            train_idx = train_idx[end_ms[train_idx] < calib_start - embargo_ms]
        from .cv import WalkForwardFold

        folds = [
            WalkForwardFold(
                fold_id=0,
                train_idx=train_idx,
                test_idx=test_idx,
                test_start_ms=int(te_start),
                test_end_ms=int(start_ms[test_idx].max()) if len(test_idx) else int(te_start),
                calib_idx=calib_idx,
            )
        ]

    calibration = str(args.calibration)
    embargo_ms = int(embargo_h * 3_600_000)
    oos_y, oos_p = [], []
    last_model = None
    for fold in folds:
        fit_idx = fit_indices_for_fold(fold, calibration=calibration)
        # The rows actually fit — train ∪ calib when calibration is none — stay
        # strictly purged and embargoed against this fold's test block.
        assert_no_label_leakage(fit_idx, fold.test_idx, start_ms, end_ms, embargo_ms=embargo_ms)
        if calibration != "none" and len(fold.calib_idx):
            assert_no_label_leakage(
                fold.calib_idx, fold.test_idx, start_ms, end_ms, embargo_ms=embargo_ms
            )
        if len(fit_idx) < 30 or len(fold.test_idx) < 1:
            continue
        model = CalibratedMetaModel(C=float(args.C), calibration=calibration, feature_names=META_FEATURES)
        if calibration == "none":
            model.fit(X_all[fit_idx], y_all[fit_idx])
        else:
            # Calibrator sees only the purged calib slice, never the test block.
            ca = fold.calib_idx
            model.fit(
                X_all[fit_idx],
                y_all[fit_idx],
                X_all[ca] if len(ca) else None,
                y_all[ca] if len(ca) else None,
            )
        p_te = model.predict_proba(X_all[fold.test_idx])
        oos_y.append(y_all[fold.test_idx])
        oos_p.append(p_te)
        last_model = model

    if last_model is None or not oos_y:
        print("ERROR: no usable walk-forward folds", file=sys.stderr)
        return 1

    y_oos = np.concatenate(oos_y)
    p_oos = np.concatenate(oos_p)
    # Brier / ECE / AUC strictly on out-of-fold test blocks (never calib)
    rep = score_probabilities(y_oos, p_oos)

    setup_name = ""
    if "setup" in E.columns:
        modes = [str(v) for v in pd.unique(E["setup"].dropna())]
        if len(modes) == 1:
            setup_name = modes[0]

    # One final fit. calibration=none uses every cleaned row (OOS metrics above
    # already came from purged folds). platt/isotonic keep a purged calib tail.
    final = CalibratedMetaModel(C=float(args.C), calibration=calibration, feature_names=META_FEATURES)
    n = len(E)
    if calibration == "none":
        final.fit(X_all, y_all)
    else:
        cut = int(n * 0.75)
        if cut < n:
            calib_start = int(start_ms[cut])
            fit_idx = np.arange(0, cut)
            fit_idx = fit_idx[end_ms[fit_idx] < calib_start - embargo_ms]
            calib_idx = np.arange(cut, n)
            if len(fit_idx) < 30:
                fit_idx = np.arange(0, max(30, cut // 2))
            final.fit(X_all[fit_idx], y_all[fit_idx], X_all[calib_idx], y_all[calib_idx])
        else:
            final.fit(X_all, y_all)
    art = final.to_artifact()
    art.setup = setup_name
    setup_note = f"setup={setup_name}; " if setup_name else ""
    art.notes = (
        f"{setup_note}purged WF OOS brier={rep.brier:.4f} auc={rep.auc:.4f} ece={rep.ece:.4f}; "
        f"C={float(args.C)} calibration={calibration}; "
        "y=1 iff TP before stop/time; vote-% retired"
    )
    out = Path(args.out)
    art.save(out)
    print(json.dumps({
        "saved": str(out),
        "n": int(n),
        "n_oos": int(len(y_oos)),
        "n_folds": len(folds),
        "features": META_FEATURES,
        "train_n": art.train_n,
        "oos": {
            "brier": rep.brier,
            "brier_skill_vs_base_%": rep.brier_skill_vs_base,
            "auc": rep.auc,
            "ece": rep.ece,
            "mean_p": rep.mean_predicted,
            "base_rate": rep.base_rate,
        },
    }, indent=2))
    return 0


def cmd_score(args) -> int:
    """Score calibrated p_win + expectancy_r from a trained artifact + OHLCV features."""
    model_path = Path(args.model)
    if not model_path.exists():
        print(f"model not found: {model_path}", file=sys.stderr)
        return 1
    art = MetaModelArtifact.load(model_path)
    model = CalibratedMetaModel.from_artifact(art)
    setup_active = None

    if args.ohlcv:
        t, o, h, l, c, v, tbv, ft, fr = _load_ohlcv(Path(args.ohlcv))
        X = build_features_from_ohlcv(t, o, h, l, c, v, tbv, funding_t=ft, funding_rate=fr)
        setup_active = _setup_active_value(X.iloc[-1], args.side)
        side_i = 1 if args.side == "long" else -1
        Xs = side_align(X, np.full(len(X), side_i))
        for col in art.feature_names:
            if "funding" in col and col in Xs.columns:
                Xs[col] = Xs[col].fillna(0.0)
        missing = [c for c in art.feature_names if c not in Xs.columns]
        if missing:
            print(f"ERROR: missing feature columns: {missing}", file=sys.stderr)
            return 1
        row = Xs.iloc[[-1]][art.feature_names].replace([np.inf, -np.inf], np.nan)
        if row.isna().any().any():
            print("ERROR: latest bar has NaN features (warmup?)", file=sys.stderr)
            return 1
        p = float(model.predict_proba(row.values)[0])
        entry = float(args.entry) if args.entry is not None else float(X["C"].iloc[-1])
    elif args.features_json:
        feat = json.loads(Path(args.features_json).read_text() if Path(args.features_json).exists() else args.features_json)
        missing = [c for c in art.feature_names if c not in feat]
        if missing:
            print(f"ERROR: missing feature columns: {missing}", file=sys.stderr)
            return 1
        setup_active = _setup_active_value(feat, args.side)
        row = np.array([[float(feat[c]) for c in art.feature_names]], dtype=float)
        p = float(model.predict_proba(row)[0])
        entry = float(args.entry or 100_000)
    else:
        print("provide --ohlcv or --features-json", file=sys.stderr)
        return 1

    stop = float(args.stop) if args.stop is not None else (
        entry * (0.985 if args.side == "long" else 1.015)
    )
    rr = float(args.target_r)
    costs = CostModel.from_config(_cfg_from_args(args))
    r_tp, r_sl, cost_r = costs.net_r_targets(entry, stop, rr=rr, hold_hours=float(args.max_hold_h))
    ev = expectancy_net(p, r_tp, r_sl)
    out = {
        "p_win": p,
        "expectancy_r": ev,
        "r_tp_net": r_tp,
        "r_sl_net": r_sl,
        "cost_r": cost_r,
        "entry": entry,
        "stop": stop,
        "side": args.side,
        "model": str(model_path),
        "train_n": art.train_n,
        "setup_active": setup_active,
        "y_definition": "y=1 iff TP before stop and before vertical barrier; timeouts are y=0",
    }
    print(json.dumps(out, indent=2))
    return 0


def _model_path(args) -> Path:
    if getattr(args, "model", None):
        return Path(args.model)
    return Path(__file__).resolve().parent / "models" / "meta_logistic.json"


def cmd_shadow_decide(args) -> int:
    cfg = _cfg_from_args(args)
    eng = DecisionEngine(cfg)
    state = AccountState(
        start_balance=cfg.start_balance,
        equity=float(args.equity or cfg.start_balance),
        balance_at_daily_reset=float(args.equity or cfg.start_balance),
    )
    p_win = args.p_win
    setup_active = None
    X_setup = None
    # Same closed-bar predicate as build-events, whenever OHLCV is available.
    if args.ohlcv:
        t, o, h, l, c, v, tbv, ft, fr = _load_ohlcv(Path(args.ohlcv))
        X_setup = build_features_from_ohlcv(t, o, h, l, c, v, tbv, funding_t=ft, funding_rate=fr)
        setup_active = _setup_active_value(X_setup.iloc[-1], args.side)
    model_path = _model_path(args)
    art = MetaModelArtifact.load(model_path) if model_path.exists() else None
    setup_required = bool(art is not None and model_requires_setup(art))
    # Default: score from trained artifact when --p-win omitted
    if p_win is None:
        if art is not None and X_setup is not None:
            model = CalibratedMetaModel.from_artifact(art)
            side_i = 1 if args.side == "long" else -1
            Xs = side_align(X_setup, np.full(len(X_setup), side_i))
            # Fill ONLY funding NaNs; fail loudly on any other NaN/inf (match cmd_score)
            for col in art.feature_names:
                if "funding" in col and col in Xs.columns:
                    Xs[col] = Xs[col].fillna(0.0)
            row = Xs.iloc[[-1]][art.feature_names].replace([np.inf, -np.inf], np.nan)
            if row.isna().any().any():
                bad = [c for c in art.feature_names if row[c].isna().any()]
                print(f"ERROR: latest bar has NaN/inf in non-funding features: {bad}", file=sys.stderr)
                return 1
            p_win = float(model.predict_proba(row.values)[0])
        elif args.research or args.shadow:
            p_win = 0.45  # explicit research/shadow fallback only
            print("WARNING: no model/ohlcv — using research p_win=0.45", file=sys.stderr)
        else:
            print("ERROR: calibrated p_win required — pass --p-win or --model + --ohlcv "
                  "(or --research/--shadow for testing)", file=sys.stderr)
            return 1

    # Setup-conditioned models may not approve an off-setup bar. An explicit
    # --p-win does not bypass this; --allow-off-setup is the discretionary override.
    if setup_required and setup_active is False and not bool(getattr(args, "allow_off_setup", False)):
        reason = (
            "setup_active is false for this setup-conditioned model. "
            "Pass --allow-off-setup for a discretionary override."
        )
        print(json.dumps({
            "take": False,
            "reason": reason,
            "p_win": None if p_win is None else float(p_win),
            "symbol": args.symbol.upper(),
            "side": args.side,
            "entry": float(args.entry),
            "stop": float(args.stop),
            "target_r": float(args.target_r),
            "setup_active": False,
            "setup_required": True,
            "shadow": True,
            "qty": 0.0,
        }, indent=2))
        print(f"refused: {reason}", file=sys.stderr)
        return 1

    cand = CandidateTrade(
        symbol=args.symbol.upper(),
        side=args.side,
        entry=float(args.entry),
        stop=float(args.stop),
        target_r=float(args.target_r),
        p_win=float(p_win),
        book=args.book,
        setup_id=args.setup_id or "",
        note=args.note or "",
        is_external_signal=bool(args.external),
        require_p_win=False if (args.research or args.shadow) else None,
        max_hold_h=float(DEFAULT_MAX_HOLD_H),
    )
    d = eng.decide(state, cand)
    record = d.to_shadow_record()
    record["setup_active"] = setup_active
    record["setup_required"] = setup_required
    if d.take:
        record["take"] = True
        record["qty"] = d.risk.qty if d.risk else 0
        record["notional"] = d.risk.notional if d.risk else 0
    print(json.dumps(record, indent=2))
    # Never emit a live/paper ticket under --shadow / --research (even with --ticket-dir)
    if d.take and args.ticket_dir and not (args.shadow or args.research):
        from .execution import decision_to_ticket

        TicketFileAdapter(Path(args.ticket_dir)).submit(
            decision_to_ticket(d, mode=ExecMode.TICKET)
        )
    elif d.take and args.ticket_dir and (args.shadow or args.research):
        print("WARNING: --ticket-dir ignored under --shadow/--research (no execution ticket written)",
              file=sys.stderr)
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

    be = sub.add_parser("build-events", help="OHLCV → features → triple-barrier events (y=1 iff TP first)")
    be.add_argument("--ohlcv", required=True)
    be.add_argument("--out", default="events.parquet")
    be.add_argument("--setup", choices=["confluence_trend", "stride"], default="confluence_trend",
                    help="confluence_trend: causal swing setups (default); stride: every Nth bar ablation")
    be.add_argument("--min-gap", type=int, default=DEFAULT_SETUP_MIN_GAP,
                    help="minimum bars between confluence_trend events on one symbol")
    be.add_argument("--horizon", type=int, default=DEFAULT_SWING_HORIZON)
    be.add_argument("--stride", type=int, default=12, help="bar stride when --setup stride")
    be.add_argument("--stop-mult", type=float, default=DEFAULT_SWING_STOP_MULT)
    be.add_argument("--rr", type=float, default=DEFAULT_SWING_RR)
    be.add_argument("--bar-hours", type=float, default=1.0)
    be.add_argument("--side", choices=["auto", "long", "short"], default="auto")
    be.set_defaults(func=cmd_build_events)

    t = sub.add_parser("train", help="purged walk-forward L2 logistic; OOS Brier/ECE/AUC")
    t.add_argument("--events", required=True)
    t.add_argument("--out", default="quant/breakout/models/meta_logistic.json")
    t.add_argument("--C", type=float, default=DEFAULT_MODEL_C)
    t.add_argument("--calibration", choices=["none", "platt", "isotonic"], default=DEFAULT_CALIBRATION,
                   help="none fits train∪calib by log-loss; platt/isotonic calibrate on the purged calib slice")
    t.add_argument("--embargo-hours", type=float, default=24.0)
    t.add_argument("--calib-frac", type=float, default=0.25)
    t.add_argument("--min-test", type=int, default=5)
    t.set_defaults(func=cmd_train)

    sc = sub.add_parser("score", help="calibrated p_win + expectancy_r from artifact")
    sc.add_argument("--model", default="quant/breakout/models/meta_logistic.json")
    sc.add_argument("--ohlcv", default=None)
    sc.add_argument("--features-json", default=None)
    sc.add_argument("--side", choices=["long", "short"], default="long")
    sc.add_argument("--entry", type=float, default=None)
    sc.add_argument("--stop", type=float, default=None)
    sc.add_argument("--target-r", type=float, default=2.0)
    sc.add_argument("--max-hold-h", type=float, default=DEFAULT_MAX_HOLD_H)
    sc.add_argument("--start", type=float, default=10_000)
    sc.add_argument("--slippage", type=float, default=0.0002)
    sc.set_defaults(func=cmd_score)

    s = sub.add_parser("shadow-decide", help="score one candidate (shadow if skipped)")
    s.add_argument("--symbol", default="BTCUSDT")
    s.add_argument("--side", choices=["long", "short"], required=True)
    s.add_argument("--entry", type=float, required=True)
    s.add_argument("--stop", type=float, required=True)
    s.add_argument("--target-r", type=float, default=2.0)
    s.add_argument("--p-win", type=float, default=None, help="optional; else score from --model + --ohlcv")
    s.add_argument("--model", default=None)
    s.add_argument("--ohlcv", default=None)
    s.add_argument("--book", default="swing", choices=["swing", "scalp"])
    s.add_argument("--setup-id", default="")
    s.add_argument("--note", default="")
    s.add_argument("--external", action="store_true")
    s.add_argument("--research", action="store_true")
    s.add_argument("--shadow", action="store_true")
    s.add_argument("--allow-scalp", action="store_true")
    s.add_argument("--allow-off-setup", action="store_true",
                   help="discretionary override: approve a setup-conditioned model when setup_active is false")
    s.add_argument("--start", type=float, default=10_000)
    s.add_argument("--equity", type=float, default=None)
    s.add_argument("--ticket-dir", default=None)
    s.set_defaults(func=cmd_shadow_decide)

    args = ap.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
