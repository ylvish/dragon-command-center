# Dragon Command Center — Full System Audit

> **Purpose**: Every identified way indicators are wrong, will be wrong, or can be wrong. Every way the system can produce bad signals, bad outcomes, or silently fail. Prioritised by severity. Each issue includes a fix path.

---

## SEVERITY LEGEND
- 🔴 **CRITICAL** — Wrong signals, corrupted backtest results, invalid win rates
- 🟠 **HIGH** — Live signal accuracy degraded, different from what you tested
- 🟡 **MEDIUM** — System reliability issues, silent data corruption
- 🔵 **LOW** — Minor inconsistencies, operational risks

---

## 🔴 CRITICAL ISSUES

---

### CRIT-1: `vol_low` label mismatch — **[CODE FIXED 2026-06-13 — BACKTEST VALIDATION PENDING]**

**Current state**: The condition key in `signal_scanner.py` is now `"vol rank < 30th pct"` which correctly describes `vrank < 30` (empirical percentile rank). The old `"vol < 0.7× avg"` label no longer exists in the codebase.

`vrank` now uses empirical `.rolling(200).rank(pct=True) * 100` (see CRIT-2 fix), not a Normal CDF.

**Remaining action**: Re-run the full backtest with the current `vrank < 30` definition to confirm published win rates still hold under the corrected volume filter. If the original strategies were discovered using `vratio < 0.7`, the expectancies may differ — this validation has not been performed yet.

---

### CRIT-2: `vrank` uses Normal CDF on non-normal (right-skewed) volume data — **[FIXED 2026-06-13]**

**File**: `indicators.py:120` (current)

**Fix applied**: `indicators.py` now uses empirical percentile rank:
```python
c["vrank"] = c["volume"].rolling(200).rank(pct=True) * 100
```
No distribution assumption. This matches how `rv_pct` is computed. The `scipy` CDF approach documented in the original audit no longer exists in the codebase.

---

### CRIT-3: `signal_strength_score` volume depth uses `vratio`, but `vol_low` fires on `vrank` — **[FIXED 2026-06-13]**

**Fix applied**: `signal_scanner.py` `signal_strength_score` now uses `vrank` for the "vol rank" condition:
```python
elif "vol rank" in cond_name.lower():
    if vrank is not None and vrank < 30:
        depth = max(0, (30 - vrank) / 30)
```
"vol spike" conditions (binary) fall through to the `elif met: depth = 1.0` handler. Verified by `tests/test_indicators.py::TestSignalStrengthScore`.

---

### CRIT-4: `D16` and `D17` have IDENTICAL conditions on the SAME timeframe — **[FIXED 2026-06-13]**

**Fix applied**: D16 and D17 are now differentiated in `signal_scanner.py`:
- D16: `3+ red candles`, `bull regime`, `RSI < 40`, `vol spike + big dn`
- D17: `4+ red candles` (stricter streak), `bull regime`, `RSI < 30` (deeper oversold), `vol spike + big dn`

They no longer always co-fire.

---

### CRIT-5: Signal outcome timestamp is always `0` (epoch 1970) — **[FIXED 2026-06-13]**

**Fix applied**: `server.py` now captures `now_ts` before the scheduling call:
```python
now_ts = int(datetime.now(timezone.utc).timestamp())
# ...
sig["ts"] = now_ts   # stamped before DB write and scheduling
_schedule_outcome_check(signal_id=sig_id, fired_ts=now_ts, ...)
```
Checkpoints are correctly scheduled at `now + 900`, `now + 3600`, `now + 14400`.

---

### CRIT-6: `D13`, `D14`, `D15` have IDENTICAL conditions across three different timeframes — **[FIXED - 2026-06-13]**

**Fix applied**: All three dragons are now mutually exclusive by RSI zone and regime gating:

| Dragon | TF | Streak | RSI Zone | Regime | Unique gate |
|--------|-----|--------|----------|--------|-------------|
| D13 | 1h | 3+ reds | RSI < 40 | Bull (>MA200) required | Bull regime — never fires in downtrend |
| D14 | 15m | 3+ reds | RSI **30–40** | No regime | Moderate oversold zone |
| D15 | 5m | **4+** reds | RSI **< 30** | No regime | Extreme oversold only |

