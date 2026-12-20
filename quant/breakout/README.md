# Breakout Turbo quant framework

Hard, mistake-resistant stack for **Breakout Prop Turbo 1-Step** accounts only.

## Modules

| Path | Role |
|---|---|
| `config.py` | Turbo rules (+9% / 3% static / 3% daily @ 00:30 UTC), fees, leverage caps |
| `costs.py` | 0.04%/side, swap, slippage → R-net / expectancy |
| `risk.py` | `PropRiskEngine` — pre-trade assertions (room, circuit breaker, correlation, pass halt) |
| `data.py` | Time-covered windows, gap block, HTF closed-candle align |
| `features.py` | Leak-free continuous features (vote-% retired as probability) |
| `setups.py` | Shared causal `confluence_trend` setup filter (build-events and live score) |
| `labels.py` | Triple-barrier, **stop-first**; `y=1` iff TP before stop **and** before vertical barrier (timeouts → `y=0`) |
| `cv.py` | Purged & embargoed walk-forward splits |
| `model.py` | L2 logistic (default `C=0.002`, `calibration=none`); optional Platt / isotonic. Brier / ECE on OOS only |
| `decide.py` | `p_win` + `E[R_net] > min_edge` gate + shadow log |
| `execution.py` | Paper / ticket adapters (no UI scraping; Breakout has no official API) |
| `cli.py` | `build-events`, `train`, `score`, `risk-demo`, `dry-run`, `shadow-decide` |
| `liquidation_context.py` | Read-only Phase 1 liquidation / positioning snapshotter; writes `data/liq_snapshots.jsonl`; does not touch the trade gate or paper ledger |

## Label / score convention

Binary meta label **`y = 1` strictly iff the take-profit barrier is hit before the stop and before the vertical (time) barrier**. Stop-outs **and timeouts** are `y = 0`. That makes calibrated `p_win = P(hit TP)`, so `E[R] = p*(rr-c)-(1-p)*(1+c)` never overstates edge by treating timeouts as partial wins. Meta-gated paper/live trades default to `manage=fixed` so executed payoffs match these barriers.

## Commands

```bash
cd quant
python3 -m breakout.cli risk-demo
python3 -m breakout.cli dry-run
python3 -m breakout.cli build-events --ohlcv path/to/1h.csv --out events.parquet
# defaults: --setup confluence_trend --min-gap 12 --stop-mult 2 --rr 2 --horizon 72
# ablation: --setup stride --stride 12
python3 -m breakout.cli train --events events.parquet --out breakout/models/meta_logistic.json
# defaults: --C 0.002 --calibration none (platt and isotonic remain available)
python3 -m breakout.cli score --ohlcv path/to/1h.csv --side long --model breakout/models/meta_logistic.json
python3 -m breakout.cli shadow-decide --side long --entry 100000 --stop 98500 --p-win 0.48
python3 -m breakout.liquidation_context --snapshot

# Paper desk (Breakout Turbo parity; scores from BREAKOUT_META_MODEL when --p-win omitted)
python3 paper_desk.py
python3 paper_desk.py add --id SW1 --side short --trigger market --stop 101500 --target-r 2 --p-win 0.48 --note "B20"
# $25k challenge: start_equity in state.json must be 25000 — PropRiskEngine is built per-account

# Tests
cd .. && python3 -m pytest
```

## Connecting a live Breakout Turbo login

1. **Shadow-first**: run shadow/paper until live Brier skill vs base rate is ≥ 0 and avg R ≥ +0.05 on the meta-gated book.
2. Emit tickets via `ExecMode.TICKET` / `TicketFileAdapter` for Breakout Terminal entry — there is **no official API**.
3. Get Breakout's **written confirmation** that Terminal automation is allowed under current terms before connecting any live account.
4. Never feed third-party/social signals into `--external-signal` / live path.
5. Set `PAPER_STATE` to a dedicated state file per challenge account size ($10k / $25k).
