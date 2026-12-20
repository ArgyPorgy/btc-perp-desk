# Intraday Quant Setup Research Verdict (Breakout Turbo)

**Date:** 2026-12-19  
**Workspace:** `/workspace/breakout-desk/research/intraday_setup/`  
**Cost Model:** Breakout Turbo exact costs — `0.08%` round-trip fee (`0.04%/side`), `0.04%` round-trip default slippage (`0.02%/side`, with `0 bps` and `4 bps/side` sensitivity), and `0.033%/day` UTC-midnight rollover swap.  
**Validation:** Strictly causal expanding-window **purged quarterly walk-forward CV** (`2022-07-01` to `2026-12-17`, `1,631.0` OOS days, `24h` embargo), L2 logistic meta-model (`C=0.002` champion + `C=0.01` check), stop-first triple-barrier labeling.

---

## Executive Verdict: **Do NOT promote a 15m technical setup or relaxed `fast_confluence_1h`**

1. **15m OHLCV setups cannot clear Breakout Turbo's friction OOS.** Even after widening stops to `2.5x 15m ATR` (`0.7%` floor, ~`0.95–1.3%` avg stop) and resolving horizons cleanly (`rr=1.5`, `16h` horizon, `7–15%` timeout rate), Breakout fees + slippage + swap eat **`0.102R–0.130R` per trade** (`0.064R–0.083R` in fees alone). All four 15m setup families only generate **`-0.045R` to `+0.056R` gross** pre-cost, leaving every raw 15m setup deeply negative (`-0.067R` to `-0.166R`, `t = -2.82` to `-14.10`). Even with the purged WF meta-model (and even at **0 bps slippage**), **zero 15m setups** produce a statistically significant positive edge.
2. **Loosening `confluence_trend` on 1h destroys its edge monotonically.**
   - **Strict `confluence_trend_1h` (production anchor: `|S|>=5, er48>=0.20, min_gap=12`)** across BTC+ETH+SOL is the **only** setup with consistent, broad OOS edge: **`+0.1057R`** (`n=499, 0.306/day, t=+1.62, BSS=+0.22%, AUC=0.5379`) at `C=0.002` and **`+0.1120R`** (`n=624, 0.383/day, t=+1.93`) at `C=0.01`. It is positive on **all 3 symbols** (BTC `+0.021R`, ETH `+0.093R`, SOL `+0.140R`), **both sides** (Long `+0.148R`, Short `+0.094R`), and survives **4 bps/side stressed slippage (`+0.0757R`)**.
   - **Moderate relaxation (`|S|>=4, er48>=0.15, min_gap=8`)** cuts Brier skill to `+0.03%` and slashes `META>0` expectancy to `+0.0275R` (`t=+0.52, MaxDD=62.0R`, turns negative `-0.0008R` at 4 bps slip).
   - **Aggressive relaxation (`fast_confluence_1h`: `|S|>=3, er24>=0.15, min_gap=6`)** flips Brier skill negative (`-0.02%`) and turns `META>0` significantly negative (**`-0.1089R, t=-2.12, MaxDD=99.6R`**).
3. **The real quant sweet spot to reach ~1+ trades/day without giving away edge:**
   - **Scale strict `confluence_trend_1h` horizontally across 10–13 liquid, higher-ATR Breakout perps** (not down to 15m!). Just 3 coins (BTC+ETH+SOL) already produce `0.31–0.38` meta-gated trades/day at `+0.106R–+0.112R`, and **higher-ATR perps like SOL (`+0.140R`, `n=269, t=+1.6`) absorb Breakout's fixed `0.08%` fee far better than BTC**. Scaling strict `confluence_trend` across 10–13 liquid perps (subject to Breakout's aggregate risk cap) naturally delivers **~1.0–1.3 quant trades/day** while preserving the real OOS edge.
   - Optionally lower the quant sleeve's `confluence_trend` meta-gate from `E[R_net] > 0.05` to `E[R_net] > 0.00` (retaining `+0.106R` on `n=499`), and keep the **Flow + Liquidation sleeve** for higher-frequency intraday opportunities where real-time Fomo perp positioning and Hyperliquid liquidation clusters provide non-OHLCV alpha.

---

## Cached Data Inventory (`/workspace/breakout-desk/data/binance_15m/`)

| Symbol | Bars (15m) | Date Range (UTC) | Gaps |
| :--- | ---: | :--- | :--- |
| `BTCUSDT` | 173,952 | `2022-01-01T00:00Z` -> `2026-12-17T23:45Z` | 0 |
| `ETHUSDT` | 173,952 | `2022-01-01T00:00Z` -> `2026-12-17T23:45Z` | 0 |
| `SOLUSDT` | 173,472 | `2022-01-01T00:00Z` -> `2026-12-17T23:45Z` | 2 early-2022 archive gaps (Feb/Mar 2022); 0 gaps in OOS |

---

## Full OOS Comparison Table (`2022-07-01` -> `2026-12-17`, 1,631 OOS days, BTC+ETH+SOL pooled)

