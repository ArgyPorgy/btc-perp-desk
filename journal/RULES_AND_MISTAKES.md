# Trading Desk Rules & Mistake Playbook

**Mandatory pre-trade gate for `flow_liq` (and desk risk management):** Every candidate trade MUST be checked against every active rule below before opening. If a setup violates any rule, **skip the trade** and log the rule that blocked it. Update this file whenever a closed trade reveals a new failure mode or refines an existing rule.

---

## Active Hard Rules (Derived from Live Paper Losses)

### Rule 1 — Stop Placement: Never Place a Stop Inside or Flush with an Active Liquidation Cluster
- **Origin:** `paper-20261220-001` (BTC Short, -$56.93 / -1.04R, Dec 20). Stop at `$47,450` sat `$50` inside the `$4.27M` overhead GTE short-liquidation cluster at `$47,500`. BTC tagged `$47,450` to the exact dollar on a thin weekend wick, then dumped `$1,584` to `$45,866` an hour later.
- **Hard check:** Before entering, inspect the live GTE liquidation snapshot (`data/liq_snapshots.jsonl`) for the nearest opposing cluster (short cluster above for shorts; long cluster below for longs). Place the stop **strictly beyond** the cluster with a buffer (at least `0.35%–0.50%` or `0.5x 1h ATR` past the cluster price). If placing the stop beyond the cluster makes the trade `< 1.5R` to the target, **pass on a market entry** — wait for a pullback/limit price closer to the cluster or skip the trade.

### Rule 2 — Do Not Fade a Single Alt Against a Broad Market Short Squeeze
- **Origin:** `paper-20261219-002` (SOL Short, -$56.71 / -1.03R, Dec 19). Faded SOL's 06:00 IST squeeze while BTC (+5%) and ETH (+9%) were in a broad `$423M` short-squeeze rally. When `kv4rl` exited his SOL short (`-$25.3K`) and SOL cleared its cluster (`cleared=True`), SOL wicked to `$60.65` and stopped us out.
- **Hard check:** Do not open a counter-trend short on an altcoin while BTC and ETH are actively squeezing higher (e.g., both up >3–4% on elevated short liquidations), unless BTC/ETH themselves have clearly failed and broken lower structure.

### Rule 3 — Do Not Chase Weekend Bounces at Market Into Heavy Macro / ETF Outflows
- **Origin:** `paper-20261219-003` (BTC Long, -$63.83 / -1.06R, Dec 19–20). Entered BTC Long at market (`$47,180`) following high-leverage Fomo longs (`ether_monk` 20x, `Rowdy` 5x) during a thin weekend bounce against `$902.3M` in weekly US spot BTC ETF outflows. Both whales stopped out on the breakdown (`-$15.8K` / `-$13.0K`) and we took a full `-1.06R` loss.
- **Hard check:**
  - Never treat high-leverage Fomo whale longs (10x–20x) as confirmation on their own — they have tight stops and flip fast.
  - When macro/ETF flow is strongly against the direction (e.g., multi-day spot ETF outflows against a weekend long), require either a pullback/retest entry (not a market chase near range highs) or skip the setup entirely.

### Rule 4 — Respect Thin Weekend Liquidity & Market-Entry Slippage (Shadow V2 Evidence)
- **Origin:** Across all 3 losses (`SOL`, `BTC Long`, `BTC Short`), market entries gave up `0.6%–1.0%` vs the logged V2 limit/retest level (`59.70` vs `59.11` on SOL; `46,850` vs `47,180` on BTC Long; `46,810` vs `46,380` on BTC Short). On two of the three (`SOL` and `BTC Short`), the stop was tagged to the exact tick/dollar before reversing.
- **Hard check:** On weekends (Saturday–Sunday UTC) or after an impulsive move, prefer entering only on a retest of structure / EMA20 / cluster edge rather than chasing mid-range at market. If price is >`0.75%` away from the clean retest level, wait or pass.

