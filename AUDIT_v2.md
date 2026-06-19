# Dragon Command Center — Full System Audit v2
> **Generated**: 2026-06-13  
> **Scope**: All Python source files, backtest pipeline, DB layer, and live server  
> **Method**: Full code read of `indicators.py`, `signal_scanner.py`, `sniper_scanner.py`, `data_engine.py`, `server.py`, `db.py`, `backtest_full.py`, `compute_metrics.py`, `compute_verdicts.py` + cross-referenced against `data/backtest_summary_2024.csv`

---

## SEVERITY LEGEND

| Symbol | Level | Meaning |
|---|---|---|
| 🔴 | **CRITICAL** | Wrong signals, corrupted DB data, invalid win rates, silently broken |
| 🟠 | **HIGH** | Live accuracy degraded, live vs backtest mismatch, major data quality |
| 🟡 | **MEDIUM** | Reliability, data integrity, silent failures, operational risk |
| 🔵 | **LOW** | Minor inconsistencies, cosmetic issues, edge cases |

---

## STATUS OF THE EXISTING AUDIT.MD

The original `AUDIT.md` was written against an **earlier version of the code**. The following issues it documents have **already been fixed** and are not real bugs in the current codebase:

| AUDIT.md ID | Issue Claimed | Current Status |
|---|---|---|
| CRIT-2 | `vrank` uses Normal CDF (scipy) | **FIXED** — uses `.rolling(200).rank(pct=True)` |
| CRIT-4 | D16 and D17 have identical conditions | **WRONG** — they have different thresholds; this is a false positive |
| CRIT-5 | `fired_ts` always 0 (epoch 1970) | **FIXED** — `now_ts` captured before scheduling |
| CRIT-6 | D13/D14/D15 identical across TFs | **WRONG** — D13 requires `bull==1`, D14 uses RSI 30–40, D15 requires streak≤−4 |
| HIGH-1 | ATR uses `adjust=True` | **FIXED** — `_wilders()` uses `adjust=False` |
| HIGH-5 | Session labels ignore London DST | **FIXED** — uses `ZoneInfo("Europe/London")` |
| MED-1 | MAE/MFE only at checkpoints | **FIXED** — 30-second continuous tracking in `_check_outcomes_loop` |
| MED-2 | `_recent_signals` memory leak | **FIXED** — stale-entry pruning exists in outcome loop |
| MED-4 | 1m bar close triggers full dragon scan | **FIXED** — `if tf == "1m": return` early exit in `engine_callback` |
| MED-5 | Confluence uses stale DB data | **FIXED** — in-memory `_recent_signals` dict tracks strength directly |
| LOW-1 | `rv20` uses 252 trading days | **FIXED** — uses `365 * 24 * 60` |
| LOW-2 | Kelly bets have no defined bankroll | **FIXED** — `BANKROLL` + `KELLY_FRACTION` config, `_kb()` function |
| LOW-6 | Flat-market BB width causes extreme pctb | **FIXED** — `.clip(-2, 3)` already applied |
| LOW-7 | CSV header check via `f.tell()` | **FIXED** — uses `os.path.getsize()` |

**The audit below reflects issues in the code that is actually running today.**

---

## 🔴 CRITICAL ISSUES

---

### CRIT-1: `signal_strength_score()` returns **0 for every sniper signal — always**

**Files**: `server.py:556`, `signal_scanner.py:391–400`

```python
# server.py — called when a sniper fires
strength = signal_strength_score(sig["sniper_id"], row)

# signal_scanner.py — what that function does
def signal_strength_score(did: str, row: pd.Series) -> float:
    _, conds = check_dragon(did, row)   # called with "S1", "SC7", etc.
    if not conds:
        return 0.0                       # always hits this for snipers
```

`check_dragon()` has no logic for sniper IDs. It falls through all `if did == "D1"…"D18"` branches and returns `(False, {})`. `conds` is an empty dict, so the function returns `0.0` immediately.

**Consequences**:
- Every sniper ever fired has `strength = 0.0` stored in the `signals` table.
- `get_performance()` reports `avg_strength = 0.0` for all 53 snipers.
- The Telegram alert `strength < TELEGRAM_MIN_STRENGTH` gate blocks all sniper Telegram messages (0 < 75).
- The dashboard strength bar is always empty for snipers.
- Confluence scoring (`_check_confluence`) averages in 0-strength snipers, pulling confluence scores artificially low.

**Fix**: Create `signal_strength_score_sniper(sid, row)` that calls `check_sniper(sid, row)` and computes depth per condition, then dispatch in `engine_callback` based on signal type. Or rename the function and have it handle both dispatchers.

---

### CRIT-2: `write_outcome()` uses `INSERT OR REPLACE` — **each checkpoint destroys all previous checkpoint data**

**File**: `db.py:213–235`

