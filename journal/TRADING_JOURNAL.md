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

## Trade 4 — `paper-20261219-001` | GOLD/USD Short (`flow_liq`) — LOSS (-$82.54 / -1.27R)
- **Opened:** 2026-12-19 03:34 IST | **Closed:** 2026-12-21 05:45 IST (Stop-loss hit)
- **Prices:** Entry `$3,661.68` | SL `$3,686.00` | TP `$3,608.00` (`2.21R`) | Size `2.6727 XAU` (`$9,786.57` notional, `$65` risk)
- **Shadow V2 Limit:** `$3,669.70` (18:00Z swing resistance)
- **Costs:** Entry fee `$3.91` + Exit fee `$3.94` + 3-day swap `$9.69` (Dec 19, 20, 21 00:00Z @ `$3.23/day`) = `$17.54` total drag (`0.27R`)
- **Thesis at entry:** Extreme downward GTE liquidation skew (`0.0` at 2%/5%, `$2.24M` long liqs below led by `$1.96M` at `$3,605` vs `$0` short liqs within `+5%`), crowded longs (Binance gLS `2.03`, OKX LS `3.03`), heavy Binance taker selling (`0.71`), and bearish 1h lower-high rejection.
- **What actually happened:** Gold sat completely frozen over the weekend while accruing `$3.23/day` in swap drag. At the Sunday 23:00 UTC COMEX reopen, Middle East geopolitical escalation (Iran hitting shipping, Brent crude >`$90`) triggered a vertical safe-haven surge: `XAUUSDT` jumped from `$3,661` to `$3,675` at 23:00Z, rolled a 3rd swap at 00:00Z (`$3,679.72`), and blasted straight through our `$3,686.00` stop on the 00:15 UTC (05:45 IST) 15m candle (`H=$3,692.58`, high `$3,694.24` at 00:30Z).
- **Mistakes identified:**
  1. Held a weekend-closed TradFi/commodity perp across 3 swap rollovers (`-$9.69` dead bleed) directly into a Sunday COMEX reopen with binary geopolitical gap risk.
  2. Large notional (`$9,786.57`) needed for a tight `0.66%` stop magnified both round-trip fees (`$7.85`) and daily swap (`$3.23/day`), turning a `-1.00R` stop into `-1.27R`.
  3. Account equity dropped to `$9,739.99`, leaving only `$39.99` above the `$9,700` static floor.
- **Rules added/updated:** Tightened Rule 5 (added Floor-Survival Mode for room `< $60`) and added Rule 7 (no holding weekend-closed commodity/TradFi perps across Friday–Monday reopen).

---

