# BTC Perp Desk — Breakout Turbo Framework

A local BTCUSDT-perpetual trading workstation upgraded into a **Breakout Prop Turbo 1-Step**
quant framework: calibrated meta-labeling, hard prop-firm risk invariants, and paper/sim
parity with Breakout's rules. Paper money by default. Live Breakout execution is a structured
Terminal ticket / adapter hook (Breakout has no official trading API).

| Folder | What it is | Start |
|---|---|---|
| `quant/breakout_turbo/` | **Breakout Turbo core**: rules, risk engine, features, labels, purged CV, calibrated meta-model, gate, execution | `python -m breakout_turbo rules --balance 10000` |
| `quant/` | Paper desk (`paper_desk.py`), journal, backtests, research log | `python3 quant/paper_desk.py` |
| `quant/tests/` | Pytest suite (lookahead, purged CV, risk invariants, calibration, e2e) | `pytest quant/tests -q` |
| `dashboard/` | Live chart, order flow, news | `dashboard/start.command` → http://127.0.0.1:8787 |
| `orb/`, `launcher/`, root `*.py` | Legacy / unrelated tools (ORB, pump.fun, Stake verifiers) | see their READMEs |

## Breakout Turbo hard rules (encoded)

- Pass at **+9%** of starting balance → halt new risk
- **Static** max drawdown **3%** from start (floor never trails up)
- **Daily** loss **3%** from equity at **00:30 UTC** (Breakout reset)
- Fees **0.04%/side** (0.08% RT) + **0.033%** daily swap + slippage buffer
- Leverage caps: BTC 10x, majors 5x, mid/HYPE 3x, small 2x — size from stop risk
- Fractional risk **0.75%–1.0%** of start; scalps quarantined; no social-signal copy

## Quick commands

```bash
# Show Turbo rules for a $25k account
cd quant && python -m breakout_turbo rules --balance 25000

# Dry-run a candidate (risk + EV gate, no fill)
python -m breakout_turbo dry-run --side short --entry 95000 --stop 96500 \
  --target-r 2 --p-win 0.44 --balance 10000

# Emit a Breakout Terminal trade ticket if the gate passes
python -m breakout_turbo ticket --side short --entry 95000 --stop 96500 \
  --p-win 0.44 --outbox ./breakout_turbo/tickets

# Train calibrated meta-model on a prepared events table (purged walk-forward)
python -m breakout_turbo train --events path/to/events.parquet \
  --out breakout_turbo/artifacts/meta_model.json

# Paper desk (uses PropFirmRiskEngine; FULL_PORT off; scalps quarantined)
python3 paper_desk.py
python3 paper_desk.py add --id T1 --side short --trigger market --stop 96500 \
  --target-r 2 --p-win 0.44 --note "meta-gated"

# Tests
pytest tests -q
```

## Data sources
Binance USDⓈ-M futures via `fapi.py` (public archive + OKX fallback where geo-blocked).
No API keys required for the desk. Breakout login credentials are **not** stored here —
connect a challenge account only after paper/shadow verification.

## Connecting a Breakout Turbo account (operational caveats)

1. Run the pytest suite and a multi-week shadow/paper period first.
2. Confirm Breakout's current terms (automation allowed; no official API; no copying
   third-party ideas; get written confirmation before any UI automation).
3. Use `breakout_turbo ticket` (or an approved adapter) — do not scrape the Terminal.
4. Keep risk engine invariants outside the model; never override floors manually.