```python
# db.py:213
self._conn.execute("""
    INSERT OR REPLACE INTO signal_outcomes
    (signal_id, price_15m, outcome_15m, price_1h, outcome_1h, price_4h, outcome_4h, ...)
    VALUES (?, ?, ?, ?, ?, ?, ?, ...)
""", (signal_id, price_15m, outcome_15m, price_1h, outcome_1h, price_4h, outcome_4h, ...))
```

`INSERT OR REPLACE` deletes the existing row and inserts a completely new one. When the three checkpoints fire:

| Checkpoint | Call | Effect on existing row |
|---|---|---|
| 15m fires | `write_outcome(id, price, outcome, None, None, None, None)` | Creates row with 15m data |
| 1h fires | `write_outcome(id, None, None, price, outcome, None, None)` | **Deletes row, creates new row with 15m=NULL** |
| 4h fires | `write_outcome(id, None, None, None, None, price, outcome)` | **Deletes row, creates new row with 15m=NULL, 1h=NULL** |

**Result**: Every signal that has reached the 4h checkpoint has `outcome_15m = NULL` and `outcome_1h = NULL`. Since `get_performance()` queries `outcome_1h`, your **win rate statistics are computed on NULL data for the majority of historical signals** (any signal older than 4 hours).

**Fix**: Use incremental updates:
```python
# Insert a blank row if it doesn't exist, then update the specific columns
self._conn.execute(
    "INSERT OR IGNORE INTO signal_outcomes (signal_id) VALUES (?)", (signal_id,)
)
if check_type == "15m":
    self._conn.execute(
        "UPDATE signal_outcomes SET price_15m=?, outcome_15m=?, mae_pct=?, mfe_pct=?, ... "
        "WHERE signal_id=?",
        (price, outcome, mae_pct, mfe_pct, ..., signal_id)
    )
# etc. for 1h and 4h
```

---

### CRIT-3: D16 and D17 produce **provably identical backtest results** — same 822 fires, same WR

**Files**: `signal_scanner.py:270–287`, `data/backtest_summary_2024.csv`

The code claims they are different:
```python
# D16: streak <= -3, RSI < 40
# D17: streak <= -4, RSI < 30   (stricter subset)
```

D17 requires stricter conditions (4+ reds vs 3+, RSI<30 vs RSI<40). Logically, D17 should fire less often. But the backtest CSV shows:

| Field | D16 | D17 |
|---|---|---|
| n_fired | 822 | 822 |
| fires_pw | 6.56 | 6.56 |
| max_loss_streak | 6 | 6 |
| wr_5m | 57.91% | 57.91% |
| wr_15m | 54.99% | 54.99% |
| wr_1h | 55.72% | 55.72% |
| wr_4h | 54.26% | 54.26% |
| mfe_1h_mean | 0.34 | 0.34 |
| mae_1h_mean | −0.336 | −0.336 |

Every metric identical to three decimal places. This means in the 2024+ BTC data, any candle with `vol_spike_big_dn + bull + streak≤−3 + RSI<40` ALSO has `streak≤−4 + RSI<30`. The conditions have zero practical differentiation.

Additionally, both dragons share identical metadata: `wr=0.688, n=32, kelly_bet=91` — a clear copy-paste in the DRAGONS dict definition.

**Consequence**: Two signals fire simultaneously for every occurrence, doubling DB entries, doubling Telegram alerts, doubling Kelly bets applied. If a trader acts on both, they are doubling their position size on a single pattern.

**Fix**: Delete D17. If differentiation is desired, use a condition that actually separates fires (e.g., `RSI < 20`, `dow==specific_day`, or `session==specific_session`).

---

### CRIT-4: SC7 and S14 are **provably identical** — same conditions, same 280 fires

**Files**: `sniper_scanner.py:288–293`, `sniper_scanner.py:507–511`, `data/backtest_summary_2024.csv`

```python
# S14 (1h UP):
'Asian low swept': asian_low_swept == 1,
'20-bar swing low swept': swing_low_20_swept == 1,

# SC7 (1h UP):
'Asian low swept': asian_low_swept == 1,
'20-bar swing low swept': swing_low_20_swept == 1,
```

Identical timeframe (1h), identical direction (UP), identical conditions. From the backtest CSV, both rows:

| Field | S14 | SC7 |
|---|---|---|
| n_fired | 280 | 280 |
| fires_pw | 2.22 | 2.22 |
| wr_5m | 46.43% | 46.43% |
| wr_1h | 55.0% | 55.0% |
| wr_4h | 57.86% | 57.86% |

Every number is byte-for-byte identical. These are the same signal filed under two names.

**Fix**: Delete S14 (keep SC7 since it belongs to the compound family).

---

### CRIT-5: **Design win rates are inflated 20–32 percentage points** vs actual backtest performance

**Files**: `signal_scanner.py:42–61`, `data/backtest_summary_2024.csv`

The `design_wr` in the DRAGONS dict versus actual 1h win rate from the 2024+ backtest:

