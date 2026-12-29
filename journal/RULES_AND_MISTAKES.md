# Trading Desk Rules & Mistake Playbook

Keep trading simple. Check these **4 core rules** before opening a trade — do not invent extra filters that choke the desk.

> **Account #1 Record (Blown / Retired, 2026-12-27 14:28 IST):** Account #1 started at `$10,000.00` and ended at **`$9,739.48`** (`-$260.52`, `$39.48` above the `$9,700` floor — `flow_liq` `0W/5L -$278.24`, `quant_strict` `1W/0L +$17.72`). Treated as blown because early `flow_liq` mistakes burned the drawdown buffer and over-filtering then stalled the account flat for 2 days. Now running **Paper Account #2** from `$10,000.00`.

---

## The 4 Core Rules

### 1. Put Stops Outside Liquidation Clusters — Use Limit Orders Instead of Skipping
- **Why:** Account #1 lost on `BTC` short (`-$56.93`) because the stop sat `$50` inside a `$4.27M` short cluster, and market entries gave up `0.6%–1.0%` vs retests.
- **Rule:** Put the stop strictly beyond the nearest opposing GTE liquidation cluster (small buffer past the cluster). Target at least `1.5R`. If market price gives `< 1.5R` or price already moved away from structure/EMA20, **place a resting limit order** (`pending_limit_orders`, 12h expiry) at the retest/cluster edge instead of chasing or skipping. Weekends are fine to trade.

### 2. Don't Fade Broad Squeezes or Hold Weekend-Closed TradFi
- **Why:** Account #1 lost on `SOL` short (`-$56.71`) fading a broad BTC/ETH squeeze, and on `GOLD` short (`-$82.54`) paying 3 days of weekend swap into a Sunday COMEX gap.
- **Rule:** Don't short an alt while BTC and ETH are actively squeezing higher, and don't open or hold weekend-closed TradFi/commodity perps (like `XAUUSDT`) across Friday 21:00 UTC – Sunday 23:00 UTC.

### 3. Protect the `$9,700` Static Floor
- **Why:** Stack-sizing two trades near the floor risks an instant breach.
- **Rule:** Normal risk is `$50–$75` (`0.5%–0.75%`) per trade, max **2 open positions**. Total open risk (stops + fees + est. swap) never exceeds `65%` of remaining room above `$9,700` (or the daily floor, whichever is tighter). If floor room drops below `$150`, drop to 1 position and `$25–$35` risk; if below `$60`, cap all-in risk at `<= 50%` of remaining room.

### 4. Cut Dead `flow_liq` Theses
- **Why:** Account #1 held `SOL` short and `BTC` long passively to full `-1R` after both Fomo flow and liquidation skew flipped against them.
- **Rule:** On each 2h check, if **both** the Fomo anchor exits/flips and liquidation asymmetry flips against an underwater `flow_liq` position, cut it or tighten the stop to structure.

---

## Sleeve Setup (Paper Account #2) — updated 2026-12-29 14:20 IST
- **`quant_strict` (the only sleeve that risks account money):** Take any `confluence_trend` signal with **`E[R_net] > 0.00`** across Breakout-listed perps. This is the backtested 1h swing framework (meta-logistic model, 2x ATR stop, 2R target, 72h horizon) and produced the only win so far (+$17.72 BTC long, Dec 24).
- **`flow_liq` → SHADOW ONLY (demoted 2026-12-29):** Fomo flow + liquidation-cluster setups went **0W / 7L** across Accounts #1 and #2 (`-$346.72` combined) and never passed the Phase 2 backtest. No new `flow_liq` trades with account money. Already-open BTC short `L002` and ZEC long `L004` run to SL / TP / Rule 4. New setups that meet the old 2-of-3 rule are logged with $0 account risk to `data/shadow_flow_liq.jsonl` and marked hypothetically (entry, SL, TP, result in R).
- **Re-promotion bar:** consider putting `flow_liq` back on the account only after **at least 15 closed shadow trades with positive net expectancy after fees** (sum of R > 0 and win rate consistent with the R:R). Until then the account may sit flat; flat is better than bleeding on an unproven edge.

---

## Live Stats — Paper Account #2 (as of 2026-12-29 22:25 IST)
- **`quant_strict`:** 0W / 0L | `$0.00` realized | 0 open
- **`flow_liq`:** 1W / 2L | `+$5.75` realized | 1 open (BTC short @ `$48,450`) | 0 pending limits | ZEC long L004 hit TP `$888` (+$74.23, +1.49R) 2026-12-29 21:45 IST
- **`flow_liq` shadow:** 0 closed | 0 open
- **Paper Account #2:** Balance `$10,004.59` | Equity `$10,019.45` | Static floor room `$319.45`
- **Archived Account #1 (Blown/Retired):** Ended `$9,739.48` (`-$260.52`; `quant_strict` 1W/0L `+$17.72`, `flow_liq` 0W/5L `-$278.24`)
