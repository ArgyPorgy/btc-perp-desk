# Breakout 10k Paper Desk — Trading Journal

Structured post-mortem log of every closed paper trade (and open thesis reviews). Every lesson here feeds directly into `RULES_AND_MISTAKES.md`, which is read before every new trade decision.

---

## Trade 1 — `paper-20261219-002` | SOL/USD Short (`flow_liq`) — LOSS (-$56.71 / -1.03R)
- **Opened:** 2026-12-19 06:20 IST | **Closed:** 2026-12-19 14:00 IST (Stop-loss hit)
- **Prices:** Entry `$59.11` | SL `$60.65` | TP `$56.60` (`1.63R`) | Size `35.7143 SOL` (`$2,111.07` notional, `$55` risk)
- **Shadow V2 Limit:** `$59.70` (00:30Z sweep high)
- **Thesis at entry:** Post-sweep fade after `$1.80M` SOL short liquidations at `$59.71`, backed by `kv4rl` `$950K` 3x Short and bearish 1h taker flow (`0.89`).
- **What actually happened:** Broad crypto market entered a `$423M` short squeeze (BTC +5%, ETH +9%). `kv4rl` closed his SOL short for `-$25.3K` and rotated into a `$3.01M` ETH long. SOL squeezed to `$60.65` exact on the 14:00 IST 15m candle (tagging our stop to the tick) before pulling back to `$60.20`.
- **Mistakes identified:**
  1. Faded a single alt against a broad BTC/ETH short squeeze.
  2. Entered at market (`$59.11`) instead of waiting for the `$59.70` retest.
  3. Held passively after both `kv4rl` exited and GTE flagged `cleared=True`.
- **Rules added/updated:** Rules 2, 4, 6 in `RULES_AND_MISTAKES.md`.

---

## Trade 2 — `paper-20261219-003` | BTC/USD Long (`flow_liq`) — LOSS (-$63.83 / -1.06R)
- **Opened:** 2026-12-19 18:24 IST | **Closed:** 2026-12-20 08:30 IST (Stop-loss hit)
- **Prices:** Entry `$47,180` | SL `$46,350` | TP `$48,600` (`1.71R`) | Size `0.07229 BTC` (`$3,410.64` notional, `$60` risk)
- **Shadow V2 Limit:** `$46,850` (higher-low retest)
- **Thesis at entry:** Followed fresh Fomo BTC longs (`ether_monk` `$2.6M` 20x L, `leo` `$1.6M` 10x L, `Rowdy` `$615K` 5x L), upward GTE 2% asymmetry (`1.83x`), and 12h bull-flag coil.
- **What actually happened:** Weekend bounce failed into `$902.3M` weekly US spot BTC ETF outflows. By 00:24 IST, BTC had swept `$46,560`, flipping GTE asymmetry to long-heavy (`0.80x`), and `kv4rl` closed his ETH long hedge while keeping his `$5.15M` BTC short. Both `ether_monk` (`-$15.8K`) and `Rowdy` (`-$13.0K`) stopped out, and BTC broke to `$46,082` at 08:35 IST.
- **Mistakes identified:**
  1. Market-chased a weekend bounce near range highs (`$47,180` vs `$46,850` retest) against heavy weekly ETF outflows.
  2. Over-weighted high-leverage Fomo longs (`20x`) that stopped out on the first dip.
  3. Held passively after GTE asymmetry flipped bearish and `kv4rl` dropped his ETH hedge.
- **Rules added/updated:** Rules 3, 4, 6 in `RULES_AND_MISTAKES.md`.

---

## Trade 3 — `paper-20261220-001` | BTC/USD Short (`flow_liq`) — LOSS (-$56.93 / -1.04R)
- **Opened:** 2026-12-20 10:19 IST | **Closed:** 2026-12-20 18:30 IST (Stop-loss hit)
- **Prices:** Entry `$46,380` | SL `$47,450` | TP `$44,700` (`1.57R`) | Size `0.0514 BTC` (`$2,383.93` notional, `$55` risk)
- **Shadow V2 Limit:** `$46,810` (1h EMA20 breakdown retest)
- **Thesis at entry:** Heavy downside GTE skew (`0.2473` at 2%, `$19.02M` long cluster at `$45,900`), 1h breakdown below EMA20, heavy taker selling, `$902.3M` ETF outflows.
- **What actually happened:** Thesis was directionally **right** — BTC dumped to `$45,866.20` at 19:30 IST, liquidating `$33.81M` of HL longs. However, on the 18:30 IST candle, thin weekend liquidity squeezed BTC to `$47,450.00` exact, sweeping the `$4.27M` short cluster at `$47,500` and tagging our stop to the exact dollar right before the flush.
- **Mistakes identified:**
  1. **Critical execution bug:** Placed SL at `$47,450` — literally `$50` inside the active `$47,500` short-liquidation cluster instead of strictly beyond it (`$47,700+`).
  2. Entered at market (`$46,380`) after the breakdown instead of waiting for the `$46,810` retest, which compressed stop room.
  3. Also occupied the second slot while `APTUSDT` short triggered a valid `quant_strict` signal (`+0.11R`) at 18:19 IST.
- **Rules added/updated:** Rules 1, 4, 5 in `RULES_AND_MISTAKES.md`.

---

## Open Position Watch — `paper-20261219-001` | GOLD/USD Short (`flow_liq`)
- **Opened:** 2026-12-19 03:34 IST | Entry `$3,661.68` | SL `$3,686` | TP `$3,608` (`2.21R`) | Risk `$65`
- **Status (2026-12-20 20:18 IST):** Mark `$3,660.95` | Gross `+$1.95` | Net `-$8.42` (fee `$3.91` + swap `$6.46`).
- **Note:** Weekend gold market is flat; swap drag is `$3.23/day`. Downside liquidation skew remains extreme (`0.0` asymmetry, `$1.96M` long cluster at `$3,605`, `$0` short clusters within `+5%`). Monitor closely into Monday open.