| Dragon | Design WR | Actual WR (1h, 2024+) | Delta | Kelly at Design | Kelly at Actual |
|---|---|---|---|---|---|
| D1 | **85.4%** | 53.0% | **−32.4pp** | $176 | ~$12 |
| D2 | **83.0%** | 52.5% | **−30.5pp** | $164 | ~$10 |
| D11 | 73.5% | 54.5% | −19pp | $116 | ~$18 |
| D17 | 68.8% | 55.7% | −13.1pp | $91 | ~$30 |

A trader using D1's Kelly bet of $176 is betting 14× too much given the actual edge. The design WR figures appear to have been computed on a different time period, a different data source, or with different conditions (likely the `vratio < 0.7` vs `vrank < 30` mismatch described below in CRIT-6).

**Fix**: Replace `design_wr` and `design_n` in the DRAGONS/SNIPERS dicts with values from the 2024+ backtest. The metadata currently displayed to users is misleading. Until that is done, add a prominent warning in the dashboard.

---

### CRIT-6: `vol_low` definition mismatch — CLAUDE.md, code, and original discovery may use three different values

**Files**: `signal_scanner.py:107`, `sniper_scanner.py:153`, `CLAUDE.md`

The CLAUDE.md strategy table documents:
> `vol_low = vrank < 30` — volume in bottom 30th percentile of 200-bar empirical rank

The live code uses:
```python
vol_low = vrank is not None and vrank < 30   # percentile rank, 200-bar window
```

The condition labels shown on the dashboard say `"vol rank < 30th pct"`.

This appears consistent — BUT the original high win rates (D1=85.4%, D2=83.0%) were almost certainly discovered in a discovery notebook or analysis script. If that script used:
```python
vol_low = vratio < 0.7   # ratio to 20-bar mean
```
then the win rates do not apply to the current `vrank < 30` definition. These are different quantities:
- `vratio < 0.7`: volume is below 70% of the **20-bar** rolling mean → short-term quiet
- `vrank < 30`: volume is in the bottom 30th percentile of a **200-bar** empirical distribution → long-term quiet

