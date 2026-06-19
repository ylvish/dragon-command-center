# Momentum MF2 — Pure Continuation Strategy with Predictive Early Entry

A Polymarket auto-bet strategy, sibling to MF1. Like MF1 it is clock-driven (fires every
5 minutes, always) rather than condition-driven. Unlike MF1, it has **no WAIT state** — it
bets on every single candle close, no cooloff — and it introduces a **predictive early-entry
mechanism** that eliminates the need to wait for the candle to actually close before acting.

---

## 1. The Strategy

**Core rule**: bet in the **same direction as the last closed candle**, every single bar,
no exceptions, no skips.

Only one state — always ACTIVE:

| Last candle | Bet | 
|---|---|
| Green | UP on the next Polymarket slot |
| Red | DOWN on the next Polymarket slot |

There is no WAIT mode, no cooling-off period. A loss does not change behaviour — the next
candle's direction is still followed regardless. The hypothesis being tested is pure
short-term momentum: the market is more likely to continue in the same direction than to
reverse within the next 5 minutes.

This is intentionally mechanical. No RSI, no volume, no VWAP. Win rate is unknown until
data accumulates — as with MF1, that is the entire point.

---

## 2. The Key Upgrade Over MF1 — Predictive Early Entry

### The problem with waiting for candle close

MF1 waits for the 5m candle to fully close, reads the color, then bets into the next
Polymarket slot. The bar-close callback fires at approximately `candle_ts + 299` (~1 second
before the slot boundary). This means entry happens **after the market opens**, typically
within the first few seconds of the new slot. That is fine but not optimal: Polymarket
prices are freshest and most favorable right at slot open, and any server lag eats into
the 60-second entry window.

### The fix — price displacement estimate in the last 20–30 seconds

Instead of waiting for the bar to close, MF2 reads the **in-progress candle** during its
final 20–30 seconds and computes a **green probability** from how far the current price has
moved relative to the candle's open price. If confidence is high enough, it places the bet
approximately **10 seconds before the new slot opens** — before the Polymarket market is
even live — getting in at the pre-open price.

#### Green probability formula

```
displacement  = (current_price - candle_open) / candle_open   # signed, in %
abs_disp      = abs(displacement)

if abs_disp >= CONFIDENT_THRESHOLD:          # e.g. 0.05% = price moved enough
    p_green = 1.0 if displacement > 0 else 0.0
else:
    # Linear interpolation between 0.5 (no signal) and 1.0 (fully confident)
    p_green = 0.5 + (displacement / CONFIDENT_THRESHOLD) * 0.5
```

The intuition:
- Price ended the candle exactly where it started → 50 / 50, no bet placed (ambiguous zone).
- Price is 0.05% above open with 20 seconds left → very unlikely to reverse → `p_green ≈ 1.0`.
- A configurable confidence threshold (`MF2_CONFIDENCE_THRESHOLD`, default `0.7`) gates
  whether a bet fires. If `p_green < threshold` and `p_green > 1 - threshold`, the bar is
  logged as `SKIP_LOW_CONFIDENCE` and no bet is placed.

#### Timing of the early entry

```python
# Fires at candle_ts + 270 (i.e. 30 seconds before bar close, 31 seconds before slot open)
early_check_offset = 270   # configurable as MF2_EARLY_CHECK_OFFSET in config.py

predicted_color   = "GREEN" if p_green >= MF2_CONFIDENCE_THRESHOLD else (
                    "RED"   if p_green <= 1 - MF2_CONFIDENCE_THRESHOLD else None)

if predicted_color:
    slot_start = candle_ts + 300      # the slot that's about to open
    # Place bet ~10 seconds before slot_start — market may not be live yet,
    # so the fetch loop retries until the slug appears or the entry window expires.
    asyncio.create_task(_fetch_and_bet_mf2(trade_id, slot_start, predicted_color))
```

At `candle_ts + 270` the target slot (`candle_ts + 300`) is still 30 seconds away.
The async task polls until the Polymarket slug for that slot becomes available, then
submits the bet. This is the window where price alpha is captured — before the crowd.

#### Fallback — candle-close confirmation

If the early-entry task has not yet succeeded by `candle_ts + 299` (bar close), a
**candle-close confirmation path** fires as a fallback using the actual closed candle
color, identical to MF1 logic. This ensures a bet is still placed even if the predictive
path was ambiguous or the Polymarket slug wasn't live early enough.