## Trade 5 — `paper-20261222-001` | ZEC/USD Short (`flow_liq`) — LOSS (-$18.23 / -1.01R)
- **Opened:** 2026-12-22 20:23 IST | **Closed:** 2026-12-23 01:15 IST (Stop-loss hit)
- **Prices:** Entry `$607.28` | SL `$645.50` | TP `$548.00` (`1.55R`) | Size `0.471 ZEC` (`$286.03` notional, `$18` risk)
- **Shadow V2 Limit:** `$613.00` (1h EMA20 / 15m rejection pivot)
- **Costs:** Entry fee `$0.11` + Exit fee `$0.12` + Swap `$0.00` (closed same UTC day before 00:00Z rollover) = `$0.23` total drag (`0.013R`)
- **Thesis at entry:** 3/3 A+ Floor-Survival short: heaviest followed-trader short consensus on Fomo (`kv4rl` `$750K` 3x S adding live, `moom123` `$321K` 3x S), 30:1 downside GTE skew (`$980.1K` long cluster @ `$583`), 4h lower-high downtrend, bearish taker flow (`0.76`), and positive HL funding paying shorts. At the 00:25 IST MTM check, ZEC had dropped to `$588.00` low / `$596.82` mark (`+0.27R`) and `kv4rl` had added another `$180K`.
- **What actually happened:** An unscheduled exogenous viral news shock hit ~01:15 IST — Anthropic published research notes written by Claude praising Zcash as *"perhaps the most sophisticated cryptography ever deployed."* ZEC exploded **+24% in 45 minutes** (`$588 -> $732.35`), blasting straight through SL `$645.50` inside a single 15m candle (`19:45Z`: O `$602.31`, H `$664.28`, C `$658.10`) and wiping `$4.43M` of HL+OKX shorts (`cleared=True`), forcing `kv4rl` to trim `$64.6K` at `$727.57`.
- **What went right vs. lessons learned:**
  1. **Rule 5 saved the account:** Scaling risk down to `$18` (`<50%` of `$39.99` floor room) kept us alive at `$9,721.76` (`$21.76` above `$9,700`). A standard `$60` risk size would have breached the static floor.
  2. **Rule 1 & Rule 7 worked cleanly:** SL `$645.50` sat strictly beyond the `$639` short cluster (was not wicked by noise — took a +24% headline shock), and tiny notional (`$286`) kept fee drag to `0.013R`.
  3. **Exogenous altcoin news-gap risk:** Mid-cap/narrative-sensitive alts like ZEC can gap +10–25% inside one 15m candle on an unscheduled headline, bypassing 2h Rule 6 checks. Under tight Floor-Survival room, prefer majors or strictly tiny notional, and never re-short/chase a +20% news candle before daily/4h structure settles.
- **Rules added/updated:** Added Rule 8 (Exogenous News-Shock / High-Beta Alt Gap Risk) and updated Rule 5 Floor-Survival cap to `<=$10.88` (`50%` of `$21.76` room) in `RULES_AND_MISTAKES.md`.

---

## Open Position Watch (as of 2026-12-23 02:25 IST)
- **Open positions:** `0 / 2` (Flat).
- **Floor-Survival Alert:** Equity `$9,721.76` (`$21.76` above `$9,700` static floor). Max total risk per trade strictly capped at `<=$10.88` (`50%` of remaining room) under Rule 5 until equity rebuilds above `$9,850`.

---

## Trade 6 — `paper-20261224-001` | BTC/USD Long (`quant_strict`) — WIN (+$17.72 / +1.92R net)
- **Opened:** 2026-12-24 20:20 IST | **Closed:** 2026-12-25 13:15 IST (Take-profit hit)
- **Prices:** Entry `$48,657.30` | SL `$47,973.10` (`2*ATR`) | TP `$50,025.80` (`4*ATR / 2.00R`) | Size `0.0135 BTC` (`$656.87` notional, `$9.24` risk)
- **Costs:** Entry fee `$0.26` + Exit fee `$0.27` + 1-day swap `$0.22` (Dec 25 00:00Z rollover) = `$0.75` total drag (`0.08R`)
- **Signal & Thesis:** First Sleeve 1 (`quant_strict`) trade to clear the full `confluence_trend` + meta-model gate on the 2026-12-24 13:00 UTC 1h bar (`S=9.0`, `er48=0.303`, `rng48=0.78`, `atr_pct=0.705%`, `p_win=0.4028`, `E[R_net]=+0.0531R`). Sized strictly for Rule 5 Floor-Survival Mode (`$10.41` worst-case all-in risk <= `$10.88` cap).
- **What actually happened:** BTC dipped to MAE `$48,175.2` (`$202` above SL `$47,973.10`), then trended steadily higher into the Dec 25 08:00 UTC Deribit options expiry as Fomo whales (`frankdegods` 25x Long, `Rowdy` 40x Long, `rasmr` 5x Long) piled in and overhead short-liquidation asymmetry built up. On the 07:45 UTC (13:15 IST) 15m bar, BTC ripped to `$50,304.0` on Binance Futures (`$50,288.0` OKX), liquidating `$5.94M` of Hyperliquid shorts (`cleared=True`) and filling our `$50,025.80` take profit cleanly.
- **What went right vs. lessons learned:**
  1. **Calibrated `quant_strict` edge delivered:** First trade out of Sleeve 1 hit full `+2.00R` gross (`+1.92R` net) without ever threatening the `2*ATR` stop, validating patience in waiting for `E[R_net] >= +0.05R`.
  2. **Rule 5 & Rule 7 discipline held:** Floor-Survival sizing kept notional at `$656.87`, limiting total fee + swap drag to `0.08R` (`$0.75`) and rebuilding static floor room from `$21.76` to `$39.48` (`+81%` floor-room recovery).
  3. **Patience over forcing `flow_liq`:** Skipping marginal setups while holding the single Floor-Survival slot let the clean `quant_strict` winner play out to full TP.