A bar can satisfy `vratio < 0.7` (quiet vs last 20 bars) while having a high vrank (e.g., it's quiet now but 200-bar history includes many even quieter bars), and vice versa. They select different signal universes.

The 30pp gap between design WR (85%) and actual backtest WR (53%) is strong evidence that the discovery conditions and the live conditions are different.

**Action required**: Find and run the original discovery notebook/script, identify which vol_low definition it used, and recompute win rates under the current `vrank < 30` definition. If the win rates drop below 55% for most dragons, the strategy library needs fundamental re-evaluation.

**RESOLVED — 2026-06-13**: `tools/vol_low_comparison.py` was run on the full 2024+ Bitstamp dataset. Results:

| Dragon | vrank<30 WR | vratio<0.7 WR | Design WR |
|--------|------------|--------------|-----------|
| D1 | 49.2% (n=1126) | 50.3% (n=1961) | 85.4% |
| D2 | 49.5% (n=1587) | 49.8% (n=2713) | 83.0% |
| D5 | 34.6% (n=26)   | 48.2% (n=191)  | 70.4% |

**Neither `vrank < 30` nor `vratio < 0.7` recovers the original design WRs.** The ~35pp gap for D1/D2 exists under both definitions. This confirms **Option B**: the design WRs came from a small cherry-picked sample (D1 n=41, D2 n=59), not from a different vol_low definition. Switching to `vratio < 0.7` is not the fix.

**Current vol_low definition (`vrank < 30`) is correct to keep.** The design WRs in the DRAGONS dict have been replaced with actual 2024+ backtest values (CRIT-5 fix). No further vol_low code change is required.

---

## 🟠 HIGH ISSUES

---

### HIGH-1: S20 and S32 are **identical strategies** with fabricated different win rates

**File**: `sniper_scanner.py:338–344`, `sniper_scanner.py:439–445`

```python
# S20 (1h DOWN):
'3+ green candles': streak >= 3,
'vol rank < 30th pct': vol_low,
'price above MA50': above50 == 1,
'dead zone': sess_dead,

# S32 (1h DOWN):
'3+ green candles': streak >= 3,
'vol rank < 30th pct': vol_low,
'price above MA50': above50 == 1,
'dead zone': sess_dead,
```

Exact same timeframe, direction, and four conditions. Yet the SNIPERS dict assigns different win rates:
- S20: `wr=0.650, n=40`
- S32: `wr=0.620, n=50`

If the conditions are identical, they fire on the same candles and must have the same win rate. The different values indicate they were measured on different data slices or different time windows — the metadata is internally inconsistent.

**Fix**: Delete S32. Investigate which of the two n/WR figures is correct.

---

### HIGH-2: Backtest uses **Bitstamp BTCUSD**; live uses **Binance BTCUSDT** — systematic divergence

**File**: `backtest_full.py:29` — `btcusd_1-min_data.csv`

The historical backtest data is Bitstamp BTC/USD (a spot exchange). The live engine streams from `wss://stream.binance.com:9443/ws/btcusdt@kline_1m` (Binance BTC/USDT). These diverge in:

1. **Wicks**: Bitstamp has exchange-specific liquidity events that produce wicks not present on Binance, and vice versa. Sweep strategies (SC6/SC7/S14/SC20) are highly sensitive to exact wick boundaries.
2. **Volume**: Binance is 5–10× Bitstamp's volume. `vrank` percentiles computed on Bitstamp data represent a completely different distribution of bars than Binance data.
3. **Funding-driven moves**: Binance BTCUSDT includes perpetual contract funding-driven price action not present in Bitstamp spot.
4. **Exact bar OHLCV**: Bitstamp candles open/close at slightly different times due to different trade flow timing.

Strategies that depend on precise per-candle anatomy (`vol_spike_big_dn`, `body_pct >= 0.5`, `asian_low_swept`) may have significantly different fire rates on Binance vs Bitstamp.

**Fix**: Download and backtest using Binance 1m historical data directly (available via Binance Vision / data.binance.vision).

---

### HIGH-3: `db.get_candles()` severely underfetches 1m data for higher-TF aggregation

**File**: `db.py:244–246`

```python
def get_candles(self, tf: str, limit: int = 500) -> list[dict]:
    ...
    df_1m = self._get_candles_df("1m", limit * 4)  # overfetch to ensure enough
```

For `limit=500` hourly candles: `500 * 4 = 2000` rows of 1m data = **33 hours**. A 1h aggregation of 33 hours gives at most 33 bars — not 500.

Correct multipliers:
- 1h candles: `limit * 60`
- 15m candles: `limit * 15`
- 5m candles: `limit * 5`

The comment "overfetch to ensure enough" is incorrect. This fallback path is used when the live engine hasn't warmed up yet (e.g., just started, or the 30m chart TF). It would serve only ~33 candles to the chart instead of 500.

**Fix**: Replace `limit * 4` with:
```python
tf_minutes = {"5m": 5, "15m": 15, "30m": 30, "1h": 60}.get(tf, 5)
df_1m = self._get_candles_df("1m", limit * tf_minutes + WARMUP_BARS)
```

---

### HIGH-4: VWAP-dependent snipers do **not** check `vwap_valid` — fire on UTC midnight 1-bar VWAP

**File**: `sniper_scanner.py:159–161`

Dragon strategies D1, D3, D8 correctly gate on:
```python
"VWAP established (>1h)": vwap_valid is not None and vwap_valid == 1,
```

But none of the following VWAP-dependent snipers check `vwap_valid`:
- **S1**: requires `vwap_below`
- **S3**: requires `vwap_above`
- **S8**: requires `vwap_below`
- **S12**: requires `vwap_below`
- **S17**: requires `vwap_above`
- **S27**: requires `vwap_above`
- **SC20**: requires `asian_high_swept` (Asian high is NaN pre-08:00 UTC, but the VWAP component in related conditions is not gated)

VWAP resets at UTC midnight. For the first 60 minutes of each UTC day, VWAP is computed from 1–60 candles. `vwapd = (close - vwap) / vwap` oscillates wildly around zero. `vwap_above = vwapd > 0.001` and `vwap_below = vwapd < -0.001` may fire on meaningless readings (a single candle's close vs its own average).

**Fix**: Add `vwap_valid == 1` check to all six snipers listed above.

---

### HIGH-5: Telegram **lambda closure bug** — all signals in one bar close send the last signal's data

**File**: `server.py:529–533`

```python
for sig in fired:
    ...
    if _loop:
        _loop.call_soon_threadsafe(
            lambda: _loop.create_task(_send_telegram_alert(sig, strength))
        )
```

Python lambdas capture variables **by reference**, not by value. All lambdas in this `for sig in fired` loop share the same `sig` and `strength` binding. When they execute (scheduled on the async event loop after the engine callback returns), `sig` and `strength` point to the **last** element of `fired`.

Example: D1 and D2 both fire on the same 5m bar. Two Telegram messages are sent — but both say "D2" (the last signal in the list) with D2's strength score.

**Fix** (one-line):
```python
_loop.call_soon_threadsafe(
    lambda s=sig, st=strength: _loop.create_task(_send_telegram_alert(s, st))
)
```

---

### HIGH-6: Small sample sizes — **Kelly bets are 3–5× too large** for D1/D5/D6/D8

**File**: `signal_scanner.py:42–51`

| Dragon | n | Design WR | 95% CI | Kelly at Lower Bound | Kelly at Design |
|---|---|---|---|---|---|
| D8 | 26 | 73.1% | [55.2%, 91.0%] | $0.10 × bankroll | $0.462 × bankroll |
| D6 | 27 | 70.4% | [52.7%, 88.1%] | $0.054 × bankroll | $0.408 × bankroll |
| D5 | 27 | 70.4% | [52.7%, 88.1%] | $0.054 × bankroll | $0.408 × bankroll |
| D1 | 41 | 85.4% | [74.6%, 96.2%] | $0.49 × bankroll | $0.708 × bankroll |

At the lower 95% CI bound, D6's true edge could be 2.7% above breakeven — a near-zero Kelly fraction. The current code halves Kelly for `n < 50` (applied correctly), but the half-Kelly is still anchored to an unreliable point estimate that the actual backtest shows is wrong by 30pp (see CRIT-5).

---

## 🟡 MEDIUM ISSUES

---

### MED-1: SC4 is a strict **subset of SC14** — SC14 fires every time SC4 fires (plus more)

**Files**: `sniper_scanner.py:479–487`, `sniper_scanner.py:566–573`

```python
# SC4 conditions: pctb<0 + above50 + streak<=-2 + vol_low
# SC14 conditions: pctb<0 + above50 + streak<=-2          (no vol_low)
```

SC14 = SC4 minus the `vol_low` gate. Whenever SC4 fires, SC14 also fires (plus SC14 fires in additional high-volume cases SC4 rejects). The backtest confirms: SC14 has 144 fires vs SC4's 29 fires. Those 29 SC4 fires are a subset of SC14's 144.

Holding both produces **double alert noise** for every SC4 fire: one confirmed (SC4, low-vol filtered), one unfiltered (SC14). Dashboard users see two signals for the same condition. Kelly position sizing applied to both means double-sizing on the filtered subset.

---

### MED-2: `ma_dbl_touch_below` fires **continuously during any sustained downtrend**, not at the fresh crossunder

**File**: `indicators.py:162–165`

```python
c["ma_dbl_touch_below"] = (
    (c["close"] < c["ma20"]) &
    (c["close"].shift(1) < c["ma20"].shift(1))
).astype(int)
```

This is `True` for **every bar** once price has been below MA20 for 2+ bars. During a 3-week BTC selloff (price continuously below MA20), `ma_dbl_touch_below = 1` on every single candle.

Strategies using this indicator as a "re-touch after a crossunder" — D13, D14, D15, SC1, SC3, SC5, SC16 — will fire on every vol-spike or RSI-oversold bar during any sustained downtrend, regardless of how long the price has been below the MA. This is not a fresh re-touch; it's a "still below MA" flag.

**Fix**: Add a look-back that requires `close.shift(2) >= ma20.shift(2)` to trigger only on the 2nd consecutive bar below MA20 (fresh crossunder). Or parameterize it as "at most N bars ago was the last cross".

---

### MED-3: `get_signals_with_outcomes()` returns **`color=None` for all snipers**

**File**: `db.py:301–309`

```python
dragon = DRAGONS.get(sig_dict.get("dragon_id"))
if dragon:
    sig_dict["color"] = dragon.color
```

Snipers are stored in the `signals` table with their sniper ID in the `dragon_id` column (e.g., "S1", "SC7"). `DRAGONS.get("S1")` returns `None`. No sniper signal ever gets a color populated. The signals page will render snipers without color coding.

**Fix**: Add a fallback lookup:
```python
from sniper_scanner import SNIPERS
entity = DRAGONS.get(sig_dict.get("dragon_id")) or SNIPERS.get(sig_dict.get("dragon_id"))
if entity:
    sig_dict["color"] = entity.color
```

---

### MED-4: **Race condition** on MAE/MFE values in `_check_outcomes_loop`

**File**: `server.py:321–396`

The continuous min/max update (inside lock, runs every 30s):
```python
with _state_lock:
    for sid in list(_pending_outcomes.keys()):
        ft, dir_, ep, mn, mx = _pending_outcomes[sid]
        _pending_outcomes[sid] = (ft, dir_, ep, min(mn, current_price), max(mx, current_price))
```

The per-checkpoint computation (outside the lock, lines 355–356):
```python
min_price = min(min_price, current_price)   # computed from stale read
max_price = max(max_price, current_price)
```

Then re-acquires the lock to write back:
```python
with _state_lock:
    _pending_outcomes[signal_id] = (fired_ts, direction, entry_price, min_price, max_price)
```

The sequence: (1) read under lock → release → (2) continuous updater runs → (3) checkpoint re-acquires and writes its (potentially older) min/max. Step 3 overwrites step 2 with values that don't include all intermediate price observations. MAE (max adverse excursion) can be understated when the worst price happened between the read and the write-back.

---

### MED-5: Reconnect backfill only checks **one bar** — bars that closed during a disconnect are silently skipped

**File**: `data_engine.py:301–304`

```python
if self._connected_before:
    logger.info("Backfilling missed bar closes after reconnect…")
    self._check_bar_closes(int(time.time()))
```

`_check_bar_closes(now_ts)` checks whether `bar_start > _last_scan_ts[tf]` for each TF. If disconnected for 20 minutes during which 4 × 5m bars closed, only the most recent 5m bar is detected (the one that started within the last 5 minutes). The 3 bars before it are silently skipped — no signal scan, no DB entry, no Telegram alert.

Your live DB has gaps corresponding to every reconnect event. The true signal frequency is higher than what the DB shows.

**Fix**: On reconnect, loop through all bar starts between `_last_scan_ts[tf]` and `now` for each TF, not just the current one.

---

### MED-6: CSV dedup seed reads **only today's file** — candles near UTC midnight can duplicate on same-day restart

**File**: `server.py:141–161`

```python
today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
csv_path = DATA_DIR / f"btc_1m_{today}.csv"
```

If the server restarts at 23:58 UTC, seeds from today's file, then runs until 00:03 UTC (now tomorrow), the dedup set `_csv_seen_ts` contains yesterday's timestamps. The UTC day rollover at line 179 clears `_csv_seen_ts` at 00:00 — but the 23:58–23:59 candles that were already seeded are now gone from the set. A subsequent restart shortly after midnight could re-write those candles.

---

### MED-7: `Asian session transform("first")` propagates before causal mask — fragile order dependency

**File**: `indicators.py:185–196`

```python
c["asian_high"] = c.groupby("utc_date")["asian_high"].transform("first")
c["asian_low"]  = c.groupby("utc_date")["asian_low"].transform("first")
# ...
pre_session = c["hour_utc"] < 8
c.loc[pre_session, "asian_high"] = np.nan
c.loc[pre_session, "asian_low"]  = np.nan
```

The `transform("first")` propagates the completed Asian range to ALL rows of that day, including pre-session (00:00–07:59 UTC) rows that could not have known the range yet. The `pre_session` mask on lines 194–196 then clears those values.

This works only because the mask runs immediately after. If a future developer reorders these lines (e.g., moves the mask to a "validation" function at the end of `enrich()`), look-ahead is silently reintroduced. SC6, SC7, SC20, and S14 would then show inflated backtest win rates.

**Fix**: Compute asian_high/asian_low using only bars from completed Asian sessions, not with a post-hoc mask on pre-populated values. Use a shift-based join instead of `transform`.

---

### MED-8: Backtest `compute_outcomes` uses **close price as outcome**, not the actual trading horizon exit

**File**: `backtest_full.py:83–103`

```python
exit_p = close_arr[end_1m - 1]   # close of the last bar in the horizon
win = exit_p > entry_px           # for UP signals
```

The "1h outcome" is defined as: price at the close of 1m bar `start_1m + 60`. This is the close of the 60th 1m bar after entry. But:

1. Entry is assumed at the **close** of the signal candle. In practice, you can only enter at the **open** of the next candle (or market price shortly after close). This creates a systematic best-case entry bias.
2. The 1h horizon counts 60 **1m bars** from entry, not 1 calendar hour. If there are any 1m data gaps, the "1h" exit is actually longer than 60 minutes.
3. No transaction costs, spread, or slippage are modeled. At BTC's typical 0.05–0.1% round-trip cost on Polymarket, a 53% win rate strategy (D1's actual) has negative expected value.

---

## 🔵 LOW ISSUES

---

### LOW-1: Streak uses **close-to-close direction**, not candle body color

**File**: `indicators.py:62–66`

```python
ret_dir = (c["close"] > close_prev) | close_prev.isna()
```

A candle with a **bearish body** (`close < open`) but a `close` above the previous candle's `close` is counted as UP (green) in the streak calculation. A trader visually counting "4+ green candles" on a TradingView chart would count by body color. The system's streak may disagree with the visual candle sequence.

Example: BTC rallies 0.01% on 4 consecutive candles, all opening higher than they close (bearish bodies, doji-like). Streak = +4 (UP). Visually: 4 red candles.

This misalignment between what the dashboard displays as "4+ green candles" and what a trader would count looking at the chart creates confusion and erodes trust in signals.

---

### LOW-2: `live_kelly()` assumes **1:1 payout** — underestimates required edge after costs

**File**: `signal_scanner.py:597–605`

```python
# Kelly: f* = p - q/b  (with b=1 for 1:1 payout)
kelly = max(0, p - q)   # equivalent to 2p - 1
```

In practice:
- Polymarket binary markets have 3–5% bid-ask spread → effective payout ~0.95:1
- BTC derivatives include funding, spread, slippage → effective payout ~0.93:1

At `b=0.95`, breakeven win rate = `q/b / (1 + q/b) ≈ 53.8%`. A strategy with 53% actual WR (D1) has **negative** expected value after costs, but `live_kelly()` returns a positive fraction (2×0.53−1=0.06). The function should accept a `payout` parameter.

---

### LOW-3: `db._conn.row_factory` set **at connection level** — side effect on concurrent paths

**File**: `db.py:272–273`, `db.py:284–285`

Multiple read methods call:
```python
self._conn.row_factory = sqlite3.Row
```

This permanently changes `row_factory` on the shared connection object. If a write call (`write_signal`, `write_candle_1m`) happens on another thread after a read method sets this, the write's `cursor.lastrowid` and other cursor attributes behave correctly — but any `fetchall()` on a write cursor would return `Row` objects instead of tuples. The `_lock` serializes access in practice, but the pattern is fragile and will cause subtle bugs if the locking strategy changes.

**Fix**: Set `row_factory` on the cursor, not the connection:
```python
cursor = self._conn.cursor()
cursor.row_factory = sqlite3.Row
```

---

### LOW-4: Backtest skips first `WARMUP_BARS=260` uniformly — **high-vol gate silently disabled for bars with NaN `rv_pct`**

**File**: `backtest_full.py:141`, `signal_scanner.py:116`

```python
# backtest_full.py
rows_list = df_enr.iloc[WARMUP_BARS:]

# signal_scanner.py
high_vol_regime = rv_pct is None or rv_pct > 85
```

In the backtest, if `rv_pct` is `NaN` at any bar beyond WARMUP_BARS (possible with data gaps), `_safe(rv_pct)` returns `None`, and `high_vol_regime` evaluates to `True` — meaning the gate is **active** (signal blocked). But for D1/D2 specifically:

```python
"not high-vol regime": not high_vol_regime,
```

If `high_vol_regime = True` (NaN treated as high-vol), the condition evaluates `False`, and D1/D2 **do not fire**. This is the conservative side (fewer signals), so it doesn't inflate win rates. But it means early backtest period bars with NaN rv_pct produce systematically fewer D1/D2 signals than a fully warmed engine — the fire rate stat is slightly understated.

---

### LOW-5: Telegram message hardcodes **`localhost:8080`** — never works for remote users

**File**: `server.py:245`

```python
f"\n🔗 View: http://localhost:8080/analytics"
```

Anyone receiving the Telegram alert on a phone or remote machine will get a link to `localhost` — which routes to their own device, not the server. This is dead link for every user except whoever is running the server locally.

**Fix**: Use a `SERVER_URL` config variable, defaulting to `http://localhost:8080` but overridable.

---

### LOW-6: `compute_verdicts.py` gate uses `wr_oos_1h` but column may be missing on first run

**File**: `compute_verdicts.py:39–47`

```python
wr_oos = row.get("wr_oos_1h") or 0.0
```

If `backtest_stats.csv` doesn't have a `wr_oos_1h` column (e.g., the walk-forward step was skipped), all strategies silently get `wr_oos=0.0` and are rejected. There is no validation that the input file contains the expected columns before the gate logic runs.

---

## SUMMARY TABLE

| ID | Sev | File(s) | Issue | One-Line Fix |
|---|---|---|---|---|
| CRIT-1 | 🔴 | `server.py:556`, `signal_scanner.py:391` | All sniper strength scores = 0 forever | Add sniper dispatch to `signal_strength_score` |
| CRIT-2 | 🔴 | `db.py:213` | `INSERT OR REPLACE` destroys 15m/1h outcomes when 4h fires | Use `INSERT OR IGNORE` + per-column `UPDATE` |
| CRIT-3 | 🔴 | `signal_scanner.py:270`, CSV | D16/D17 identical backtest results (822 fires each) | Delete D17 |
| CRIT-4 | 🔴 | `sniper_scanner.py:288,507`, CSV | SC7/S14 identical (280 fires each) | Delete S14 |
| CRIT-5 | 🔴 | `signal_scanner.py:42` | Design WR inflated 20–32pp vs actual backtest | Replace design_wr with backtest values |
| CRIT-6 | 🔴 | `signal_scanner.py:107`, `CLAUDE.md` | vol_low definition unknown at strategy discovery time | Find original notebook, reconcile and rerun backtest |
| HIGH-1 | 🟠 | `sniper_scanner.py:338,439` | S20/S32 identical (different claimed WRs = data error) | Delete S32 |
| HIGH-2 | 🟠 | `backtest_full.py` | Backtest on Bitstamp BTCUSD, live on Binance BTCUSDT | Re-backtest on Binance native data |
| HIGH-3 | 🟠 | `db.py:244` | `get_candles(1h, 500)` fetches only ~33 bars | Replace `* 4` with `* tf_minutes` |
| HIGH-4 | 🟠 | `sniper_scanner.py:159` | VWAP snipers don't check `vwap_valid` — fire at midnight | Add `vwap_valid == 1` to S1/S3/S8/S12/S17/S27/SC20 |
| HIGH-5 | 🟠 | `server.py:529` | Telegram lambda closure — all alerts send last signal's data | Add default args: `lambda s=sig, st=strength:` |
| HIGH-6 | 🟠 | `signal_scanner.py:42` | D6/D8 n=26–27 — Kelly bets 5× too large vs actual edge | Require n≥100 for Kelly; use conservative floor otherwise |
| MED-1 | 🟡 | `sniper_scanner.py:479,566` | SC4 fires ⊆ SC14 fires — always paired redundant alerts | Delete SC4 or add differentiating condition |
| MED-2 | 🟡 | `indicators.py:162` | `ma_dbl_touch_below` fires continuously during sustained downtrend | Gate on `close.shift(2) >= ma20.shift(2)` for freshness |
| MED-3 | 🟡 | `db.py:301` | Snipers get `color=None` in signals query | Fallback lookup in SNIPERS dict |
| MED-4 | 🟡 | `server.py:321` | MAE/MFE race condition — checkpoint can overwrite continuous updater | Take min/max inside lock before DB write |
| MED-5 | 🟡 | `data_engine.py:301` | Reconnect skips bars closed during disconnect | Loop all missed bar starts on reconnect |
| MED-6 | 🟡 | `server.py:141` | CSV dedup seed only reads today's file — midnight-boundary duplicates | Seed from last N days on startup |
| MED-7 | 🟡 | `indicators.py:185` | Asian range propagated before causal mask — fragile ordering | Compute asian range only for post-08:00 bars from the start |
| MED-8 | 🟡 | `backtest_full.py:83` | Outcome uses bar close as entry; no spread/cost modeled | Add slippage model; use next-bar open as entry |
| LOW-1 | 🔵 | `indicators.py:62` | Streak uses close-to-close, not candle body — visual mismatch | Document or switch to body-based streak |
| LOW-2 | 🔵 | `signal_scanner.py:597` | `live_kelly()` assumes 1:1 payout — wrong after trading costs | Add `payout` param, default 0.95 |
| LOW-3 | 🔵 | `db.py:272` | `row_factory` set at connection level — concurrent write side effect | Set on cursor, not connection |
| LOW-4 | 🔵 | `backtest_full.py:141` | NaN `rv_pct` beyond warmup → D1/D2 fire rate slightly understated | Add NaN check per bar in backtest |
| LOW-5 | 🔵 | `server.py:245` | Telegram link hardcoded to `localhost:8080` | Use `SERVER_URL` config var |
| LOW-6 | 🔵 | `compute_verdicts.py:39` | `wr_oos_1h` column assumed present — silent zero on missing | Validate input CSV columns before running gate |

---

## PRIORITY FIX ORDER

### Immediate — fix before trusting any live data or signal decisions

1. **CRIT-2** (`db.py`) — The `INSERT OR REPLACE` issue means your historical `outcome_1h` data is NULL for every signal that reached 4h. Every win-rate stat computed from the live DB is wrong. Fix this first or all future analysis is built on corrupted data.

2. **CRIT-1** (`server.py`, `signal_scanner.py`) — Every sniper strength is 0. Fix so that sniper signals have meaningful strength scores going forward.

3. **HIGH-5** (`server.py`) — One-line fix, no risk of regression. Multiple signals in one bar send wrong Telegram data.

### Short-term — fix before relying on Kelly bet sizes

4. **CRIT-3** — Delete D17 (or verify empirically that it differs from D16 on any real candle). The duplicate signal inflates position sizing.

5. **CRIT-4** — Delete S14 (SC7 covers the same signal). One entry removed from the SNIPERS dict.

6. **HIGH-1** — Delete S32 (identical to S20).

7. **CRIT-5 + CRIT-6** — Reconcile design win rates. Find the original discovery notebook. Determine the actual vol_low definition used at discovery time. Rerun the backtest. The 30pp gap between D1 design WR (85%) and actual (53%) means the sizing model is fundamentally wrong until this is resolved.

### Medium-term — correct the signal universe

8. **HIGH-4** — Add `vwap_valid` check to all VWAP-dependent snipers. Prevents false fires at UTC midnight.

9. **MED-2** — Fix `ma_dbl_touch_below` to only fire on fresh crossunders. All capitulation strategies (D13–D15, SC1, SC3, SC5, SC16) are affected.

10. **HIGH-2** — Re-backtest on Binance data. The Bitstamp source systematically diverges from the live data source.

11. **HIGH-3** — Fix `db.get_candles()` multiplier so the chart fallback serves a full history window.

### Ongoing — data quality and monitoring

12. **MED-5** — Implement proper reconnect backfill so missed signals are detected and logged.

13. **MED-3** — Fix sniper color lookup so the signals timeline renders correctly.

14. **MED-8** — Add a round-trip cost model to the backtest. A 53% WR strategy with 0.1% cost is unprofitable.

---

## THE CENTRAL UNRESOLVED QUESTION

**Which `vol_low` definition was used when the high win rates (D1=85%, D2=83%) were first discovered?**

The code has been changed at least once (from `vratio < 0.7` to `vrank < 30`). The backtest now shows D1/D2 at 53% WR — barely above breakeven. Either:

- **Option A**: The strategies were discovered with `vratio < 0.7` and genuinely had 85% WR under that definition. Switching to `vrank < 30` invalidated them. The live system is running signals that were never validated.

- **Option B**: The strategies were always computed with `vrank < 30` and the 85% WR came from a small, cherry-picked sample (n=41 for D1). The true distribution is 53% and the sample was lucky.

Either way, the strategy library needs a clean re-discovery pass on Binance data with the current, fixed codebase before real money is committed.
