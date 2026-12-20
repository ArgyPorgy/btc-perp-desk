# Phase 2 — synthetic liquidation-map backtest (btc-perp-desk)

Data: Binance data.binance.vision daily `metrics` (5-min OI, top-trader/global L/S, taker ratio).
BTCUSDT 2020-09-01 → 2026-12-17 (2,299 days); ETHUSDT 2021-12-01 → 2026-12-17 (1,843 days). Cached in data/binance_metrics/.
Metrics create_time verified as the snapshot instant (OI value/OI matches the 1h open at that stamp).

Events: confluence_trend rebuilt exactly (min_gap 12, 2×ATR stop, 2R, 72h, stop-first); label parity vs framework = 2e-16.
Baseline model: L2 logistic C=0.002, calibration none, purged quarterly WF (24h embargo), trained on full prior history.
Gate cost: expected cost at 120h hold (5 swap nights), fee+slip 0.06%/side. Realized R uses actual holding nights.
Common OOS window: 1,921 confluence events (BTC from 2021-01-02, ETH from 2021-12-08) → 2026-12-15.

Leakage test: PASSED (4 cut points per symbol; features and map snapshots at <= t identical after perturbing all future bars/metrics; controls confirm future changed and mutating t changes t).

See comparison_table.csv, summary.json, robustness_posthoc.json.

Verdict: nothing earned promotion to a Phase 3 gate change.
- V2 limit-at-cluster is the only variant with a positive paired difference (+9.4R total at gate>0, t=1.39; +1.7R at gate>0.05, t=0.40), driven mostly by 2021 and by ~28 gated limit signals. Not significant → shadow/log only.
- V1 stop-past-cluster: worse (its retrained barrier model selects fewer, weaker trades); exit-only diagnostic neutral.
- V3 asymmetry filter: no benefit; skipped trades were winners at gate>0; terciles run opposite to the hypothesis.
- V4 post-sweep (significant sweep >=10% of side mass within 6 bars): only 2 gated trades — untestable. Looser post-hoc definitions lean positive but are not pre-registered.
- Model+liq features: Brier skill 0.31% → 0.26% (no improvement).