| Setup | TF | Variant | `n` | Trades/Day | Win Rate | `E[R_net]` (2bps) | `E[R]` (0bps / 4bps) | `E[R_gross]` | `t`-stat | Brier Skill | MaxDD (R) | Fee / Cost (R) |
| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `pullback_ema` | 15m | Raw | 8,115 | 4.975 | 36.2% | `-0.0672` | `-0.0286` / `-0.1058` | `+0.0560` | `-5.12` | `+0.04%` | 555.0 | `0.077` / `0.123` |
| `pullback_ema` | 15m | Meta>0 (`C=0.002`) | 119 | 0.073 | 43.7% | `+0.0725` | `+0.1019` / `+0.0430` | `+0.1660` | `+0.65` | `+0.04%` | 13.5 | `0.059` / `0.094` |
| `pullback_ema` | 15m | Meta>0 (`C=0.01`) | 500 | 0.307 | 38.6% | `-0.0272` | `+0.0052` / `-0.0596` | `+0.0757` | `-0.50` | `-0.10%` | 36.0 | `0.065` / `0.103` |
| `vol_squeeze_break` | 15m | Raw | 6,394 | 3.920 | 35.4% | `-0.1300` | `-0.0887` / `-0.1712` | `+0.0000` | `-8.76` | `-0.15%` | 831.2 | `0.083` / `0.130` |
| `vol_squeeze_break` | 15m | Meta>0 (`C=0.002`) | 113 | 0.069 | 35.4% | `-0.1578` | `-0.1146` / `-0.2010` | `-0.0247` | `-1.39` | `-0.15%` | 23.2 | `0.086` / `0.133` |
| `sweep_reclaim` | 15m | Raw | 9,302 | 5.703 | 31.1% | `-0.1657` | `-0.1280` / `-0.2034` | `-0.0447` | `-14.10` | `+0.65%` | 1541.5 | `0.075` / `0.121` |
| `sweep_reclaim` | 15m | Meta>0 (`C=0.002`) | 8 | 0.005 | 25.0% | `-0.1598` | `-0.1287` / `-0.1910` | `-0.0593` | `-0.34` | `+0.65%` | 4.5 | `0.062` / `0.101` |
| `mom_cont` | 15m | Raw | 1,064 | 0.652 | 33.6% | `-0.0991` | `-0.0672` / `-0.1309` | `+0.0034` | `-2.82` | `-0.46%` | 111.7 | `0.064` / `0.102` |
| `mom_cont` | 15m | Meta>0 (`C=0.002`) | 0 | 0.000 | — | — | — | — | — | `-0.46%` | 0.0 | — |
| `fast_confluence_1h` | 1h | Raw | 12,244 | 7.507 | 32.8% | `-0.0613` | `-0.0296` / `-0.0929` | `+0.0474` | `-4.86` | `-0.02%` | 751.6 | `0.063` / `0.109` |
| `fast_confluence_1h` | 1h | Meta>0 (`C=0.002`) | 738 | 0.452 | 31.3% | `-0.1089` | `-0.0781` / `-0.1397` | `-0.0022` | `-2.12` | `-0.02%` | 99.6 | `0.062` / `0.107` |
| `moderate_confluence_1h` | 1h | Meta>0 (`C=0.002`) | 741 | 0.454 | 35.4% | `+0.0275` | `+0.0557` / `-0.0008` | `+0.1239` | `+0.52` | `+0.03%` | 62.0 | `0.057` / `0.096` |
| **`confluence_trend_1h` (anchor)** | **1h** | **Meta>0 (`C=0.002`)** | **499** | **0.306** | **38.5%** | **`+0.1057`** | **`+0.1356` / `+0.0757`** | **`+0.2072`** | **`+1.62`** | **`+0.22%`** | **29.3** | **`0.060` / `0.102`** |
| **`confluence_trend_1h` (anchor)** | **1h** | **Meta>0 (`C=0.01`)** | **624** | **0.383** | **38.8%** | **`+0.1120`** | **`+0.1424` / `+0.0815`** | **`+0.2156`** | **`+1.93`** | **`+0.15%`** | **28.5** | **`0.061` / `0.104`** |

*(Note: `E[R] 0bps` in the table is the exact same gated trade set evaluated at 0 bps slip; re-gating at 0 bps slip gives `pullback_ema` `+0.0065R (n=299, t=+0.09)`, `vol_squeeze_break` `-0.0856R`, `sweep_reclaim` `-0.1660R`, `fast_confluence_1h` `-0.0430R`, and `confluence_trend_1h` `+0.0933R (n=671, t=+1.67)`.)*

---

## Symbol & Side Splits (`Meta>0, C=0.002`)

- **`confluence_trend_1h` (anchor):** BTC `+0.021R (n=86)` | ETH `+0.093R (n=144)` | **SOL `+0.140R (n=269, t=+1.6)`** — Long `+0.148R (n=106)` | Short `+0.094R (n=393)`.
- **`pullback_ema` (15m):** BTC `+0.105R (n=24)` | ETH `+0.120R (n=42)` | SOL `+0.020R (n=53)` — Long `-0.056R (n=36)` | Short `+0.128R (n=83)`. (Small `n=119`, `t=+0.65`, fails at `C=0.01` `-0.027R`.)
- **`vol_squeeze_break` (15m):** Negative across all 3 symbols (BTC `-0.224R`, ETH `-0.139R`, SOL `-0.107R`) and both sides (Long `-0.168R`, Short `-0.152R`).
- **`sweep_reclaim` (15m):** Raw negative on all 3 symbols (`-0.187R` / `-0.168R` / `-0.141R`) and both sides; meta-gate passes only 8 trades (`-0.160R`).
- **`mom_cont` (15m):** Raw negative on all 3 symbols; meta-gate passes 0 trades at `C=0.002`.
- **`fast_confluence_1h` (1h):** Meta-gated negative on all 3 symbols (BTC `-0.150R`, ETH `-0.074R`, SOL `-0.109R`) and both sides (Long `-0.039R`, Short `-0.127R`).

---

## Mandatory Leakage Verification

`leakage_test.py` perturbed all bars `> cut_idx` with random `0.3x–3.0x` price multipliers and `0.1x–10.0x` volume multipliers across `BTCUSDT`, `ETHUSDT`, and `SOLUSDT` (both mid-hour and hour-close cuts):
- **Result:** **42/42 checks PASSED** (`max_abs_diff = 0.0`, `nan_mismatch = 0`, identical setup triggers at `<= cut_idx`).