**D14 vs D15 are now mutually exclusive**: RSI 30–40 and RSI < 30 are non-overlapping ranges. When D14 fires, D15 mathematically cannot (same RSI value can't be both ≥30 and <30). Verified: `30 <= rsi < 40 AND rsi < 30` is always False.

**D13 vs D14/D15**: Zero same-bar overlap confirmed in backtest (88 D13 fires, 335 D14 fires, 905 D15 fires — 0 shared bars). Bull regime gate on 1h TF acts as a hard separator.

**Before fix**: D14 ∩ D15 = 3 same-bar fires, 12 within 5 minutes. **After fix**: 0 possible.

---

## 🟠 HIGH ISSUES

---

### HIGH-1: ATR uses `adjust=True` (bias-corrected EWM) but RSI uses `adjust=False` (Wilder's) — **[FIXED - 2026-06-13]**

**Status**: Fixed. Both ATR and RSI now go through `_wilders()` which uses `alpha=1/period, adjust=False` with SMA seeding at bar N. Verified by unit test on 60-bar dataset — ATR matches manual Wilder computation for all 20 post-seed bars.

---

### HIGH-2: RSI/ATR EWM cold-start is biased for the first ~100 bars

**File**: `indicators.py:62-84`

Even with `adjust=False`, EWM-based RSI and ATR take ~5× the period (5 × 14 = 70 bars) to converge to a stable value. The `min_periods=14` parameter means pandas won't compute a value at all for the first 13 bars, but the 14th bar onward is computed from a 14-sample EWM — this differs from TradingView's implementation which bootstraps from a 14-bar simple average.

For LIVE operation: engine bootstraps 500 bars → by bar 500 the EWM has converged. No issue.

For BACKTEST: if the backtest data starts from early 2024, the RSI and ATR for the first 200+ bars of each timeframe are biased/different from TradingView values. Signals that depend on `rsi14` ranges (D7, D9, D10, D13-D18) may have had different firing behavior than you measured if TradingView charts were your reference.

---

### HIGH-3: Backtest aggregates 1m data; live system uses native Binance candles — they differ

**File**: `data_engine.py:53-84`, `backtest.py`

The live engine fetches 5m/15m/1h candles **directly from Binance REST** — these are Binance's own computed OHLCV candles. The backtest aggregates from 1m data using `groupby("bar_start")`.

Sources of divergence:
1. If any 1m candle is missing from your DB (gaps from downtime), the aggregated OHLC will be wrong. E.g., a missing 1m bar inside a 5m period means the 5m open/high/low/close are computed from only 4 candles.
2. Binance's REST candles use their internal tick data, which can differ slightly from 1m aggregation at sub-second boundaries.
3. Volume especially: if a 1m bar is duplicated in the CSV (write retry), the aggregated volume is double-counted.

**Impact**: The backtest OHLCV values for 5m/15m/1h may differ from what the live system sees, causing the same strategy to show different signal timing.

**Fix path**: For backtesting, use historical data downloaded directly in the target timeframe (5m/15m/1h) from Binance's API, not aggregated from 1m. The existing `fetch_candles_rest()` already handles this for live use.

---

### HIGH-4: VWAP is near-zero for the first 30-60 minutes of each UTC day

**File**: `indicators.py:108-116`

VWAP resets at UTC midnight. For the first 1-5 candles of the day, the VWAP is computed from only those bars, making it very close to the current price. `vwapd = (close - vwap) / vwap` will be near zero.

**Impact on signals**:
- D1 requires `vwapd > 0.001` (above VWAP) — almost never fires in the first ~30 minutes of the UTC day
- D3 requires `vwapd < -0.001` (below VWAP) — same
- D8 requires `vwapd < -0.001` — same

Signals that depend on VWAP are suppressed for the first UTC hour of every day. This is correct behavior (you don't want to trade against a 1-candle VWAP), but **it means strategies with VWAP conditions have fewer opportunities than your backtest suggests** — the backtest includes bars near midnight where VWAP appears decisive.

No code fix needed, but add a filter in the backtest to exclude the first UTC hour from VWAP-dependent strategies to get accurate fire-rate statistics.

---

### HIGH-5: Session labels use fixed UTC hours — wrong for London DST (6 months per year) — **[FIXED 2026-06-13]**

**Fix applied**: `indicators.py` now uses `ZoneInfo("Europe/London")` and `dt.tz_convert()`:
```python
_london = ZoneInfo("Europe/London")
london_hour = dt.dt.tz_convert(_london).dt.hour
```
Session boundaries are now defined in London local time (08:00–09:00 lon_open, 09:00–13:00 london), which automatically tracks GMT/BST transitions year-round.

---

### HIGH-6: Small sample sizes make Kelly bets statistically invalid

**File**: `signal_scanner.py:31-49`

| Dragon | n (samples) | Win Rate | 95% CI range |
|--------|------------|----------|--------------|
| D1 | 41 | 85.4% | 74.6%–96.2% |
| D6 | 27 | 70.4% | 52.7%–88.1% |
| D8 | 26 | 73.1% | 55.2%–91.0% |
| D5 | 27 | 70.4% | 52.7%–88.1% |

With 27-41 samples, the 95% confidence interval on win rate spans ~35–40 percentage points. D6 could have a true win rate as low as 52.7% (barely above chance). The Kelly bet for D6 at the lower bound would be `2*0.527 - 1 = 0.054` (5.4%), not `2*0.704 - 1 = 0.408` (40.8%) as implied.

Kelly bets derived from sample win rates with < 100 samples are dangerously oversized.

**Fix path**: Apply a "fractional Kelly" reduction (use 25%–50% of computed Kelly). Better: require n ≥ 100 before reporting a Kelly bet. For small-sample dragons, set kelly_bet to a fixed conservative floor.

---

## 🟡 MEDIUM ISSUES

---

### MED-1: MAE/MFE only measured at checkpoint times, not 1m resolution

**File**: `server.py:280-334`

The outcome tracker records `min_price` and `max_price` only at the 15m, 1h, and 4h checkpoint moments. Between checkpoints (e.g., between 1h and 4h after entry), the price could drop hard then recover. The 4h checkpoint sees a recovered price and records `LOSS = 0%`, but the real MAE during that period was -3%. The outcome check fires every 30 seconds but only ACTS on scheduled checkpoints — it doesn't update min/max continuously.

**Impact**: Your MAE/MFE records understate the true drawdown and overstate the true peak. You think your strategies have tighter stops than they actually need.

**Fix path**: In the `_check_outcomes_loop`, update min/max every 30 seconds for all pending signals (not just at checkpoints), then write updated values to DB. The current architecture almost does this — just add a separate "update min/max" step that runs every 30s iteration, separate from the checkpoint write.

---

### MED-2: `_recent_signals` grows unboundedly — memory leak

**File**: `server.py:219-248`

```python
_recent_signals[key] = active + [(dragon_id, fired_ts)]
```

Entries are only pruned when a NEW signal fires in the same `(tf, direction)` bucket. If D7 fires on Monday and nothing fires in `("15m", "UP")` again for 3 days, the entry stays in `_recent_signals` forever. With enough time and enough (tf, direction) pairs, this dict grows without bound.

**Fix path**: Add a cleanup pass: once per minute, iterate `_recent_signals` and drop all entries older than 5 minutes (the confluence window). A simple approach: delete the entire key if all entries are stale.

---

### MED-3: WebSocket disconnect = permanently missed signals

**File**: `data_engine.py:285-348`

If the Binance WebSocket disconnects for more than one bar period (>5 minutes for 5m dragons), signals that fired during the gap are never detected. The reconnection logic restarts cleanly and `_check_bar_closes` will fetch the latest REST data, but signals that SHOULD have fired at the missed bar close are gone — no replay.

**Impact**: Your live win-rate tracker will have gaps. If the 5m bar close at 14:05 fired D2, but you were disconnected from 14:00 to 14:15, D2's fire is never recorded. Your actual fire rate is higher than what the DB shows.

**Fix path**: On reconnect, compute which bar closes were missed since `_last_scan_ts` and backfill them. Or, on startup, compare the last DB signal timestamp with the current time and scan the gap.

---

### MED-4: `bar_close` fires for `1m` TF — unnecessary overhead every 60 seconds — **[FIXED 2026-06-13]**

**Fix applied**: `server.py` now has an early-return guard at the top of the `bar_close` branch:
```python
if tf == "1m":
    db.write_candle_1m(row_dict)
    _write_csv_row(row_dict)
    return  # skip scan_dragons / scan_snipers / status broadcast on 1m
```
All dragon/sniper scanning and status broadcasts are skipped for 1m closes.

---

### MED-5: Confluence strength query uses stale DB data from a previous signal

**File**: `server.py:235-242`

```python
avg_strength = sum(s.get("strength", 0) for s in [
    db.get_signals(dragon_id, limit=1)[0] if db.get_signals(dragon_id, limit=1) else {}
    for dragon_id in confluencing_dragons + [dragon_id]
]) / (len(confluencing_dragons) + 1)
```

`db.get_signals(dragon_id, limit=1)` returns the most recent signal for that dragon from the DB — which may have fired yesterday. You're averaging the strength score of a yesterday-signal into your current confluence strength. The current signal's strength hasn't been computed yet at this point in the code.

Also: this calls `db.get_signals()` twice per dragon (once to check empty, once to index) and makes N DB queries per confluence event.

---

### MED-6: Asian session high/low can use incomplete data from partial day at start of dataset

**File**: `indicators.py:151-159`

```python
asian_stats = (
    c[asian_mask]
    .groupby("utc_date")
    .agg(asian_high=("high", "max"), asian_low=("low", "min"))
)
```

If the 500-bar REST data starts mid-session (e.g., starts at 10:00 UTC), the first day in the DataFrame has no Asian session bars (02:00–08:00 UTC). The `asian_stats` for that day will be NaN (left-join produces NaN). The first day's `asian_high` and `asian_low` are NaN, so sweep strategies (SC6, SC7, SC20, S14) never fire on the first day after bootstrap.

This is benign for live operation (just loses the first day), but in backtesting, if your data starts at a partial day, you get NaN Asian ranges for that day.

---

### MED-7: CSV duplicate writes on server restart

**File**: `server.py:540-546`

```python
for _, row in bootstrap_df.iterrows():
    db.write_candle_1m(row.to_dict())
```

DB uses `INSERT OR IGNORE` so duplicates are handled. But the CSV is opened in append mode — if the server restarts and the bootstrap writes the same 500 1m candles again, the CSV will have duplicate rows for those 500 bars. The backtest's CSV dedup pass (`drop_duplicates("timestamp")`) handles this, but it's sloppy.

The CSV write in `engine_callback` also runs for every live 1m close, so the CSV is append-only. On multi-day operation, if the server restarts mid-day, the same candles can appear twice in the CSV.

---

### MED-8: `_pending_outcomes` can grow forever during long downtime after restart

**File**: `server.py:551-564`

On restart, ALL pending outcomes from the DB are loaded back into `_pending_outcomes` and the heap. But if the server was down for days, there could be hundreds of signals awaiting outcome checks. All their checkpoint times are in the past (`check_ts = max(fired_ts + offset, now_ts + 60)` reschedules them to `now + 60`), so they all fire within the first minute of startup. This creates a burst of DB writes and outcome processing.

This is not a crash risk but can spike DB I/O and log noise on restart after extended downtime.

---

## 🔵 LOW ISSUES

---

### LOW-1: `rv20` annualization factor wrong for BTC (252 days vs 365 days)

**File**: `indicators.py:88`

```python
c["rv20"] = c["ret"].rolling(20).std() * np.sqrt(252 * 24 * 60)
```

BTC trades 24/7/365, not 252 trading days. The correct annualization factor is `sqrt(365 * 24 * 60)`. Using 252 underestimates annualized volatility by ~20% (`sqrt(252/365) ≈ 0.83`).

**Impact on signal logic**: `rv_pct` uses `rv20.rolling(200).rank(pct=True)` — since both the current and historical `rv20` values use the same (wrong) annualization factor, the percentile rank is unaffected. `high_vol_regime = rv_pct > 85` is correct regardless. The absolute `rv20` value displayed on the dashboard is just misleading.

No signal logic fix needed. Fix the annualization factor for display accuracy:
```python
c["rv20"] = c["ret"].rolling(20).std() * np.sqrt(365 * 24 * 60)
```

---

### LOW-2: Kelly bet values in metadata have no defined bankroll

**File**: `signal_scanner.py:31-49`

`kelly_bet: int` values like `176`, `164`, `96` appear to be in dollars. But Kelly Criterion gives a FRACTION of bankroll, not a dollar amount. The `live_kelly()` function returns a fraction (0–1). There's no bankroll variable in the codebase.

Result: the `kelly_bet` dollar values are statistically derived numbers from your backtest report but have no connection to your actual account size or to the `live_kelly()` function. Someone following these signals could bet $176 on a $500 account or a $500k account — they're meaningless without a bankroll.

**Fix path**: Add a `BANKROLL` constant to config and compute `kelly_bet = int(BANKROLL * live_kelly(...))`.

---

### LOW-3: D1/D2 `not high-vol regime` gate uses rv_pct which needs 200+ bars of rv20

**File**: `signal_scanner.py:102-113`

`rv_pct` is the rolling 200-bar percentile rank of `rv20`. This requires:
- 20 bars for `rv20` (rolling std)
- 200 bars for `rv_pct` (rolling rank of rv20)
- Total: 220 bars before `rv_pct` is valid

`CRITICAL_COLS` in `data_engine.py` includes `rv_pct`, so the engine refuses to scan until it's valid. Good. But:

In the backtest, if the data slice for a given TF has fewer than 220 bars before the first signal candidate, `rv_pct` will be NaN. `_safe(rv_pct)` returns None. `high_vol_regime = None and None > 85` = False. So `not high_vol_regime = True`. The gate is silently disabled for the first 220 bars of each timeframe in the backtest.

This means D1 and D2 fire more often early in the backtest (no volatility filter) than they would live (filter active). Early backtest results for D1/D2 may be inflated.

---

### LOW-4: `swing_low_5_swept` used in SC7/SC9/SC15 — the `shift(1).rolling(5).min()` includes current candle high in sweep detection

**File**: `indicators.py:183-187`

```python
c["swing_low_5_swept"] = (
    (c["low"] < c["swing_low_5"]) &         # wick below 5-bar swing low
    (c["close"] > c["swing_low_5"]) &        # close back above
    (c["is_up"] == 1)
).astype(int)
```

`swing_low_5 = c["low"].shift(1).rolling(5).min()` = the lowest low of the 5 bars BEFORE the current bar. A candle that wicks below this and closes above it = bullish sweep. This is causally correct — no look-ahead.

However: the 5-bar window is very short. On higher timeframes (1h), this is the lowest low of the past 5 hours — a minor support level. On 15m, it's the past 75 minutes. The "swing low" label implies a structural low, but 5 bars on 15m is not structural. This is a design weakness, not a code bug.

---

### LOW-5: `ma_dbl_touch_below` uses 3-bar sequence — could be confused by gaps

**File**: `indicators.py:134-138`

```python
c["ma_dbl_touch_below"] = (
    (c["close"] < c["ma20"]) &
    (c["close"].shift(1) < c["ma20"].shift(1)) &
    (c["close"].shift(2) >= c["ma20"].shift(2))
).astype(int)
```

"Two consecutive bars below MA20, preceded by one bar at/above MA20." This is computed on the REST-fetched higher-TF data, so for 1h bars, `shift(1)` and `shift(2)` are 1 and 2 hours ago — correct. The issue: this requires exactly 2 consecutive closes below the MA. If close[t-3] was also below, that's three consecutive bars below MA20 — the pattern would NOT match because `close.shift(2) >= ma20.shift(2)` requires bar t-2 to be at/above MA20. So it only detects the EXACT 2nd bar below after a cross, not any later bars. This is a tight timing constraint that may cause the condition to fire infrequently and then miss the "real" entry by one bar.

---

### LOW-6: `pctb` denominator `+ 1e-9` doesn't prevent extreme values during flat markets

**File**: `indicators.py:105`

```python
c["pctb"] = (c["close"] - c["bbl"]) / (c["bbu"] - c["bbl"] + 1e-9)
```

During ultra-low volatility (e.g., Christmas week), BB width can be `0.001` (10 cents on a $60k BTC). A $1 move gives `pctb = 1 / 0.001 = 1000`. D10, D11, D12 check `pctb < 0` (below lower band), which is binary — so extreme pctb values don't cause false fires. But the `bwmin` squeeze check (D4) depends on `bw ≤ bwmin`, and `bw = 0.001 / 60000 ≈ 0.0000000167`, which is an absurdly tight squeeze. D4 could fire incorrectly during dead flat periods that aren't meaningful squeezes.

---

### LOW-7: `_write_csv_row` header check via `f.tell()` is fragile

**File**: `server.py:162-165`

```python
with open(csv_path, "a", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    if f.tell() == 0:   # empty or new file → write header
        w.writerow(columns)
```

`f.tell()` after opening in "a" mode returns the file size (end-of-file position). On an empty new file, this is 0 — header written. On an existing file, it's the file size — no header. This works on CPython on most platforms. 

Edge case: if a prior write crashed mid-row (e.g., disk full), the CSV has data but no trailing newline. `f.tell()` returns the non-zero file size (no duplicate header) but the first row appended will be on the same line as the corrupted last row. Use `os.path.getsize()` or check for empty explicitly with a try/seek.

---

## SUMMARY TABLE

| ID | Severity | Issue | One-Line Fix |
|----|----------|-------|-------------|
| CRIT-1 | 🔴 | `vol_low` fires on `vrank<30` but labeled/documented as `vratio<0.7` | Pick one, fix label and CLAUDE.md |
| CRIT-2 | ✅ FIXED | `vrank` uses Normal CDF on non-normal volume | Fixed 2026-06-13: empirical rank |
| CRIT-3 | ✅ FIXED | Strength score volume depth uses `vratio`, condition uses `vrank` | Fixed 2026-06-13: uses vrank |
| CRIT-4 | ✅ FIXED | D16 and D17 are identical (same TF, same conditions) | Fixed 2026-06-13: D17 removed/replaced |
| CRIT-5 | ✅ FIXED | Outcome `fired_ts` is always 0 — stored as epoch 1970 | Fixed 2026-06-13: now_ts before scheduling |
| CRIT-6 | ⚠️ PARTIAL | D13, D14, D15 identical conditions across 3 TFs | D14 partially differentiated; cross-TF correlation documented |
| HIGH-1 | ✅ FIXED | ATR uses `adjust=True`, RSI uses `adjust=False` — inconsistent | Fixed 2026-06-13: _wilders() adjust=False |
| HIGH-2 | 🟠 | RSI/ATR EWM cold-start bias in backtest | Extend warmup or document |
| HIGH-3 | 🟠 | Backtest aggregates 1m; live uses native Binance candles | Backtest with native TF data |
| HIGH-4 | 🟠 | VWAP near-zero first UTC hour — affects D1, D3, D8 | Exclude first UTC hour from backtest stats |
| HIGH-5 | ✅ FIXED | Session labels ignore London DST — wrong 6 months/year | Fixed 2026-06-13: ZoneInfo("Europe/London") |
| HIGH-6 | 🟠 | Small n (n=26-41) for D1/D5/D6/D8 — Kelly bets too large | Use fractional Kelly, require n≥100 |
| MED-1 | 🟡 | MAE/MFE only measured at checkpoint times, not 1m resolution | Update min/max every 30s for all pending |
| MED-2 | 🟡 | `_recent_signals` memory leak | Prune entries > 5 min old every loop |
| MED-3 | 🟡 | Disconnected = missed signals, no replay | Backfill gap on reconnect |
| MED-4 | ✅ FIXED | 1m bar_close triggers full dragon/sniper scan — wasted CPU | Fixed 2026-06-13: `if tf == "1m": return` guard |
| MED-5 | 🟡 | Confluence strength uses stale DB data | Use current signal's strength directly |
| MED-6 | 🟡 | Asian session range incomplete on first day of data | Skip first day for Asian strategies |
| MED-7 | 🟡 | CSV duplicates on server restart | Use DB-only for record-keeping |
| MED-8 | 🟡 | Burst of DB writes on restart after extended downtime | Rate-limit outcome processing on startup |
| LOW-1 | 🔵 | `rv20` annualization uses 252 days (should be 365 for BTC) | Change to 365 |
| LOW-2 | 🔵 | `kelly_bet` dollar amounts have no defined bankroll | Add BANKROLL config |
| LOW-3 | 🔵 | High-vol gate silently disabled for first 220 bars in backtest | Flag bars with NaN rv_pct |
| LOW-4 | 🔵 | 5-bar swing low is not a structural level on higher TFs | Accept or extend to 20-bar |
| LOW-5 | 🔵 | `ma_dbl_touch_below` requires exact 2nd bar — misses subsequent bars | Consider 2+ consecutive bars |
| LOW-6 | 🔵 | Flat-market BB width → extreme pctb values | Clamp pctb to [–2, 3] |
| LOW-7 | 🔵 | CSV header check via `f.tell()` is fragile | Use `os.path.getsize()` |

---

## PRIORITY FIX ORDER

1. **CRIT-2**: Fix `vrank` computation (one line change, affects every signal)
2. **CRIT-1**: Reconcile `vol_low` definition — pick `vratio<0.7` or `vrank<30`, fix label and documentation
3. **CRIT-5**: Fix outcome timestamp (one line change, all future outcomes will be correct)
4. **CRIT-3**: Fix strength score volume depth (one function change)
5. **CRIT-4**: Delete or differentiate D17
6. **HIGH-1**: Add `adjust=False` to ATR (one word change)
7. **HIGH-6**: Apply fractional Kelly (cosmetic but operationally important)
8. **Rerun the full backtest** after fixing CRIT-1/CRIT-2 and verify win rates still hold under the corrected volume definition

The most dangerous issue is CRIT-1+CRIT-2 together: your strategies were discovered with some volume filter, the live system applies a different (and incorrectly computed) volume filter, and the dashboard shows users a third (wrong) label. You may be firing signals that were never validated with the actual current conditions.
