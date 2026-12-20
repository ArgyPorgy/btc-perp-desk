# BTC Perp Desk

A local BTCUSDT-perpetual trading workstation: a live dashboard with a news terminal, a paper-trading desk with an
auditable journal, and the quant research behind every rule. The active prop path is **Breakout Turbo 1-Step only**
(`quant/breakout/`). Paper / ticket mode by default — nothing here places Breakout orders automatically (no official API).

| Folder | What it is | Start |
|---|---|---|
| `quant/breakout/` | Breakout Turbo risk engine, leak-free features, triple-barrier labels, purged CV, calibrated meta-model, decision gate, read-only liquidation snapshotter | `python3 -m breakout.cli dry-run` (from `quant/`) |
| `quant/` | Paper desk (`paper_desk.py`), journal (`paper/journal.md`), backtests, research log | `python3 quant/paper_desk.py` |
| `journal/` | Flow+liquidation paper-desk journal and pre-trade mistake playbook | read `journal/RULES_AND_MISTAKES.md` before a `flow_liq` entry |
| `data/paper_trades.jsonl` | Append-only paper trade log for the 10k `flow_liq` book | — |
| `research/` | Phase 2 liquidation-map backtest and intraday setup verdicts | `research/liq_backtest/VERDICT.md`, `research/intraday_setup/VERDICT.md` |
| `dashboard/` | Live chart, order flow, footprint, heatmap, options gamma, scorecard, news + economic calendar | double-click `dashboard/start.command` → http://127.0.0.1:8787 |
| `orb/` | Earlier strategy backtests (ORB, averaging down, SMC) | `python3 orb/run_all.py` |
| `launcher/` | Tweet → pump.fun token deployer with hard guardrails (dry-run by default) | see `launcher/README.md` |
| root `*.py` | Stake Mines / Crash provably-fair verifiers and simulations | `python3 verifier.py` |

## Breakout Turbo (active)

- Profit target **+9%**; static floor **3%** from start (never trails); daily loss **3%** of equity at **00:30 UTC**.
- Costs: **0.04%/side**, **0.033%** daily swap, configurable slippage in sizing/expectancy.
- Fractional risk **0.75%–1.0%** of starting balance (full-port disabled). Scalps quarantined. No social-signal copying.
- Gate: calibrated `p_win` (L2 logistic + Platt) and `E[R_net] > 0.05R` after fees — not Rule-23 vote-%.

```bash
pip install pytest scikit-learn pandas numpy
python3 -m pytest
cd quant && python3 -m breakout.cli risk-demo && python3 -m breakout.cli dry-run
```

See `quant/breakout/README.md` and `quant/paper/lessons.md`.

## Data sources and keys
The dashboard and the desk need **no API keys**: Binance USDⓈ-M futures (BTC, ETH, HYPE), Nasdaq candles for HOOD from Yahoo Finance and Deribit public market data, plus public RSS
feeds and the ForexFactory calendar for news. The launcher is the only part that uses keys; they go in `launcher/.env`
(template: `launcher/.env.example`), which git ignores.

Where `fapi.binance.com` is geo-blocked (HTTP 451, e.g. the cloud box the scheduled runs use), `quant/fapi.py`
serves the same endpoints locally from Binance's public archive (data.binance.vision, complete days) plus OKX's USDT
perp (today, live price, funding, open interest). The tools switch to it automatically; on a normal machine nothing changes.

Large caches (candles, crash history, news) aren't in the repo; the scripts rebuild them on first run.

## Automation
A Claude scheduled task (`BTC desk 4h run`) runs the desk 5 minutes after every 4h close: it reads the chart and news, manages the
paper book, and writes `quant/paper/journal.md`. `.claude/settings.json` holds the narrow permissions it needs.
Live Breakout execution must stay on desk-tested rules + the calibrated meta-model via paper/tickets — not third-party signals.