### Rule 5 — Dynamic Drawdown Floor Protection (Breakout Turbo `$9,700` Static Floor)
- **Origin:** After 3 consecutive `flow_liq` losses, paper equity fell to `$9,814.11` (`$114.11` above the `$9,700` static floor). With `$65` already at risk on GOLD, opening a second `$55–$75` trade would risk blowing the `$9,700` floor on simultaneous stops.
- **Hard check:** Sum of open risk across all positions (`sum(risk_usd) + est_fees_and_swap`) must NEVER exceed `65%` of remaining room above the `$9,700` static floor (or above the daily loss floor, whichever is tighter).
  - When room above `$9,700` is `< $150`, cap at **1 open position** and scale per-trade risk down to `$30–$40` (`0.3%–0.4%`) until equity rebuilds above `$9,900`.
  - **Floor-Survival Mode (room `< $60` above `$9,700`):** Cap total risk (stop loss + round-trip fees + expected swap) at `<= 50%` of remaining room above `$9,700` (e.g., `<=$20` when room is `$39.99`), max 1 open position, and require A+ alignment (or a `quant_strict` `E[R_net] >= +0.05R` signal) until equity rebuilds above `$9,850`.

### Rule 6 — Thesis Invalidation While Open
- **Origin:** `paper-20261219-002` (SOL Short) and `paper-20261219-003` (BTC Long) both lost their Fomo flow + liquidation alignment hours before hitting stop-loss, yet were held passively to full `-1.03R` / `-1.06R`.
- **Hard check:** On every 2-hour MTM check, re-verify the thesis pillars. If **both** the Fomo anchor exits/flips AND the liquidation asymmetry flips against an open `flow_liq` position while price is already underwater, evaluate cutting early or tightening the stop to structure instead of passively waiting for a full `-1R` hit (log the decision explicitly in `TRADING_JOURNAL.md`).

### Rule 7 — Do Not Hold Weekend-Closed Commodity/TradFi Perps Across Friday–Monday Reopen
- **Origin:** `paper-20261219-001` (GOLD/USD Short, -$82.54 / -1.27R, Dec 19–21). Held `$9,787` notional across 3 UTC swap rollovers (`$9.69` dead weekend bleed = `0.15R`) into the Sunday 23:00 UTC COMEX reopen. Iran/Middle East shipping escalation gapped gold `+$33` in 90 minutes straight through SL `$3,686`, turning a `-1.00R` stop into `-1.27R`.
- **Hard check:**
  - Never open or carry weekend-closed TradFi/commodity perps (e.g., `XAUUSDT`) across Friday 21:00 UTC – Sunday 23:00 UTC when flat or underwater: you pay `0.033%/day` swap on high notional for zero price discovery and take binary geopolitical gap risk at the reopen.
  - Account for **notional-driven fee + swap drag** in every trade's risk budget: if tight stop distance requires `>$6,000` notional (pushing RT fee + 2-day swap above `0.15R`), reduce size so `SL + fees + swap` stays within the dollar risk cap.

---

### Rule 8 — Exogenous News-Shock & High-Beta Mid-Cap Alt Gap Risk
- **Origin:** `paper-20261222-001` (ZEC/USD Short, -$18.23 / -1.01R, Dec 22–23). Despite 3/3 A+ alignment and `+0.27R` unrealized profit, a single unscheduled Anthropic/Claude research note praising Zcash sent ZEC **+24% in 45 minutes** (`$588 -> $732.35`), blowing straight through SL `$645.50` in one 15m bar (`O=$602.31, H=$664.28`) before any 2h Rule 6 check could fire.
- **Hard check:**
  - When shorting narrative-sensitive / thinner alts (e.g., privacy coins or mid-caps), treat 10–25% single-bar headline gaps as a real live-slippage hazard; under Floor-Survival Mode (`room < $60`), keep total worst-case risk strictly `<= 50%` of remaining floor room (currently `<=$10.88`) and favor deeper-liquidity majors unless an A+ setup justifies micro-sizing.
  - Never chase or blindly fade a `+15% to +25%` news-driven blowoff candle; wait for 4h/daily structure to settle and funding/liquidation clusters to rebuild before re-engaging.

---

## Sleeve Stats Snapshot (as of 2026-12-25 14:20 IST)
- **`quant_strict`:** 1W / 0L | `+$17.72` realized (`+1.92R` net; `paper-20261224-001` BTC/USD Long hit TP `$50,025.80` on Dec 25 13:15 IST; 07:00 UTC scan of 14 perps: 2 active triggers, 0 cleared `E[R_net] >= +0.05R`)
- **`flow_liq`:** 0W / 5L | `-$278.24` realized | 0 open
- **Paper Account:** Balance `$9,739.48` | Equity `$9,739.48` | Static floor room `$39.48` (Floor-Survival Mode active: max all-in risk `<=$19.74`, max 1 open)
