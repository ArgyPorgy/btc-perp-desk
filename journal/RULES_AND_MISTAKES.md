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

### 4. Cut Dead Theses
- **Why:** Account #1 held `SOL` short and `BTC` long passively to full `-1R` after the liquidation skew flipped against them.
- **Rule:** On each 2h check, if an underwater trade's liquidation asymmetry flips against it **or** the 15m/1h structure it relied on breaks, cut it or tighten the stop to structure. Fomo exits alone are never a reason to cut.

---

## Sleeve Setup (Paper Account #2) — updated 2026-12-29 23:05 IST
- **`quant_strict`:** Take any `confluence_trend` signal with **`E[R_net] > 0.00`** across Breakout-listed perps (backtested 1h swing model: 2x ATR stop, 2R target, 72h horizon).
- **`liq_map` (replaces `flow_liq`):** The liquidation map is the main signal. Enter (market, or resting limit at the retest if market gives `< 1.5R`) when **both** hold: (a) clear GTE/HL liquidation asymmetry toward the trade direction with a sizable cluster as the target magnet, and (b) 15m/1h structure agrees (trend/EMA side, not fighting a broad BTC/ETH squeeze). Stop beyond the nearest opposing cluster, `>= 1.5R`.
- **Keep `liq_map` trades close to market (Dec 31, 2026):** Target the nearest sizable liquidation cluster. Enter at market whenever that gives at least `1.5R`; otherwise place the limit at the retest level closest to current price that still gives `1.5R`. New `liq_map` limits expire after **6 hours**. Three distant limits missed their moves (M001, M002, M005), and other limits filled during broad reversals (SOL M004, ZEC M007).
- **Fomo is a minor confirmation only:** followed traders positioned the same way add a little confidence; their absence, entries or exits never decide a trade. Never copy Fomo trades.
- **Probation risk:** `$25–$35` per `liq_map` trade until it has 15 closed trades with positive net R (the Phase 2 backtest never validated liquidation rules); then normal `$50–$75`. The old `flow_liq` record (1W/7L across both accounts) and shadow-only experiment are closed; open BTC short `L002` finishes under the new Rule 4.

---

## Live Stats — Paper Account #2 (as of 2027-01-02 04:15 IST)
- **`quant_strict`:** 0W / 0L | `$0.00` realized | 0 open
- **`flow_liq` (retired):** 1W / 2L / 1 scratch | `+1.51` realized | 0 open
- **`liq_map`:** 5 closed (1W / 4L) | `7.36` realized | sum net R `0.235` | 0 open | 2 pending (BTC short M011 @ 48150, SOL short M012 @ 59.38, expire 2027-01-02 10:15 IST) — BTC short M010 hit TP 47700 on 2027-01-02 02:45 IST (+43.94, +1.47R)
- **Paper Account #2:** Balance `$10007.71` | Equity `$10007.71` | Static floor room `$307.71` (realized)
- **Archived Account #1 (Blown/Retired):** Ended `$9,739.48` (`-$260.52`; `quant_strict` 1W/0L `+$17.72`, `flow_liq` 0W/5L `-$278.24`)