---

## 3. State Machine

MF2 is simpler than MF1 — no WAIT state:

```
State: always ACTIVE

on_early_check(row_at_t+270):
    p_green = compute_displacement_prob(row)
    if p_green >= CONFIDENCE_THRESHOLD  → predicted = "GREEN", schedule early bet UP
    elif p_green <= 1-CONFIDENCE_THRESHOLD → predicted = "RED", schedule early bet DOWN
    else                                → SKIP_LOW_CONFIDENCE, fall through to bar close

on_bar_close(row):
    if early_bet_already_placed:        → log confirmation only, no second bet
    else:                               → bet in direction of actual closed candle color
```

`MomentumStrategyMF2.on_bar_close(row)` always returns `"UP"` or `"DOWN"` (never `None`
for skips due to color — only `None` for low-confidence ambiguous bars where the early
path also declined).

---

## 4. Architecture

### Separate page `/momentum2`

Same reasoning as MF1 — clock-driven, persistent state, no prior win rate. Gets its own
page with its own nav link, state card, confidence meter, and trade log.

### Write-first, patch-later (same pattern as MF1)

Every 5m bar (and every early-check event) writes a DB row immediately and synchronously.

1. **`on_early_check` fires at `candle_ts + 270`**: writes a pending row with
   `phase='EARLY'`, `p_green`, `predicted_direction`.
2. If confident: async task → fetch Polymarket prices → patch `entry_price`, `up_price`,
   `dn_price`, `seconds_into_window` (will be negative — before slot open).
3. **`on_bar_close` fires at `candle_ts + 299`**: patches the same row with
   `actual_color`, `confirmed=True`, or writes a new row if no early check fired.
4. Background `_resolve_mf2_loop()` settles trades once their slot closes.

`seconds_into_window` being **negative** on an early-entry bet is intentional and useful
for analysis — it quantifies exactly how many seconds before slot open the entry was made.

---

## 5. Files

| File | Role |
|---|---|
| `momentum_strategy_mf2.py` | `MomentumStrategyMF2` — stateless (always ACTIVE). `on_early_check(row, current_price)` → `"UP"` / `"DOWN"` / `None`. `on_bar_close(row)` → `"UP"` / `"DOWN"` / `None`. Pure Python, no I/O. |
| `server.py` | Wires MF2 into `engine_callback`. Owns `_mf2` singleton, early-check scheduler (fires at offset 270 into each 5m bar), the synchronous DB+CSV writes, `_fetch_mf2_prices()` async task, `_resolve_mf2_loop()`. Exposes `/momentum2`, `/api/momentum2`, `/api/momentum2/stats`. |
| `db.py` | `momentum_trades_mf2` table + `write_mf2_trade`, `update_mf2_prices`, `patch_mf2_bar_close`, `get_mf2_trades`, `get_mf2_stats`, `get_unresolved_mf2_trades`, `update_mf2_outcome`. |
| `momentum2.html` | Dedicated page: state card (always ACTIVE), confidence gauge, candle-close countdown, early-entry indicator, stats row (bets / wins / losses / WR / PnL / avg seconds_into_window), trade log with `phase`, `p_green`, `predicted`, `actual`, `entry_price`, `outcome`. |
| `data/momentum_MF2.csv` | Append-only CSV, one row per 5m bar. Analysis artifact — same purpose as `momentum_MF1.csv`. |

### Config (`config.py`)

```python
MF2_ENABLED               = True    # kill switch
MF2_FLAT_STAKE             = 10.0   # paper-trade stake per bet, dollars
MF2_ENTRY_WINDOW           = 60     # seconds after slot open still considered valid
MF2_EARLY_CHECK_OFFSET     = 270    # seconds into the 5m bar to fire the early check
MF2_CONFIDENCE_THRESHOLD   = 0.70   # p_green must be >= this (or <= 1-this) to bet early
MF2_CONFIDENT_DISPLACEMENT = 0.0005 # 0.05% price move from candle open = full confidence
```

---

## 6. Data Flow, End to End

