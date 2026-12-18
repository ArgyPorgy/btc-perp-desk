"""Causal confluence_trend sampling, calibration=none training, and live setup/funding parity."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from breakout.cli import main as cli_main
from breakout.config import BreakoutTurboConfig, DEFAULT_MODEL_C
from breakout.cv import assert_no_label_leakage, fit_indices_for_fold, quarterly_walk_forward
from breakout.data import MS_HOUR
from breakout.features import META_FEATURES, build_features_from_ohlcv
from breakout.model import CalibratedMetaModel, MetaModelArtifact
from breakout.setups import (
    is_confluence_trend_setup,
    model_requires_setup,
    select_confluence_trend_indices,
)

import paper_desk as desk


def _trend_ohlcv(n=900, direction=1, seed=0):
    """Smooth trend with pullbacks so rng48 sits inside the setup band."""
    rng = np.random.default_rng(seed)
    t0 = 1_577_836_800_000
    t0 = t0 - (t0 % MS_HOUR)
    t = t0 + np.arange(n) * MS_HOUR
    x = np.linspace(0, 1, n)
    trend = 100 * np.exp(direction * 0.9 * x)
    pull = np.zeros(n)
    for center in (360, 480, 600, 720):
        if center < n:
            pull += np.exp(-0.5 * ((np.arange(n) - center) / 8.0) ** 2)
    c = trend * (1 - direction * 0.035 * pull)
    c = c * np.exp(np.cumsum(rng.normal(0, 0.0003, n)))
    h = c * 1.001
    l = c * 0.999
    o = np.r_[c[0], c[:-1]]
    v = np.full(n, 100.0)
    tbv = v * (0.75 if direction == 1 else 0.25)
    return t, o, h, l, c, v, tbv


def _write_ohlcv(path: Path, t, o, h, l, c, v, tbv=None) -> None:
    data = {"t": t, "O": o, "H": h, "L": l, "C": c, "V": v}
    if tbv is not None:
        data["tbv"] = tbv
    pd.DataFrame(data).to_csv(path, index=False)


def _bars_from(t, o, h, l, c, v, tbv):
    return [
        {
            "t": int(t[i]),
            "T": int(t[i] + MS_HOUR - 1),
            "o": float(o[i]),
            "h": float(h[i]),
            "l": float(l[i]),
            "c": float(c[i]),
            "v": float(v[i]),
            "tbv": float(tbv[i]),
        }
        for i in range(len(t))
    ]


def _fit_tiny_model(path: Path, *, notes: str = "", setup: str = ""):
    rng = np.random.default_rng(0)
    X = rng.normal(size=(80, len(META_FEATURES)))
    y = np.where(np.arange(80) % 2 == 0, 0, 1)
    m = CalibratedMetaModel(C=0.5, calibration="none", feature_names=META_FEATURES)
    m.fit(X, y)
    art = m.to_artifact()
    art.notes = notes
    art.setup = setup
    art.save(path)
    return art


def test_predicate_matches_long_and_short_bounds():
    base = {"S": 6.0, "rng48": 0.5, "er48": 0.3, "atr": 1.0}
    assert is_confluence_trend_setup(base, "long")
    assert is_confluence_trend_setup(base, 1)
    assert not is_confluence_trend_setup({**base, "S": 4.0}, "long")
    assert not is_confluence_trend_setup({**base, "rng48": 0.95}, "long")
    assert not is_confluence_trend_setup({**base, "er48": 0.1}, "long")
    assert not is_confluence_trend_setup({**base, "atr": np.nan}, "long")
    short = {"S": -6.0, "rng48": 0.4, "er48": 0.3, "atr": 1.0}
    assert is_confluence_trend_setup(short, "short")
    assert not is_confluence_trend_setup(short, "long")
    assert not is_confluence_trend_setup({**short, "rng48": 0.9}, "short")
    assert not is_confluence_trend_setup({**short, "rng48": 0.1}, "short")


def test_min_gap_is_per_symbol_and_greedy():
    n = 30
    df = pd.DataFrame(
        {
            "S": np.full(n, 6.0),
            "rng48": np.full(n, 0.50),
            "er48": np.full(n, 0.40),
            "atr": np.ones(n),
            "symbol": ["BTC"] * 15 + ["ETH"] * 15,
        }
    )
    idx, sides = select_confluence_trend_indices(df, min_gap=12, side="long", start=0, end=n)
    assert set(sides.tolist()) == {1}
    # Each symbol keeps its own clock: BTC at 0 and 12, ETH at 15 and 27.
    assert idx.tolist() == [0, 12, 15, 27]
    same = df.copy()
    same["symbol"] = "BTC"
    idx_one, _ = select_confluence_trend_indices(same, min_gap=12, side="long", start=0, end=n)
    assert np.diff(idx_one).min() >= 12
    assert 15 not in idx_one.tolist()


def test_future_bar_mutation_does_not_change_past_setups():
    """Mutating bars after T_cut leaves triggers, sides, and features at <= T_cut unchanged."""
    t, o, h, l, c, v, tbv = _trend_ohlcv(n=900, direction=1, seed=0)
    X0 = build_features_from_ohlcv(t, o, h, l, c, v, tbv)
    horizon = 72
    start, end = 200, len(X0) - horizon - 1
    idx0, sides0 = select_confluence_trend_indices(
        X0, min_gap=12, side="auto", start=start, end=end
    )
    t_cut = 500
    past = idx0 <= t_cut
    assert past.any(), "synthetic trend produced no confluence_trend trigger at or before T_cut"
    assert (idx0 > t_cut).any(), "need a post-cut trigger so the mutation is not vacuous"

    c2, h2, l2, v2, tbv2 = c.copy(), h.copy(), l.copy(), v.copy(), tbv.copy()
    c2[t_cut + 1 :] *= 1.8
    h2[t_cut + 1 :] *= 1.8
    l2[t_cut + 1 :] *= 0.4
    v2[t_cut + 1 :] *= 3.0
    tbv2[t_cut + 1 :] *= 0.1
    X1 = build_features_from_ohlcv(t, o, h2, l2, c2, v2, tbv2)
    idx1, sides1 = select_confluence_trend_indices(
        X1, min_gap=12, side="auto", start=start, end=end
    )

    assert np.array_equal(idx0[past], idx1[idx1 <= t_cut])
    assert np.array_equal(sides0[past], sides1[idx1 <= t_cut])
    # Predicate itself is unchanged on every closed bar at or before the cut.
    for i in range(0, t_cut + 1):
        assert is_confluence_trend_setup(X0.iloc[i], 1) == is_confluence_trend_setup(X1.iloc[i], 1)
        assert is_confluence_trend_setup(X0.iloc[i], -1) == is_confluence_trend_setup(X1.iloc[i], -1)

    feature_cols = [col for col in X0.columns if col not in {"O", "H", "L", "C", "V", "t", "close_t"}]
    past0 = X0.iloc[: t_cut + 1][feature_cols]
    past1 = X1.iloc[: t_cut + 1][feature_cols]
    for col in feature_cols:
        a, b = past0[col].to_numpy(), past1[col].to_numpy()
        assert np.array_equal(np.isfinite(a), np.isfinite(b)), col
        both = np.isfinite(a) & np.isfinite(b)
        assert np.allclose(a[both], b[both]), col


def test_build_events_confluence_trend_cli(tmp_path):
    t, o, h, l, c, v, tbv = _trend_ohlcv()
    path = tmp_path / "ohlcv.csv"
    _write_ohlcv(path, t, o, h, l, c, v, tbv)
    out = tmp_path / "events.csv"
    rc = cli_main([
        "build-events",
        "--ohlcv", str(path),
        "--out", str(out),
        "--setup", "confluence_trend",
        "--min-gap", "12",
        "--side", "long",
    ])
    assert rc == 0
    E = pd.read_csv(out)
    assert len(E) >= 1
    assert set(E["setup"]) == {"confluence_trend"}
    assert (E["side"] == 1).all()
    gaps_h = np.diff(E["event_start_ms"].to_numpy()) / MS_HOUR
    assert gaps_h.min() >= 12
    for _, row in E.iterrows():
        assert is_confluence_trend_setup(row, "long")
    # Defaults are the swing barriers from the walk-forward that passed.
    assert E["event_end_ms"].sub(E["event_start_ms"]).max() <= 72 * MS_HOUR

    stride_out = tmp_path / "stride.csv"
    rc = cli_main([
        "build-events",
        "--ohlcv", str(path),
        "--out", str(stride_out),
        "--setup", "stride",
        "--stride", "12",
        "--horizon", "72",
    ])
    assert rc == 0
    S = pd.read_csv(stride_out)
    assert set(S["setup"]) == {"stride"}
    assert len(S) > len(E)


def test_train_calibration_none_preserves_purged_fit(tmp_path, monkeypatch):
    rng = np.random.default_rng(1)
    n = 2500
    t0 = int(pd.Timestamp("2020-01-01", tz="UTC").value // 10**6)
    rows = {c: rng.normal(size=n) for c in META_FEATURES}
    rows["side"] = rng.choice([-1, 1], size=n)
    rows["absS"] = rng.integers(0, 10, size=n).astype(float)
    rows["dow"] = rng.integers(0, 7, size=n).astype(float)
    rows["y"] = (np.arange(n) % 2).astype(int)
    rows["event_start_ms"] = t0 + np.arange(n) * 8 * MS_HOUR
    rows["event_end_ms"] = rows["event_start_ms"] + 72 * MS_HOUR
    rows["setup"] = "confluence_trend"
    path = tmp_path / "events.csv"
    pd.DataFrame(rows).to_csv(path, index=False)

    import breakout.cv as cv

    seen = []
    real = cv.assert_no_label_leakage

    def wrapped(train_idx, test_idx, start_ms, end_ms, *, embargo_ms):
        seen.append((np.asarray(train_idx, dtype=int).copy(), np.asarray(test_idx, dtype=int).copy(), int(embargo_ms)))
        return real(train_idx, test_idx, start_ms, end_ms, embargo_ms=embargo_ms)

    monkeypatch.setattr(cv, "assert_no_label_leakage", wrapped)
    out = tmp_path / "model.json"
    assert cli_main([
        "train",
        "--events", str(path),
        "--out", str(out),
        "--calibration", "none",
        "--C", "0.002",
        "--min-test", "5",
    ]) == 0
    art = json.loads(out.read_text())
    assert art["calibration"] == "none"
    assert art["C"] == pytest.approx(0.002)
    assert art["train_n"] == n  # one final fit on every cleaned row
    assert art["setup"] == "confluence_trend"
    assert "confluence_trend" in art["notes"]
    assert seen, "assert_no_label_leakage was not called"

    E = pd.read_csv(path).sort_values("event_start_ms")
    start_ms = E["event_start_ms"].to_numpy(dtype=np.int64)
    end_ms = E["event_end_ms"].to_numpy(dtype=np.int64)
    t0_ts = pd.Timestamp(int(start_ms.min()), unit="ms", tz="UTC")
    t1_ts = pd.Timestamp(int(start_ms.max()), unit="ms", tz="UTC")
    folds = list(
        quarterly_walk_forward(
            start_ms,
            end_ms,
            first_test=(t0_ts + pd.DateOffset(months=3)).strftime("%Y-%m-%d"),
            last_test_end=(t1_ts + pd.DateOffset(months=3)).strftime("%Y-%m-%d"),
            embargo_hours=24.0,
            min_test=5,
            calib_frac=0.25,
        )
    )
    assert folds
    called = {tuple(tr.tolist()) for tr, _te, emb in seen}
    assert all(emb == 24 * MS_HOUR for _tr, _te, emb in seen)
    for fold in folds:
        fit = fit_indices_for_fold(fold, calibration="none")
        assert tuple(fit.tolist()) in called
        assert_no_label_leakage(fit, fold.test_idx, start_ms, end_ms, embargo_ms=24 * MS_HOUR)

    # Platt still holds the calib tail out of the logistic and out of train_n.
    platt_out = tmp_path / "platt.json"
    assert cli_main([
        "train",
        "--events", str(path),
        "--out", str(platt_out),
        "--calibration", "platt",
        "--C", "0.002",
        "--min-test", "5",
    ]) == 0
    platt = json.loads(platt_out.read_text())
    assert platt["calibration"] == "platt"
    assert platt["train_n"] < n


def test_isotonic_artifact_roundtrip():
    rng = np.random.default_rng(2)
    X = rng.normal(size=(300, 3))
    y = (rng.random(300) < 1 / (1 + np.exp(-0.8 * X[:, 0]))).astype(int)
    m = CalibratedMetaModel(C=1.0, calibration="isotonic", feature_names=["a", "b", "c"])
    m.fit(X[:200], y[:200], X[200:250], y[200:250])
    p = m.predict_proba(X[250:])
    assert np.all((p > 0) & (p < 1))
    assert m.isotonic_x and m.isotonic_y
    m2 = CalibratedMetaModel.from_artifact(m.to_artifact())
    assert np.allclose(p, m2.predict_proba(X[250:]))


def test_shipped_candidate_artifact_matches_schema():
    path = Path(__file__).resolve().parents[1] / "breakout" / "models" / "meta_logistic.json"
    art = MetaModelArtifact.load(path)
    assert art.feature_names == META_FEATURES
    assert art.calibration == "none"
    assert art.C == pytest.approx(DEFAULT_MODEL_C)
    assert art.platt_a == pytest.approx(1.0)
    assert art.platt_b == pytest.approx(0.0)
    assert art.train_n == 2451
    assert art.setup == "confluence_trend"
    assert "ece=0.0204" in art.notes
    assert model_requires_setup(art)
    model = CalibratedMetaModel.from_artifact(art)
    p = model.predict_proba(np.asarray(art.scaler_mean, dtype=float))
    assert 0.0 < float(p[0]) < 1.0


def test_try_score_live_setup_gate_and_funding(tmp_path, monkeypatch, capsys):
    real_fetch = desk.fetch_recent_funding
    model_path = tmp_path / "meta.json"
    _fit_tiny_model(
        model_path,
        notes="setup=confluence_trend(|S|>=5, min_gap=12); C=0.002 calibration=none",
    )
    monkeypatch.setattr(desk, "META_MODEL_PATH", model_path)

    # Flat prices: er48 ~ 0, so the shared predicate is inactive on the last bar.
    n = 400
    t0 = int(datetime(2024, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    t0 = t0 - (t0 % MS_HOUR)
    t = t0 + np.arange(n) * MS_HOUR
    c = np.full(n, 40_000.0)
    h = c * 1.0001
    l = c * 0.9999
    o = c.copy()
    v = np.full(n, 100.0)
    tbv = v * 0.5
    monkeypatch.setattr(desk, "klines", lambda interval, start_ms, symbol="BTCUSDT": _bars_from(t, o, h, l, c, v, tbv))
    monkeypatch.setattr(desk, "fetch_recent_funding", lambda symbol: (None, None))
    off = desk.try_score_live("BTCUSDT", "long", entry=float(c[-1]))
    assert off is not None
    assert off["setup_active"] is False
    assert off["setup_required"] is True
    assert off["entry_allowed"] is False
    assert desk.model_entry_blocked(off) is True
    assert desk.model_entry_blocked(off, allow_off_setup=True) is False
    assert desk.model_entry_blocked(off, manual=True) is False

    # Trend truncated so the last closed bar is itself a long setup.
    tt, oo, hh, ll, cc, vv, tb = _trend_ohlcv()
    X = build_features_from_ohlcv(tt, oo, hh, ll, cc, vv, tb)
    hits = [i for i in range(len(X)) if is_confluence_trend_setup(X.iloc[i], "long")]
    assert hits
    last = hits[-1]
    sl = slice(0, last + 1)
    monkeypatch.setattr(
        desk,
        "klines",
        lambda interval, start_ms, symbol="BTCUSDT": _bars_from(
            tt[sl], oo[sl], hh[sl], ll[sl], cc[sl], vv[sl], tb[sl]
        ),
    )
    on = desk.try_score_live("BTCUSDT", "long", entry=float(cc[last]))
    assert on is not None
    assert on["setup_active"] is True
    assert on["entry_allowed"] is True
    assert desk.model_entry_blocked(on) is False

    # Funding prints change s_funding_z versus the 0.0 fallback.
    ft = tt[sl][::8]
    fr = np.full(len(ft), 0.0001)
    fr[-1] = 0.02
    seen = {}

    def _funding(symbol):
        seen["symbol"] = symbol
        return ft, fr

    monkeypatch.setattr(desk, "fetch_recent_funding", _funding)
    funded = desk.try_score_live("BTCUSDT", "long", entry=float(cc[last]))
    assert seen["symbol"] == "BTCUSDT"
    assert funded is not None
    assert funded["features"]["s_funding_z"] != pytest.approx(on["features"]["s_funding_z"])

    # Unreachable endpoint: warning + zero funding, score still returns.
    def _down(*_a, **_k):
        raise OSError("timed out")

    monkeypatch.setattr(desk.urllib.request, "urlopen", _down)
    monkeypatch.setattr(desk, "fetch_recent_funding", real_fetch)
    fallback = desk.try_score_live("ETHUSDT", "long", entry=float(cc[last]))
    err = capsys.readouterr().err
    assert fallback is not None
    assert "WARNING" in err
    assert "0.0" in err
    assert "ETHUSDT" in err
    assert fallback["features"]["s_funding"] == pytest.approx(0.0)
    assert fallback["features"]["s_funding_z"] == pytest.approx(0.0)


def test_shadow_decide_refuses_off_setup_unless_overridden(tmp_path, capsys):
    """An explicit p_win must not approve an off-setup bar for a setup-conditioned model."""
    n = 400
    t0 = 1_704_067_200_000
    t0 = t0 - (t0 % MS_HOUR)
    t = t0 + np.arange(n) * MS_HOUR
    c = np.full(n, 40_000.0)
    h = c * 1.0001
    l = c * 0.9999
    _write_ohlcv(tmp_path / "flat.csv", t, c, h, l, c, np.full(n, 100.0))
    model = Path(__file__).resolve().parents[1] / "breakout" / "models" / "meta_logistic.json"
    ticket_dir = tmp_path / "tickets"
    ticket_dir.mkdir()
    base = [
        "shadow-decide",
        "--side", "long",
        "--entry", "100000",
        "--stop", "97000",
        "--p-win", "0.6",
        "--ohlcv", str(tmp_path / "flat.csv"),
        "--model", str(model),
        "--ticket-dir", str(ticket_dir),
    ]
    rc = cli_main(base)
    out = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert out["take"] is False
    assert out["setup_active"] is False
    assert out["setup_required"] is True
    assert "setup_active is false" in out["reason"]
    assert list(ticket_dir.iterdir()) == []

    rc = cli_main(base + ["--allow-off-setup"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["take"] is True
    assert out["setup_active"] is False
    assert list(ticket_dir.iterdir()) != []


def test_off_setup_shadow_uses_swing_hold():
    s = {"shadow": []}
    rec = desk.log_off_setup_shadow(
        s,
        order_id="A1",
        symbol="BTCUSDT",
        side="long",
        entry=100_000,
        stop=97_000,
        target=106_000,
        p_win=0.4,
        features={"er48": 0.1},
        at_ms=1_700_000_000_000,
    )
    assert rec["setup_active"] is False
    assert 72 <= rec["max_hold_h"] <= 120
    assert s["shadow"][0]["why"].startswith("setup_active is false")


def test_open_position_default_hold_stays_in_swing_band():
    s = {
        "start_equity": 10_000.0,
        "equity": 10_000.0,
        "risk_pct": 1.0,
        "orders": [],
        "positions": [],
        "closed": [],
        "shadow": [],
    }
    o = {
        "id": "HOLD1",
        "symbol": "BTCUSDT",
        "book": "swing",
        "side": "long",
        "stop": 97_000.0,
        "target_r": 2.0,
        "p_win": 0.55,
        "risk_pct": 1.0,
        "manage": "fixed",
        "note": "hold band",
    }
    events = []
    at = int(datetime(2026, 6, 1, 12, tzinfo=timezone.utc).timestamp() * 1000)
    desk.open_position(s, o, 100_000.0, at, events, prices={"BTCUSDT": 100_000.0})
    assert s["positions"], events
    hold = float(s["positions"][0]["max_hold_h"])
    assert 72 <= hold <= 120
    assert hold == pytest.approx(BreakoutTurboConfig().default_max_hold_h)
