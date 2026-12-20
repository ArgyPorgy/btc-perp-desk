# BTC Perp Desk — Breakout Turbo Framework

A local BTCUSDT-perpetual trading workstation: live dashboard, paper desk with an auditable journal, and quant research.
The active prop path is **Breakout Prop Turbo 1-Step only** (`quant/breakout/`). Paper / ticket mode by default —
nothing here places Breakout orders automatically (Breakout has no official trading API).

| Folder | What it is | Start |
|---|---|---|
| `quant/breakout/` | Breakout Turbo risk engine, leak-free features, triple-barrier labels, purged CV, calibrated meta-model, decision gate, Terminal ticket adapter, read-only liquidation snapshotter | `cd quant && python3 -m breakout.cli dry-run` |
| `quant/` | Paper desk (`paper_desk.py`), journal (`paper/journal.md`), backtests, research log | `python3 quant/paper_desk.py` |
| `quant/tests/` | Pytest suite (lookahead, purged CV, risk invariants, audit regressions, e2e) | `cd quant && python3 -m pytest -q` |
| `journal/` | Flow+liquidation paper-desk journal and pre-trade mistake playbook | read `journal/RULES_AND_MISTAKES.md` before a `flow_liq` entry |
| `data/paper_trades.jsonl` | Append-only paper trade log for the 10k `flow_liq` book | — |
| `research/` | Phase 2 liquidation-map backtest and intraday setup verdicts | `research/liq_backtest/VERDICT.md`, `research/intraday_setup/VERDICT.md` |
| `dashboard/` | Live chart, order flow, footprint, heatmap, options gamma, scorecard, news + economic calendar | `dashboard/start.command` → http://127.0.0.1:8787 |
| `orb/` | Earlier strategy backtests (ORB, averaging down, SMC) | `python3 orb/run_all.py` |
| `launcher/` | Tweet → pump.fun token deployer with hard guardrails (dry-run by default) | see `launcher/README.md` |
| root `*.py` | Stake Mines / Crash provably-fair verifiers and simulations | `python3 verifier.py` |

## Breakout Turbo hard rules (encoded)

- Pass at **+9%** of starting balance → halt new risk
- **Static** max drawdown **3%** from start (floor never trails up)
- **Daily** loss **3%** from equity at **00:30 UTC** (Breakout reset)
- Fees **0.04%/side** (0.08% RT) + **0.033%** daily swap + slippage buffer
- Leverage caps: BTC 10x, majors 5x, mid/HYPE 3x, small 2x — size from stop risk
- Fractional risk **0.75%–1.0%** of start; scalps quarantined; no social-signal copy
- Gate: calibrated `p_win` (L2 logistic + Platt) and `E[R_net] > 0.05R` after fees — not Rule-23 vote-%

## Quick commands

```bash
pip install -r quant/requirements-breakout.txt
cd quant
python3 -m breakout.cli risk-demo
python3 -m breakout.cli dry-run
python3 -m breakout.cli ticket --help   # Terminal ticket outbox (no UI scrape)
python3 -m pytest -q
python3 paper_desk.py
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

## Connecting a Breakout Turbo account (operational caveats)

1. Run the pytest suite and a multi-week shadow/paper period first.
2. Confirm Breakout's current terms (automation allowed; no official API; no copying third-party ideas;
   get written confirmation before any UI automation).
3. Use `breakout.cli ticket` / paper tickets — do not scrape the Terminal.
4. Retrain the meta-model on real Binance archive events before trusting live `p_win`.
5. Keep risk engine invariants outside the model; never override floors manually.

## Automation
A Claude scheduled task (`BTC desk 4h run`) runs the desk 5 minutes after every 4h close: it reads the chart and news, manages the
paper book, and writes `quant/paper/journal.md`. `.claude/settings.json` holds the narrow permissions it needs.
Live Breakout execution must stay on desk-tested rules + the calibrated meta-model via paper/tickets — not third-party signals.