- **Rules added/updated:** No new hard rule needed; reinforced Rules 5 & 7 and updated Sleeve Stats in `RULES_AND_MISTAKES.md`.
---

## Paper Account #1 — BLOWN / RETIRED (2026-12-27 14:28 IST)
- **Final Result:** Started `$10,000.00` (Dec 19, 2026) -> Ended **`$9,739.48`** (`-$260.52` / `-2.61%`, only `$39.48` left above the `$9,700` static floor). Treated as **effectively blown**: after the early losses, Floor-Survival Mode plus overly stacked rules kept the desk completely flat for ~49 hours (Dec 25 13:15 IST to Dec 27 14:25 IST).
- **Per-Sleeve Record (Account #1):**
  - `quant_strict`: **1W / 0L** (`+$17.72`, `+1.92R` net)
  - `flow_liq`: **0W / 5L** (`-$278.24`)
- **Honest Post-Mortem:**
  1. Blew ~90% of the `$300` drawdown budget in the first 48 hours on 5 `flow_liq` losses (`SOL` short into a broad squeeze, `BTC` weekend long chase, `BTC` short with stop `$50` inside a liquidation cluster, `GOLD` short held across weekend swap/COMEX gap, and `ZEC` short hit by a +24% Anthropic headline).
  2. Over-corrected afterward by stacking 8 overlapping rules on top of a `$39` floor buffer, which made trading harder than it needs to be and choked off almost all entries.
- **Reset to Paper Account #2 (`$10,000.00`):** Starting fresh at `$10,000.00` on 2026-12-27 14:28 IST with a simplified 4-rule playbook, resting limit entries enabled on `flow_liq`, weekend trading allowed, and `quant_strict` gate lowered from `E[R_net] > 0.05` to `E[R_net] > 0.00`.

---

## Account #2 Trade 1 — `paper2-20261227-L001` | BTC/USD Long (`flow_liq`, resting limit) — LOSS (-$63.91 / -1.07R net)
- **Placed:** 2026-12-27 16:25 IST | **Filled:** 2026-12-27 19:00 IST (13:30 UTC 15m bar, L `$49,228.50`) | **Closed:** 2026-12-28 07:45 IST (02:15 UTC 15m bar, L `$48,546.70`, stop-loss hit)
- **Prices:** Limit entry `$49,400` | SL `$48,550` | TP `$50,700` (`1.53R`) | Size `0.07059 BTC` (`$3,487.15` notional, `$60` risk)
- **Costs:** Entry fee `$1.39` + exit fee `$1.37` + 1-day swap `$1.15` (Dec 28 00:00 UTC rollover) = `$3.91` drag
- **Result:** Gross `-$60.00`, net **`-$63.91`** (`-1.07R`). Account #2 balance/equity **`$9,936.09`**, `$236.09` above the `$9,700` static floor.
- **What actually happened:** The `$49,400` retest limit filled as intended. BTC then rallied to `$50,469.10` (17:45 UTC bar) — `$31` short of the `$50,500` short-liquidation cluster and `$231` short of the `$50,700` TP — then reversed overnight, crossed the `$48,700` long-liq cluster and hit SL `$48,550` at 07:45 IST. BTC kept falling to `$47,616.20` later on Dec 28, so the stop placed outside the cluster capped the loss at about `-1R`.
- **Honest read:** Entry method and stop placement both worked as designed; the target was simply not reached before the reversal. No mistake to add and no new rule.

---

## Account #2 Trade 3 — `paper2-20261229-L003` | HYPE/USD Short (`flow_liq`, resting limit) — SMALL LOSS (-$4.57 / -0.08R net), cut under Rule 4
- **Placed:** 2026-12-29 02:25 IST | **Filled:** 2026-12-29 05:00 IST (23:30 UTC 15m bar) | **Closed:** 2026-12-29 12:15 IST (Rule 4 cut at the market price observed at 12:15 IST, within the OKX 15m range)
- **Prices:** Limit entry `$68.85` | SL `$72.00` | TP `$63.80` (`1.6R`) | Exit `$69.012` | Size `19.05 HYPE` (`$1,311.59` notional, `$60` risk)
- **Costs:** Entry fee `$0.52` + exit fee `$0.53` + 1-day swap `$0.43` (Dec 29 00:00 UTC rollover)
- **Result:** Gross `-$3.09`, net **`-$4.57`** (`-0.08R`). Balance **`$9,930.36`**, equity `$9,896.16` with BTC short still open.
- **What happened:** HYPE chopped between roughly 68.84 and 69.46 after the fill. The Fomo anchor rasmr trimmed and then closed his HYPE 6x short (-$1,971) around 10:15 IST, and by 12:15 IST the HYPE 5% liquidation asymmetry had flipped to 1.645 (short liquidations above now dominate).
- **Honest read:** Rule 4 did its job. Both legs of the thesis flipped, so I cut a near-flat trade for -0.08R instead of holding it passively to -1R, which was the Account #1 mistake. No new rule.

---

## Framework Decision — 2026-12-29 14:20 IST | `flow_liq` demoted to shadow-only
- **Evidence:** Across both paper accounts the desk is 1W / 7L. All 7 losses came from `flow_liq` (Fomo perp flow + liquidation-cluster geometry), `-$346.72` combined. The only win came from `quant_strict` (`confluence_trend` 1h swing model, +$17.72 / +1.92R). `flow_liq` never passed the Phase 2 liquidation backtest; it was switched on because the desk was too flat, not because it had shown an edge.
- **Why it lost:** (1) Fomo anchors (kv4rl, rasmr, ether_monk) open, profit or bail and exit before the desk does, so the desk follows late with worse entries; (2) stops placed beyond liquidation clusters are wide, so 1.5R+ targets need large clean moves (L001 got within $231 of TP, then reversed to SL).
- **Decision:** No new `flow_liq` trades with account money. Open BTC short `L002` and ZEC long `L004` run to SL / TP / Rule 4. New `flow_liq` setups are logged with $0 risk to `data/shadow_flow_liq.jsonl` and only return to the account after 15+ closed shadow trades with positive net expectancy. `quant_strict` is the only sleeve that risks the account; flat days are accepted.


---

### Paper Account #2 — ZEC Long `paper2-20261229-L004` (flow_liq) — WIN +$74.23 (+1.49R)
- **Placed / Filled / Closed:** limit placed 2026-12-29 12:15 IST; filled 13:30 IST @ `$810`; TP `$888` hit 2026-12-29 21:45 IST (OKX ZEC-USDT-SWAP 15m 16:15Z candle H=892.70, L=842.19).
- **Size / Risk:** 0.96 ZEC (~$777.60 notional), risk `$49.92`; SL `$758`.
- **P&L:** gross `+$74.88`, fees `$0.31 + $0.34`, swap `$0` (no 00:00 UTC rollover crossed) → **net `+$74.23` (+1.49R)**.
- **What worked:** resting limit at the retest (Rule 1) instead of chasing; let it run to the 1.5R target without fiddling.
- **Lesson / rule change:** none. This position was opened before flow_liq was demoted; one win does not prove the edge (flow_liq now 1W/7L across both accounts). flow_liq stays SHADOW-ONLY until the 15-trade shadow bar is met.
- **Account after:** Balance `$10,004.59` | Equity `$10,019.45` (BTC short L002 still open, +$14.86 unrealized).

---

## Framework Decision — 2026-12-29 23:05 IST | `liq_map` replaces `flow_liq`
- **Input from Arghya:** the liquidation map is the key; Fomo should only be a small confidence signal, never the deciding factor and never copied.
- **Evidence:** the ZEC win (+$74.23) was driven by liquidation geometry (5% asymmetry 7.8, thin longs below) and hourly trend while the Fomo anchor kv4rl exited at a loss; earlier `flow_liq` losses leaned on following Fomo traders who exited before the desk.
- **Change:** new `liq_map` sleeve = liquidation asymmetry + cluster magnet + 15m/1h structure; Fomo optional. Rule 4 now cuts on asymmetry flip or structure break, not Fomo exits. Probation risk `$25–$35` until 15 closed trades show positive net R. Shadow-only experiment ended.


---

### Paper Account #2 — BTC Short `paper2-20261228-L002` (flow_liq) — SCRATCH -4.24 (-0.07R)
- **Placed / Filled / Closed:** limit placed 2026-12-28 16:29 IST; filled 18:45 IST @ `$48,450`; stop (moved to breakeven `$48,450` on 2026-12-30 04:15 IST under Rule 4) hit 2026-12-30 10:45 IST (OKX BTC-USDT-SWAP 15m 05:15Z candle H=48,813.6).
- **Size / Risk:** 0.06 BTC (~$2,907 notional), original risk `$60` (SL `$49,450`, TP `$46,550`).
- **P&L:** gross `$0.00`, fees `$1.16 + $1.16`, swap `$1.92` (2 rollovers) → **net `-4.24` (-0.07R)**.
- **What happened:** price drifted in favour (low ~47,616) but never reached the $46,500 magnet; BTC then squeezed through the 48,500/48,900 short clusters (HL short liqs $6.2M in 2h).
- **What worked:** Rule 4 tighten to breakeven when the 2% asymmetry flipped (1.11) closed the trade as a fee-only scratch. BTC rose to about $48,858 by the 12:15 IST check, well above entry but still below the original $49,450 stop.
- **Lesson:** even a breakeven exit lost $4.24 to fees and swap; magnets 3–4% away may take longer to reach. No rule change.
- **Also:** HYPE liq_map limit `M001` @ 66.5 cancelled unfilled (asymmetry flipped to 6.62 and BTC/ETH squeezing — Rule 2/4).
- **Account after:** Balance `$10,000.35` | Equity `$10,000.35` | flat, 0 pending.


---

### Paper Account #2 — HYPE Short `paper2-20261230-M003` (liq_map) — LOSS -2.55 (-0.09R), Rule 4 cut
- **Placed / Filled / Closed:** limit placed 2026-12-30 16:20 IST; filled 19:15 IST @ `65.6`; cut 2026-12-31 04:20 IST @ `65.853` (SL 69.2 / TP 58.8 never hit; best price 64.197).
- **Size / Risk:** 8.33 HYPE (~$546 notional), risk `$29.99`.
- **P&L:** gross `-2.11`, fees `$0.22 + $0.22`, swap `$0` → **net `-2.55` (-0.09R)**.
- **Why cut:** BTC squeezed +3% (HL short liqs $21.3M in 2h, BTC cluster cleared); HYPE 5% asymmetry flipped from 0.0 to 1.90 and the $90M long magnet at 58.5 shrank to $9.26M at 60.7 — the liquidation thesis was gone (Rule 4).
- **Lesson:** a magnet can disappear when positions close/move; Rule 4 cut kept a dead thesis to a fee-sized loss. No rule change.

### Paper Account #2 — SOL Short `paper2-20261231-M004` (liq_map) — LOSS -7.32 (-0.24R), Rule 2/4 cut
- **Placed / Filled / Closed:** limit placed 2026-12-31 02:20 IST @ `59.6`; filled 03:30 IST (OKX SOL-USDT-SWAP 15m 2026-12-30T22:00:00Z (O=59.08, H=60.28, L=58.99, C=60.09)) during the BTC squeeze; cut 04:20 IST @ `60.04`.
- **Size / Risk:** 15 SOL (~$894 notional), risk `$30` (SL 61.6, TP 54.6).
- **P&L:** gross `-6.6`, fees `$0.36 + $0.36`, swap `$0` → **net `-7.32` (-0.24R)**.
- **Why cut:** the limit filled into a broad BTC/ETH squeeze (Rule 2), and SOL reclaimed 1h EMA20/EMA50 (59.55/59.61) — the structure leg broke (Rule 4).
- **Lesson / mistake:** a resting alt-short limit can get filled *by* a squeeze. Keep it simple: when cancelling isn't possible between checks, accept it and cut at the next check, as done here. No new filter added.
- **New:** ZEC long limit `M005` @ 945 (SL 924, TP 1010, 3.1R, $30 risk) placed 04:20 IST on 40x 5% asymmetry + $13.77M short magnet at 1016.25, trend up with the squeeze. ZEC limit `M002` @ 885 expired unfilled 02:20 IST.
- **Account after:** Balance `$9990.48` | Equity `$9990.48` | flat, 1 pending.

### Paper Account #2 — ETH Long `paper2-20261231-M006` (liq_map) — LOSS -22.66 (-0.76R), Rule 4 cut
- **Opened / Closed:** market 2026-12-31 06:20 IST @ `1625`; cut 22:10 IST @ `1587.74` (SL 1574 / TP 1765 never hit; best 1660.21, worst 1582.03).
- **Size / Risk:** 0.588 ETH (~$956 notional), risk `$29.99`.
- **P&L:** gross `-21.91`, fees `$0.38 + $0.37`, swap `$0` → **net `-22.66` (-0.76R)**.
- **Why cut:** BTC flushed from ~51,000 to ~49,200 (HL long liqs $32.6M in 2h; $22.6M long cluster at 49,900 cleared). ETH 2%/5% asymmetry flipped from 2.89/3.12 to 0.0/0.19 and the 1h closed 1609 below EMA20 1622.5 — both Rule 4 legs broke.
- **Lesson:** the trade was +$20 at the 1660 high but the magnet (1772.5) was 9% away; a distant magnet gives the map time to flip. No new filter; Rule 4 worked as designed, just later in the move.

### Paper Account #2 — ZEC Long `paper2-20261231-M007` (liq_map) — LOSS -4.05 (-0.14R), Rule 4 cut
- **Placed / Filled / Closed:** limit placed 12:15 IST @ `1018`; filled 20:15 IST (OKX ZEC-USDT-SWAP 15m 2026-12-31T14:45Z, L=1016) as the BTC flush started; cut 22:10 IST @ `1013.95` (SL 982 never hit; low 998.36).
- **Size / Risk:** 0.833 ZEC (~$848 notional), risk `$29.99`.
- **P&L:** gross `-3.37`, fees `$0.34 + $0.34`, swap `$0` → **net `-4.05` (-0.14R)**.
- **Why cut:** the limit was filled *by* a broad BTC/ETH long flush; ZEC's 5% asymmetry flipped to 0.37 (it was fully one-sided) and the 1087.5 magnet shrank from $5.92M to $1.01M. Same playbook as SOL M004: cut a limit filled by a broad move at the next check.
- **Lesson:** a second resting limit filled by a broad move. Keep it simple — accept and cut early (small loss), no new filter.
- **New:** BTC short limit `M008` @ 50250 (SL 51050, TP 48400, 2.31R, $30 risk, expires 2027-01-01 10:10 IST) on 0.11 5% asymmetry ($110M long liqs below vs $11.7M short above), $30.18M long magnet at 48300, 1h under EMA20/EMA50.
- **Account after:** Balance `$9963.77` | Equity `$9963.77` | flat, 1 pending | floor room `$263.77`.

## Framework Decision — 2026-12-31 22:20 IST | Closer `liq_map` entries and targets
- **Evidence:** `liq_map` is 0W/4L (`-$36.58`). Distant limits missed ZEC moves (M002, M005) and HYPE (M001), while SOL M004 and ZEC M007 limits filled during broad BTC reversals. ETH M006 aimed at a cluster 9% away, was up about $20 at its best, and closed at a loss.
- **Change:** Target the nearest sizable liquidation cluster, enter at market if it gives at least `1.5R`, otherwise use the closest retest limit that gives `1.5R`, and expire new `liq_map` limits after 6 hours instead of 12. Keep the liquidation map as the key signal and keep `$25–$35` risk. The existing BTC short limit `M008` keeps its recorded levels and expiry.

### Paper Account #2 — BTC Short `paper2-20270101-M010` (liq_map) — WIN +43.94 (+1.47R), take profit
- **Placed / Filled / Closed:** limit placed 18:25 IST Jan 1 @ `49350`; filled 18:30 IST; TP `47700` hit 2027-01-02 02:45 IST (OKX BTC-USDT-SWAP 15m 21:15Z, L=47650). SL 50450 never threatened (high since fill 49580). Low after TP 47367.5.
- **Size / Risk:** 0.02727 BTC (~$1345.77 notional), risk `$30`.
- **P&L:** gross `+45`, fees `$0.54 + $0.52`, swap `$0` → **net `+43.94` (+1.47R)**.
- **Why it worked:** 2% asymmetry stayed heavily long-side (0.10 → 0.22 → 0.10 → 0.03) with a $27–36M long cluster as magnet ~2–3% below, and the 1h never reclaimed EMA20/EMA50. Nearest-magnet + closest-retest limit (Dec 31 change) did its job: filled within 5 min, target 3.3% away.
- **Lesson:** first liq_map win; the nearest-cluster rule beats distant magnets. No new filter.
- **New:** 6h short limits `M011` BTC @ 48150 (SL 48850, TP 47100 = $28.52M long cluster, 1.5R, $30) and `M012` SOL @ 59.38 (SL 61.3, TP 56.5 = $8.53M long cluster, 1.5R, $30), both expiring 2027-01-02 10:15 IST; both on heavy long-side asymmetry with 15m/1h below EMAs.
- **Account after:** Balance `$10007.71` | Equity `$10007.71` | flat, 2 pending | floor room `$307.71`.

### Paper Account #2 — BTC Short `paper2-20270102-M013` (liq_map) — LOSS -17.73 (-0.59R), Rule 4 cut
- **Opened / Closed:** market 06:20 IST Jan 2 @ `46881.1`; cut 00:20 IST Jan 3 @ `47415.9`. SL 47850 / TP 45100 never touched (best low 46055 at ~21:30 IST, 0.8R in favour; high 47700).
- **Size / Risk:** 0.03096 BTC (~$1451 notional), risk `$30`.
- **P&L:** gross `-16.56`, fees `$0.58 + $0.59`, swap `$0` → **net `-17.73` (-0.59R)**.
- **Why it was cut:** 2% asymmetry flipped hard to 3.61 (short liqs above now dominate near price), the 47500 short cluster (~$4.8M) cleared with ~$9M of HL short liquidations, and the 1h closed 47193 → 47422.6 back above EMA20 (~47275), breaking the lower-high sequence the trade relied on. The 5% asymmetry (0.56) still leans down and the 45100/45300 long clusters are intact, but both Rule 4 triggers fired while underwater.
- **Lesson:** the trade reached +0.8R (46055) and gave it all back over 18h while the 45100 magnet sat 4% away. Nothing new to add — Rule 4 worked as designed and kept the loss at 0.59R instead of a full -1R.
- **Account after:** Balance `$9989.66` | Equity `$9989.94` | 1 open (SOL short M015 @ 57.75, SL 59.9, TP 54.5) | floor room `$289.94`.
