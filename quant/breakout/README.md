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
| `labels.py` | Triple-barrier, **stop-first** on ambiguous candles |
| `cv.py` | Purged & embargoed walk-forward splits |
| `model.py` | L2 logistic + Platt calibration, Brier / ECE |
| `decide.py` | `p_win` + `E[R_net] > min_edge` gate + shadow log |
| `execution.py` | Paper / ticket adapters (no UI scraping; Breakout has no official API) |
| `cli.py` | `risk-demo`, `dry-run`, `train`, `shadow-decide` |

## Commands

```bash
cd quant
python3 -m breakout.cli risk-demo
python3 -m breakout.cli dry-run
python3 -m breakout.cli shadow-decide --side long --entry 100000 --stop 98500 --p-win 0.48
python3 -m breakout.cli train --events /path/to/events.csv --out breakout/models/meta_logistic.json

# Paper desk (Breakout Turbo parity)
python3 paper_desk.py
python3 paper_desk.py add --id SW1 --side short --trigger market --stop 101500 --target-r 2 --p-win 0.48 --note "B20"

# Tests
cd .. && python3 -m pytest
```

## Connecting a live Breakout Turbo login

1. Run shadow/paper until live Brier skill vs base rate is ≥ 0 and avg R ≥ +0.05 on the meta-gated book.
2. Emit tickets via `ExecMode.TICKET` / `TicketFileAdapter` for Breakout Terminal entry — there is **no official API**.
3. Confirm with Breakout support that your automation approach is allowed under current terms.
4. Never feed third-party/social signals into `--external-signal` / live path.
5. Set `PAPER_STATE` to a dedicated state file per challenge account size.