```
Binance 1m WS candle closes
  └─ data_engine.py aggregates to 5m
       └─ server.py engine_callback(), tf == "5m" branch:

            At candle_ts + 270 (early check):
            1. read live BTC price + candle open from current bar
            2. _mf2.on_early_check(row, price) → predicted direction or None
            3. db.write_mf2_trade({phase='EARLY', p_green, predicted, ...})
            4. _write_mf2_csv_row(...)
            5. if direction:
                 asyncio task → _fetch_mf2_prices(trade_id, slot_start, direction)
                   → polls until slug btc-updown-5m-{slot_start} is live
                   → get_token_ids + get_prices → patch row

            At candle_ts + 299 (bar close / fallback):
            6. _mf2.on_bar_close(row) → actual direction
            7. if early bet placed → db.patch_mf2_bar_close(actual_color, confirmed=True)
               else               → db.write_mf2_trade({phase='FALLBACK', ...}) + async price fetch

            websocket push → momentum2_update → all open /momentum2 tabs

Background loop (every 60s): _resolve_mf2_loop()
  └─ db.get_unresolved_mf2_trades()
       → for each trade whose slot closed ≥ POLYMARKET_RESOLUTION_DELAY ago:
            get_market_resolution(slug) → "UP" / "DOWN" / None
            if resolved: db.update_mf2_outcome(trade_id, resolution, outcome, pnl_flat)
```

---

## 7. The CSV — Columns

```
ts, datetime_utc, phase,
candle_open_price, price_at_check, displacement_pct, p_green,
predicted_direction, actual_color, confirmed,
state_before, state_after, direction,
slot_start, seconds_into_window,
entry_price, up_price, dn_price,
api_error, outcome, pnl_flat
```

Key columns not in MF1:

| Column | Meaning |
|---|---|
| `phase` | `EARLY` (bet placed before candle close) or `FALLBACK` (bet placed at bar close) or `SKIP_LOW_CONFIDENCE` |
| `displacement_pct` | `(price_at_check - candle_open) / candle_open * 100` — the signal |
| `p_green` | Estimated probability the candle closes green, 0.0–1.0 |
| `predicted_direction` | Direction chosen at early-check time (`UP`/`DOWN`/`None`) |
| `actual_color` | True color after the candle closed (filled in at bar-close patch) |
| `confirmed` | Whether predicted matched actual — the key accuracy metric |
| `seconds_into_window` | **Negative** means entry was before slot open; measures alpha captured |

---

## 8. Analysis Metrics This Enables (once data accumulates)

Beyond the MF1 metrics (win rate, PnL), MF2's CSV supports:

- **Prediction accuracy** — `confirmed` rate: how often did the early displacement signal
  correctly call the candle color?
- **Alpha by entry timing** — does entering earlier (more negative `seconds_into_window`)
  correlate with better PnL? Is the pre-open price genuinely more favorable?
- **Confidence vs. outcome** — do high-`p_green` bets win more than low-`p_green` bets
  near the threshold?
- **Early vs. fallback win rate** — do `EARLY` phase bets outperform `FALLBACK` phase bets?
- **Threshold tuning** — what `MF2_CONFIDENCE_THRESHOLD` and `MF2_CONFIDENT_DISPLACEMENT`
  values maximise PnL vs. coverage (number of bets placed)?

---

## 9. Differences from MF1 at a Glance

| | MF1 | MF2 |
|---|---|---|
| States | ACTIVE / WAIT | Always ACTIVE |
| Bets on red candle | No (skips) | Yes (bets DOWN) |
| Entry timing | After candle close (~T+299) | ~30s before close if confident; T+299 fallback |
| Direction signal | Closed candle color | Price displacement from open + closed candle fallback |
| `seconds_into_window` | Always 0–60 | Can be **negative** (pre-slot entry) |
| Skips occur when | Red candle in WAIT | Displacement ambiguous (near zero) |
| New CSV columns | — | `phase`, `displacement_pct`, `p_green`, `predicted_direction`, `actual_color`, `confirmed` |

---

## 10. What's Deliberately Not Built Yet

- **Real-money execution** — paper-trading only, same as MF1. No actual Polymarket orders
  submitted.
- **Kelly sizing** — flat `MF2_FLAT_STAKE` until win rate and prediction accuracy are
  established from real data.
- **Adaptive threshold** — `MF2_CONFIDENCE_THRESHOLD` is static. A future version could
  tighten the threshold during high-volatility periods (ATR spike) and loosen it when
  price is ranging.
- **Multi-timeframe confirmation** — using the 1m sub-candles within the current 5m bar
  (e.g., last 1m candle direction) as an additional signal layer on top of price
  displacement.
