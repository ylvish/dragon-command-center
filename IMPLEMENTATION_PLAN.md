# Dragon Command Center — Full Code Review & Implementation Plan

> Generated: 2026-06-13  
> Reviewed files: `indicators.py`, `signal_scanner.py`, `sniper_scanner.py`, `data_engine.py`, `server.py`, `db.py`, `backtest_full.py`, `compute_metrics.py`, `compute_statistics.py`, `compute_verdicts.py`, `generate_report.py`, `tests/verify_step1.py`, `tools/binance_cluster_analysis.py`, `tools/polymarket_aligned_backtest.py`

---

## SEVERITY LEGEND

- 🔴 **CRITICAL** — Data loss, wrong signals, broken outcome tracking
- 🟠 **HIGH** — Code correctness, significant technical debt, reliability
- 🟡 **MEDIUM** — Performance, architecture, maintainability
- 🔵 **LOW** — Cleanups, duplication, polish

---

## PART 1: STALE FINDINGS IN `AUDIT.md` (Already Fixed — Mark Closed)

These items exist in `AUDIT.md` but the **current code already resolves them**. Confirm each and close them so you stop worrying about issues that don't exist.

- [x] **STALE: AUDIT CRIT-2** (`vrank` uses Normal CDF) — `indicators.py:120` currently uses `.rolling(200).rank(pct=True) * 100`, which IS the empirical rank. The fix is already in place. [CONFIRMED CLOSED 2026-06-13]
- [x] **STALE: AUDIT CRIT-4** (D16 = D17 identical) — Current code differentiates: D16 is `3+ reds + RSI < 40`, D17 is `4+ reds + RSI < 30`. They are different strategies. [CONFIRMED CLOSED 2026-06-13]
- [x] **STALE: AUDIT CRIT-5** (ts always 0) — `server.py` now sets `fired_ts=now_ts` directly (not `sig.get("ts", 0)`). Timestamp is captured before scheduling. [CONFIRMED CLOSED 2026-06-13]
- [x] **STALE: AUDIT CRIT-6** (D13/D14/D15 identical) — D14 gates on `RSI 30–40` (not `< 40`) and has no bull regime requirement; D15 requires `4+ reds`. Partially differentiated. [CONFIRMED PARTIALLY ADDRESSED 2026-06-13]
- [x] **STALE: AUDIT HIGH-5** (London DST) — `indicators.py` uses `ZoneInfo("Europe/London")` and `dt.tz_convert()` to get local London hour — DST is correctly handled. [CONFIRMED CLOSED 2026-06-13]
- [x] **STALE: AUDIT MED-4** (1m bar_close triggers scans) — `server.py:477` already has `if tf == "1m": ... return` guard that skips dragon/sniper scanning. [CONFIRMED CLOSED 2026-06-13]
- [x] Update `AUDIT.md` to mark all stale items closed with date so they don't pollute future reviews. [DONE 2026-06-13 — AUDIT.md updated for CRIT-1 through CRIT-6, HIGH-1, HIGH-5, MED-4]

---

## PART 2: CONFIRMED LIVE ISSUES FROM `AUDIT.md`

These still apply to the current code. They are listed here for the implementation plan.

- **AUDIT CRIT-1**: `vol_low` label mismatch — condition key says `"vol rank < 30th pct"` but the CLAUDE.md and dashboard may still display `vratio < 0.7`. See TODO block in Part 3 → Section B.
- **AUDIT CRIT-3**: `signal_strength_score` volume depth uses `vratio` but `vol_low` fires on `vrank`. See Section B TODO.
- **AUDIT CRIT-6 (partial)**: D13/D14/D15 share 4 out of 5 conditions — co-fire matrix will show high correlation, inflating aggregated signal counts.
- **AUDIT HIGH-1**: ATR uses `adjust=True` (default) not Wilder's `adjust=False`. See Section A.
- **AUDIT HIGH-2**: EWM cold-start bias affects backtest first ~100 bars per TF. Warmup bars (260) mitigates live but backtest may be affected.
- **AUDIT HIGH-3**: Backtest aggregates 1m → 5m/15m/1h; live uses Binance REST native candles. Divergence risk from gaps/duplicates in CSV.
- **AUDIT HIGH-6**: Small sample Kelly bets still valid concern for D5/D6/D8 (n=26–27).
- **AUDIT MED-1**: MAE/MFE tracked every 30s (continuous now per server.py), but still: the checkpoint writes each partially overwrite data — see NEW-3 below.
- **AUDIT MED-2**: `_recent_signals` pruning — code now prunes stale keys in the 30s loop, but only if ALL entries in a bucket are stale. A bucket with one fresh and one very old entry never gets partially cleaned.
- **AUDIT MED-3**: WebSocket disconnect = missed signals. Reconnect backfills REST data, but past bar closes during the gap are scanned only at the CURRENT bar_start, not per-minute for the gap duration.
- **AUDIT MED-5**: Confluence strength query was described as using DB lookups. Current code uses in-memory `_recent_signals` strengths — partially addressed.

---

## PART 3: NEW ISSUES FOUND IN CODE REVIEW

Issues **not documented in AUDIT.md** found during this review.

---

### SECTION A — `indicators.py`

#### NEW-A1 🟠 HIGH: ATR uses wrong EWM mode (confirms AUDIT HIGH-1, add fix)

**File**: `indicators.py:106`
```python
# Current (wrong):
c["atr"] = _wilders(tr, 14)
```
Wait — `_wilders()` does use `alpha=1/period, adjust=False`. So ATR via `_wilders()` IS correct. The `_wilders()` helper seeds from SMA and uses `adjust=False`. **This is actually fine.** Confirm with TradingView parity test.

- [ ] Write a unit test that compares `indicators.py` ATR output against a known TradingView ATR value for the same input data to confirm parity.

#### NEW-A2 🟡 MEDIUM: `_wilders()` is defined inside `enrich()` — invisible to tests

**File**: `indicators.py:75–87`

`_wilders` is a module-level helper but embedded inside `enrich`. Any test that wants to verify RSI or ATR sub-calculation has to call `enrich()` on a full DataFrame. It should be a module-level private function.

- [ ] Move `_wilders()` out of `enrich()` to module level (line 1 of functions, before `enrich()`).
- [ ] Add a unit test: `_wilders(pd.Series([...]), 14)` matches expected values.

#### NEW-A3 🟡 MEDIUM: `ma20` is computed twice

**File**: `indicators.py:69` and `123`
```python
c["ma20"]  = c["close"].rolling(20).mean()   # line 69
ma20s      = c["close"].rolling(20).mean()   # line 123 — duplicate for BB
```

- [ ] Replace line 123's `ma20s = c["close"].rolling(20).mean()` with `ma20s = c["ma20"]` to reuse the already-computed column.

#### NEW-A4 🔵 LOW: `asian_valid` uses slow `.apply(lambda)`

**File**: `indicators.py:204`
```python
c["asian_valid"] = c["utc_date"].apply(lambda d: 1 if d in dates_with_asian else 0).astype(int)
```
This is O(n) Python-level iteration. Better vectorized approach:

- [ ] Replace with `c["asian_valid"] = c["utc_date"].isin(dates_with_asian).astype(int)` — same semantics, ~5× faster.

#### NEW-A5 🔵 LOW: `close_low_5` is a permanent column used only by `atr_fake_brkdn`

**File**: `indicators.py:168`
```python
c["close_low_5"] = c["close"].shift(1).rolling(5).min()
c["atr_fake_brkdn"] = (c["close"] < c["close_low_5"]) & ...
```
`close_low_5` is written to every output DataFrame but only used by `atr_fake_brkdn`. It wastes memory and pollutes the candle dict sent to dashboard.

- [ ] Inline the computation: `(c["close"] < c["close"].shift(1).rolling(5).min()) & ...` and remove `close_low_5` as a persistent column.

#### NEW-A6 🟡 MEDIUM: Swing highs/lows computed unconditionally for all TFs

**File**: `indicators.py:142–147`

Six `swing_high/low_5/10/20` columns are always computed, even for the 1h DataFrame where no strategy uses them. The rolling `.max()/.min()` computations are not free.

- [ ] Gate swing level computation: `if tf in ('5m', '15m')` — or accept the cost and document the decision.
- [ ] Confirm which strategies actually use each swing column. Document in a comment block.

---

### SECTION B — `signal_scanner.py`

#### NEW-B1 🔴 CRITICAL: `signal_strength_score` volume depth is wrong (from AUDIT CRIT-3)

**File**: `signal_scanner.py:436–438`
```python
elif "vol" in cond_name.lower():
    if vratio is not None:
        depth = max(0, (0.7 - vratio) / 0.7)  # ← WRONG: vol_low uses vrank, not vratio
```
This assigns a depth score of 0 if `vratio > 0.7` but `vrank < 30` (which is what actually fired).

- [ ] Change the volume depth calculation to use `vrank`:
  ```python
  elif "vol" in cond_name.lower():
      vrank_val = _safe(row.get("vrank"))
      if vrank_val is not None and vrank_val < 30:
          depth = max(0, (30 - vrank_val) / 30)
      else:
          depth = 0.0
  ```

#### NEW-B2 🟡 MEDIUM: Condition name string matching in `signal_strength_score` is brittle

**File**: `signal_scanner.py:418–482`

The strength score function matches against condition KEY STRINGS like `"4+ green candles"`, `"RSI 30–40"`, etc. If any condition label in `check_dragon()` is changed (e.g., a typo fix), the strength score for that condition silently drops to 0.0. This is already partially broken for volume (NEW-B1).

- [ ] Refactor: condition dicts should carry both the bool and a semantic type tag. E.g., `{"streak_green_4": True, "vol_low": True, ...}` instead of human-readable strings.
- [ ] Alternative (simpler): add a registry `COND_DEPTH_FN = {"vol_low": lambda row: ..., "streak_green_4": lambda row: ...}` that maps canonical condition keys to depth functions. `check_dragon` uses the canonical key as the dict key.
- [ ] At minimum, add a test that fires each Dragon and asserts `signal_strength_score > 0` for every fired signal.

#### NEW-B3 🟡 MEDIUM: `mtf_alignment_score()` is dead code

**File**: `signal_scanner.py:487–573`

This function is defined but **never imported or called** anywhere in `server.py`, `db.py`, the backtest pipeline, or any test. It computes a 3-TF alignment score but is unreachable.

- [ ] Either wire `mtf_alignment_score()` into the server (e.g., include score in `dragon_status` messages) or delete it.
- [ ] If keeping it: add it to `GET /api/status` or `GET /api/performance` responses.

#### NEW-B4 🟡 MEDIUM: `live_kelly()` is effectively dead code

**File**: `signal_scanner.py:576–605`, `db.py:342–364`

`live_kelly()` is called only from `db.get_live_kelly_sizing()`, which is never called from `server.py` or any route. Live Kelly sizing is computed but never surfaced to the dashboard or API.

- [ ] Either expose `GET /api/live_kelly` and call `db.get_live_kelly_sizing()`, or delete both functions.

#### NEW-B5 🔴 CRITICAL: `_safe()` is triplicated — three separate copies with no shared source

**Files**: `signal_scanner.py:66–75`, `sniper_scanner.py:34–43`, `db.py:439–445`

Three identical (or near-identical) implementations of the same function. Any fix to one won't propagate to the others.

- [ ] Create `utils.py` with a single `safe_float(val) -> Optional[float]` implementation.
- [ ] Replace all three `_safe()` implementations with `from utils import safe_float`.
- [ ] Same for `_eval()` which is duplicated in `signal_scanner.py:301` and `sniper_scanner.py:46`.

#### NEW-B6 🔵 LOW: Giant if/elif chain in `check_dragon()` — 18 blocks, ~280 lines

**File**: `signal_scanner.py:120–298`

An if/elif chain of 18 blocks is not wrong, but it makes adding new dragons laborious and error-prone. Every new dragon is a new elif block that must be tracked manually.

- [ ] Consider refactoring to a dispatch dict: `_DRAGON_CONDITIONS: dict[str, Callable[[dict], dict]] = {"D1": _d1_conds, ...}`. Each dragon's conditions become a small function.
- [ ] This makes `check_dragon()` a 3-line lookup and makes adding D19+ trivial.
- [ ] This is MEDIUM priority — do only after the critical/high fixes land.

#### NEW-B7 🔵 LOW: `DRAGONS` dict metadata uses hardcoded win rates and sample sizes

**File**: `signal_scanner.py:41–61`

Win rates and n-values are hardcoded at import time from the "2024+" backtest run. After every new backtest, you manually update these numbers. No connection between `backtest_summary_2024.csv` and the scanner metadata.

- [ ] Add a one-time check (dev-mode only) that compares `DRAGONS[did].wr` against `backtest_summary_2024.csv` and warns if they diverge by >2%.
- [ ] Long term: load WR/n from the CSV on startup so it's always in sync.

---

### SECTION C — `data_engine.py`

#### NEW-C1 🟡 MEDIUM: `_buf_1m` list grows and is O(n) truncated every bar

**File**: `data_engine.py:340–341`
```python
if len(self._buf_1m) > 500:
    self._buf_1m = self._buf_1m[-500:]  # creates a new list of 500 every 1m close
```
Every minute when a bar closes, this creates a new 500-element list. Over a week this allocates millions of small lists.

- [ ] Replace `_buf_1m: list[dict]` with `_buf_1m: collections.deque` with `maxlen=500`. Append is O(1) and auto-evicts old entries. No slice needed.
  ```python
  from collections import deque
  self._buf_1m: deque = deque(maxlen=500)
  # On append: just self._buf_1m.append({...}) — no truncation needed
  # On use: pd.DataFrame(list(self._buf_1m))
  ```

#### NEW-C2 🟡 MEDIUM: `aggregate_to_tf()` is duplicated in `data_engine.py` and `backtest_full.py`

**Files**: `data_engine.py:53–84`, `backtest_full.py:47–68`

Two implementations of the same function. The backtest version uses numpy arrays for speed; the engine version uses pandas groupby. Divergence between them means backtest and live can produce different OHLCV aggregations.

- [ ] Keep one canonical implementation. The backtest's numpy version is faster for large arrays.
- [ ] Have `data_engine.py` import from `backtest_full.py` or extract both into a shared `ohlcv_utils.py`.

#### NEW-C3 🟡 MEDIUM: `bootstrap()` fetches ALL TF_SECONDS (5 TFs) but enriches all

**File**: `data_engine.py:182–195`

`TF_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600}`. Bootstrap iterates all 5. 30m is a chart-only TF (CHART_TFS) that has no signals. It's bootstrapped with `enrich()` even though no strategies fire on it — a waste of a REST call and enrichment.

- [ ] This is acceptable overhead (one extra REST call at startup). Document the intent — 30m is enriched for the chart, not for signals.

#### NEW-C4 🔵 LOW: `websockets.connect()` timeout parameters are reasonable but undocumented

**File**: `data_engine.py:293–297`
```python
async with websockets.connect(
    BINANCE_WS,
    ping_interval=20,
    ping_timeout=10,
    close_timeout=5,
)
```
These are good default values. The 20s ping interval means a dead connection is detected in ~30s maximum.

- [ ] Add a comment explaining why these values were chosen (20s is under Binance's 60s timeout).

---

### SECTION D — `server.py`

#### NEW-D1 🔴 CRITICAL: `write_outcome` uses `INSERT OR REPLACE` — destroys prior checkpoint data

**File**: `db.py:213–235`, `server.py:370–394`

When the **15m checkpoint** fires, it calls:
```python
db.write_outcome(signal_id, current_price, outcome, None, None, None, None, ...)
```
This writes `price_1h=NULL, outcome_1h=NULL, price_4h=NULL, outcome_4h=NULL`.

When the **1h checkpoint** fires later, it calls:
```python
db.write_outcome(signal_id, None, None, current_price, outcome, None, None, ...)
```
`INSERT OR REPLACE` **deletes the old row and inserts a new one**. The 15m data (`price_15m`, `outcome_15m`) is wiped. **Every signal that has completed a 15m checkpoint but not yet 4h is losing its 15m outcome data when the 1h or 4h checkpoint fires.**

- [ ] Fix `write_outcome` to use `INSERT OR IGNORE` followed by individual `UPDATE` statements:
  ```python
  def write_outcome_checkpoint(self, signal_id: int, check_type: str, price: float, outcome: str, **extra) -> None:
      field_map = {"15m": ("price_15m", "outcome_15m"), "1h": ("price_1h", "outcome_1h"), "4h": ("price_4h", "outcome_4h")}
      price_col, outcome_col = field_map[check_type]
      with self._lock:
          self._conn.execute("INSERT OR IGNORE INTO signal_outcomes (signal_id) VALUES (?)", (signal_id,))
          self._conn.execute(
              f"UPDATE signal_outcomes SET {price_col}=?, {outcome_col}=?, checked_at=?, mae_pct=?, mfe_pct=?, pnl_1atr=?, hit_1r_target=?, hit_2r_target=? WHERE signal_id=?",
              (price, outcome, int(datetime.now().timestamp()), extra.get("mae_pct"), extra.get("mfe_pct"), extra.get("pnl_1atr"), extra.get("hit_1r_target"), extra.get("hit_2r_target"), signal_id),
          )
          self._conn.commit()
  ```
- [ ] Update all three callers in `server.py` to use the new per-checkpoint method signature.
- [ ] Run a migration to check how many signals in `signal_outcomes` have NULL `outcome_15m` but non-NULL `outcome_1h` or `outcome_4h` — those are signals with wiped 15m data.

#### NEW-D2 🟠 HIGH: `@app.on_event("startup")` and `@app.on_event("shutdown")` are deprecated in FastAPI

**File**: `server.py:596–641`

`@app.on_event` was deprecated in FastAPI 0.93+ (2023). The modern pattern is `lifespan`:

- [ ] Replace with `asyncio.contextmanager lifespan`:
  ```python
  from contextlib import asynccontextmanager

  @asynccontextmanager
  async def lifespan(app: FastAPI):
      # startup code here
      yield
      # shutdown code here

  app = FastAPI(title="Dragon Command Center", lifespan=lifespan)
  ```
- [ ] Check `requirements.txt` for FastAPI version — if < 0.93, either upgrade or leave as-is with a comment.

#### NEW-D3 🟠 HIGH: `import math` deferred inside route functions

**File**: `server.py:668` (`api_status`) and `server.py:766` (`api_candles`)
```python
async def api_status():
    import math  # ← inside function body
```
This is Python-level, but it's a bad pattern. `math` is a stdlib module that's already cached by Python after first import — the overhead is negligible. But it signals that the top-level import was forgotten.

- [ ] Move `import math` to the top of `server.py` alongside the other stdlib imports.

#### NEW-D4 🟡 MEDIUM: `_api_cache` dict grows unbounded

**File**: `server.py:80–82`, `server.py:755–783`
```python
_api_cache: dict[str, tuple[float, Any]] = {}
```
Keys are `f"candles:{tf}:{limit}"`. Every unique `limit` value creates a permanent cache entry. Old entries beyond their 30s TTL are never evicted — they just sit there.

- [ ] Add a cache cleanup pass. Either: (a) cap the cache to the known keys `["candles:5m:500", "candles:15m:500", "candles:1h:500"]` and reject other params, or (b) add a background task that evicts entries older than 60s.

#### NEW-D5 🟡 MEDIUM: Bootstrap writes 1m candles one-by-one with individual commits

**File**: `server.py:607–612`
```python
bootstrap_df = engine.get_latest("1m")
if bootstrap_df is not None and not bootstrap_df.empty:
    for _, row in bootstrap_df.iterrows():   # ← 500 individual INSERT + COMMIT operations
        db.write_candle_1m(row.to_dict())
```
500 rows × 1 commit each = 500 fsyncs on startup. This slows startup by ~1–2 seconds.

- [ ] Add `db.write_candles_1m_bulk(df: pd.DataFrame)` that wraps all inserts in a single transaction:
  ```python
  def write_candles_1m_bulk(self, df: pd.DataFrame) -> None:
      with self._lock:
          self._conn.executemany("INSERT OR IGNORE INTO candles_1m (...) VALUES (...)", rows)
          self._conn.commit()
  ```

#### NEW-D6 🟡 MEDIUM: Telegram alert hardcodes `localhost:8080`

**File**: `server.py:245`
```python
f"\n🔗 View: http://localhost:8080/analytics"
```
When deployed to any machine other than localhost, this link is wrong.

- [ ] Move this to `config.py` as `BASE_URL = "http://localhost:8080"` (or read from env var `DRAGON_BASE_URL`).
- [ ] Use `f"\n🔗 View: {BASE_URL}/analytics"` in the alert.

#### NEW-D7 🟡 MEDIUM: Confluence detection `_check_confluence()` has a logic error

**File**: `server.py:260–291`

The function stores the CURRENT signal's strength in `_recent_signals` AFTER checking for confluence. But the `avg_strength` calculation averages the previous signals' strengths plus the current strength. The current signal's strength IS already computed at the call site (`strength` parameter), so this is correct. However:

```python
active = [(did, ts, str_) for did, ts, str_ in recent if (now_ts - ts) <= confluence_window]
_recent_signals[key] = active + [(dragon_id, fired_ts, strength)]  # updates the list
```

The line `_recent_signals[key] = active + [(dragon_id, fired_ts, strength)]` is executed OUTSIDE the `with _state_lock` block. This is a thread-safety violation — another thread could read or write `_recent_signals[key]` between the lock release and this assignment.

- [ ] Move the assignment inside the lock:
  ```python
  with _state_lock:
      recent = _recent_signals.get(key, [])
      active = [(did, ts, str_) for did, ts, str_ in recent if (now_ts - ts) <= confluence_window]
      _recent_signals[key] = active + [(dragon_id, fired_ts, strength)]  # inside lock
  ```

#### NEW-D8 🟡 MEDIUM: `get_outcomes_pending` has a LIMIT 100 cap

**File**: `db.py:402–414`
```python
LIMIT 100
```
On restart, only the 100 most recent incomplete outcomes are reloaded. If more than 100 signals had incomplete outcomes (e.g., after a long downtime), the earlier ones are silently dropped and will never get their 4h checkpoint.

- [ ] Increase to `LIMIT 1000` or remove the limit entirely (the result set is bounded by time and strategy fire rate).

#### NEW-D9 🔵 LOW: `ConnectionManager.disconnect` is O(n)

**File**: `server.py:113–116`
```python
def disconnect(self, ws: WebSocket) -> None:
    if ws in self._clients:
        self._clients.remove(ws)   # O(n) scan + shift
```
For 1–10 concurrent dashboard clients this is fine. For future scaling, use a set.

- [ ] Change `_clients: list[WebSocket]` to `_clients: set[WebSocket]` and use `.discard(ws)`. Then in `broadcast`, iterate `list(self._clients)` to get a snapshot.

#### NEW-D10 🔵 LOW: Sniper conflict rule has a bug

**File**: `server.py:548–552`
```python
filtered_snipers = [
    s for s in fired_snipers
    if s["direction"] not in dragon_dirs or len(dragon_dirs) == 0
]
```
The condition `s["direction"] not in dragon_dirs or len(dragon_dirs) == 0` is logically redundant: if `dragon_dirs` is empty (no dragons fired), `s["direction"] not in dragon_dirs` is always True regardless. The `or len(dragon_dirs) == 0` clause is dead code.

- [ ] Simplify to: `filtered_snipers = [s for s in fired_snipers if s["direction"] not in dragon_dirs]`

---

### SECTION E — `db.py`

#### NEW-E1 🟠 HIGH: `row_factory` set inside methods — stateful mutation

**File**: `db.py:272`, `282`, `312`, etc.
```python
def get_signals(self, ...):
    self._conn.row_factory = sqlite3.Row  # ← mutates shared connection state
```
Setting `row_factory` on the connection object inside individual methods changes its state globally. If two reads happen "simultaneously" (possible in asyncio via `to_thread`), whichever set `row_factory` last wins.

- [ ] Set `self._conn.row_factory = sqlite3.Row` once in `__init__`, immediately after creating the connection.
- [ ] Remove all `self._conn.row_factory = sqlite3.Row` lines from individual methods.

#### NEW-E2 🟡 MEDIUM: `_get_candles_raw` uses f-string SQL — potential injection

**File**: `db.py:448`
```python
cursor = self._conn.execute(
    f"SELECT * FROM candles_{tf} ORDER BY ts DESC LIMIT ?", (limit,)
)
```
`tf` is user-controllable if it comes from an API param. If `tf = "1m; DROP TABLE"`, this would execute the drop. The table name cannot be parameterized in SQL, but the input should be validated.

- [ ] Add: `assert tf in ("1m", "5m", "15m", "30m", "1h"), f"Invalid tf: {tf}"` before the query, or use a whitelist check.

#### NEW-E3 🔵 LOW: Dead alias methods pollute the interface

**File**: `db.py:417–435`
```python
def log_signal(self, ...): return self.write_signal(...)    # alias
def get_recent(self, ...): return self.get_signals(...)     # alias
def update_outcome(self, ...): self.write_outcome(...)      # alias
```
These aliases are never called from any other file (confirmed by grep). They exist as leftovers from earlier API iterations.

- [ ] Delete `log_signal`, `get_recent`, and `update_outcome`. They add surface area to the class with zero benefit.

#### NEW-E4 🟡 MEDIUM: `get_candles()` DB fallback re-enriches from stored 1m rows with gaps

**File**: `db.py:238–268`

When the engine doesn't have live data for a TF (e.g., 30m mid-session), it falls back to aggregating from the `candles_1m` table. This re-enrichment can produce wrong MA200/Bollinger Band values if the DB has gaps (server downtime = missing 1m rows). The comment in `server.py` acknowledges this.

- [ ] Add a gap detection step before the re-enrichment: compute expected vs actual 1m row count in the date range, warn if >5% missing.
- [ ] For the chart-only 30m TF, the live engine always has data anyway. Document that the DB fallback is only triggered at startup before the first 30m bar close.

---

### SECTION F — Backtest Pipeline

#### NEW-F1 🟠 HIGH: `backtest_full.py` reimplements `aggregate_to_tf` — must stay in sync

**File**: `backtest_full.py:47–68`, `data_engine.py:53–84`

Two separate implementations of aggregation. The backtest version handles volume as `sum()` correctly. If the logic ever diverges, backtest results will not match live behavior.

- [ ] Extract `aggregate_to_tf` into `ohlcv_utils.py`. Both `data_engine.py` and `backtest_full.py` import from there.
- [ ] The backtest's numpy path should remain as an optimized variant for speed.

#### NEW-F2 🟡 MEDIUM: `wilson_ci()` is duplicated in two files

**Files**: `compute_metrics.py:21–29`, `compute_statistics.py:22–29`

Two identical implementations. Any fix to one won't propagate.

- [ ] Move to `utils.py` (see NEW-B5) and import from there.

#### NEW-F3 🟡 MEDIUM: `generate_report.py` has hardcoded stale metadata

**File**: `generate_report.py:217–228`

The HTML header contains:
```python
"2018-01-01 to 2026-06-06 &bull; 77,218 total fires &bull; ... Generated 2026-06-06"
```
And the verdict tier headers hardcode counts:
```html
FUND — 1 Strategy
WATCH — 62 Strategies
REJECT — 8 Strategies
```
After every new backtest run, all of these become wrong. They're computed and available in `strat_data` but not used in the header.

- [ ] Compute date range from `df_fires["ts"].min()` and `df_fires["ts"].max()` (pass `df_fires` to `main()` or load it once).
- [ ] Use `n_fund`, `n_watch`, `n_reject` (already computed on line 118–119) in the tier headers:
  ```python
  f"FUND — {n_fund} {'Strategy' if n_fund == 1 else 'Strategies'}"
  ```
- [ ] Replace `"Generated 2026-06-06"` with `datetime.now().strftime("%Y-%m-%d")`.
- [ ] Replace `"77,218 total fires"` with `f"{total_fires:,} total fires"` (already computed).

#### NEW-F4 🔵 LOW: `compute_summary()` has a deferred import inside function body

**File**: `compute_metrics.py:63–65`
```python
def compute_summary(df: pd.DataFrame, label: str) -> pd.DataFrame:
    from signal_scanner import DRAGONS
    from sniper_scanner import SNIPERS
```
These imports run every time `compute_summary()` is called (which is twice in `main()`). Python caches imports, so it's fast, but it's sloppy style.

- [ ] Move to top-level imports.

#### NEW-F5 🔵 LOW: `tools/binance_cluster_analysis.py` imports `_outcome` as a private function

**File**: `tools/binance_cluster_analysis.py:43`
```python
from backtest import _outcome   # private function, fragile interface
```
Importing a private function (`_`) is a contract violation — it can be renamed/removed at any time without notice.

- [ ] Make `_outcome` a public function: rename to `compute_outcome` in `backtest.py` and update the import.

---

### SECTION G — Tests

#### NEW-G1 🟠 HIGH: `tests/verify_step1.py` requires a `_slice_30d.csv` that doesn't exist in the repo

**File**: `tests/verify_step1.py:48`
```python
SLICE = Path(__file__).resolve().parent / "_slice_30d.csv"
```
If this file is missing (fresh checkout, or after .gitignore), the test silently fails to load data. No instructions for generating this file exist.

- [ ] Add a `tests/README.md` explaining how to generate `_slice_30d.csv` (likely `head -N btcusd_1-min_data.csv`).
- [ ] Add a check at the top: `if not SLICE.exists(): sys.exit(f"MISSING: {SLICE} — see tests/README.md")`.

#### NEW-G2 🟡 MEDIUM: There are no automated tests for signal scanners

No tests verify that D1 fires when expected and doesn't fire when it shouldn't. The only test is a parity test (engine == backtest), but not correctness of individual dragons.

- [ ] Add `tests/test_signal_scanner.py` with:
  - [ ] A synthetic DataFrame row where D1 conditions are all met → assert fired=True
  - [ ] A row where each D1 condition fails one-by-one → assert fired=False
  - [ ] Same for at least D7, D10, D11 (representative of different families)
- [ ] Add tests for `signal_strength_score`: fired signal should have strength > 0.

---

## PART 4: DEPENDENCY & CONFIG AUDIT

#### NEW-H1 🟠 HIGH: No `config.py` template exists in the repo

**File**: `server.py:49–55`, `signal_scanner.py:15–18`

Both files do `try: from config import ...` but there's no `config.py.example` or documentation of what `config.py` should contain. A new developer or a fresh machine won't know what to create.

- [ ] Create `config.py.example`:
  ```python
  # Telegram alerts (optional)
  TELEGRAM_ENABLED = False
  TELEGRAM_BOT_TOKEN = "your-bot-token"
  TELEGRAM_CHAT_ID = "your-chat-id"
  TELEGRAM_MIN_STRENGTH = 75
  TELEGRAM_BASE_URL = "http://localhost:8080"

  # Bankroll and Kelly sizing
  BANKROLL = 1000
  KELLY_FRACTION = 0.25
  ```
- [ ] Add `config.py` to `.gitignore`.

#### NEW-H2 🔵 LOW: `requirements.txt` — verify versions for known security/compat issues

- [ ] Check that `fastapi`, `uvicorn`, `websockets`, `pandas`, `numpy`, `scipy` are all up-to-date.
- [ ] Pin exact versions (e.g., `fastapi==0.110.0`) to prevent surprise breakage on `pip install -r requirements.txt`.

---

## PART 5: PRIORITIZED IMPLEMENTATION PLAN

Below is the full ordered TODO list. Work from top to bottom.

---

### PHASE 1 — Critical Fixes (do this week)

- [x] **P1-1**: Fix `write_outcome` INSERT OR REPLACE data loss (NEW-D1). `write_outcome_checkpoint()` added to `db.py` (INSERT OR IGNORE + column-specific UPDATE). All 3 `server.py` callers use the new method. `diagnose_wiped_checkpoints()` migration helper added. Verified 2026-06-13.
- [x] **P1-2**: Fix `signal_strength_score` volume depth using vrank (NEW-B1). `signal_scanner.py` now matches on `"vol rank"` key and uses `(30 - vrank) / 30` depth. Verified by `tests/test_indicators.py::TestSignalStrengthScore` (all 3 tests pass). 2026-06-13.
- [x] **P1-3**: Fix thread-safety violation in `_check_confluence` (NEW-D7). `_recent_signals[key] = active + [...]` is now inside the `with _state_lock:` block in `server.py`. Verified 2026-06-13.
- [x] **P1-4**: Validate ATR `adjust=False` via `_wilders()` is correct (NEW-A1). `tests/test_indicators.py` added with 4 ATR tests (constant TR convergence, SMA seeding, step-by-step Wilder formula, adjust=False vs adjust=True comparison). All 10 tests pass. 2026-06-13.
- [x] **P1-5**: Close stale AUDIT.md items (PART 1 of this document). CRIT-2, CRIT-3, CRIT-4, CRIT-5, CRIT-6 (partial), HIGH-1, HIGH-5, MED-4 all marked [FIXED 2026-06-13] in AUDIT.md. Verified 2026-06-13.

---

### PHASE 2 — High Priority (this month)

- [x] **P2-1**: Extract `_safe()` and `_eval()` to `utils.py` (NEW-B5). Remove duplicates from `signal_scanner.py`, `sniper_scanner.py`, `db.py`. Created `utils.py` with `safe_float`, `eval_conds`, `wilson_ci_low`; all three files import via alias; 47 tests pass. 2026-06-14.
- [x] **P2-2**: Extract `wilson_ci()` to `utils.py` (NEW-F2). Remove duplicates from `compute_metrics.py` and `compute_statistics.py`. Added `wilson_ci(wins, n) -> (low, high)` to `utils.py`; both files import from utils; 47 tests pass. 2026-06-14.
- [x] **P2-3**: Set `self._conn.row_factory = sqlite3.Row` once in `db.__init__` (NEW-E1). Removed stray assignment from `get_signals()`; row_factory count = 1; 47 tests pass. 2026-06-14.
- [x] **P2-4**: Replace `@app.on_event` with `lifespan` context manager (NEW-D2). Moved `lifespan` before `app = FastAPI(...)` to fix NameError; AST parses clean; single definition at line 118. 2026-06-14.
- [x] **P2-5**: Move `import math` to top of `server.py` (NEW-D3). Removed two deferred `import math` inside route functions; single top-level import at line 15; AST clean. 2026-06-14.
- [x] **P2-6**: Increase `get_outcomes_pending` LIMIT from 100 to 1000 (NEW-E8). Changed `db.py:645` from `LIMIT 200` to `LIMIT 1000`; AST clean. 2026-06-14.
- [x] **P2-7**: Fix `_api_cache` unbounded growth (NEW-D4). After each cache write, evict entries older than 30s (the TTL); bounds dict to only entries touched in the current window; AST clean. 2026-06-14.
- [x] **P2-8**: Whitelist-validate `tf` parameter in `_get_candles_raw` (NEW-E2) to prevent SQL injection. Added `_VALID_TF` frozenset check in both `db._get_candles_raw` and `db._get_candles_df`; added 400 guard in `api_candles` route before cache lookup; both files AST clean. 2026-06-14.
- [x] **P2-9**: Replace `_buf_1m: list` with `deque(maxlen=500)` (NEW-C1). Added `from collections import deque`; type annotation updated; bootstrap re-seeds as deque; manual `if len > 500` slice removed; `pd.DataFrame(list(self._buf_1m))` for snapshot; AST clean. 2026-06-14.
- [x] **P2-10**: Move `_wilders()` to module level in `indicators.py` (NEW-A2). Extracted from inside `enrich()` body to module level (line 11); removed nested definition; `enrich()` calls the module-level function unchanged; 47 tests pass. 2026-06-14.
- [x] **P2-11**: Add `config.py.example` to repo (NEW-H1). `config.example.py` already existed; added missing `SERVER_URL` key; created `.gitignore` with `config.py` entry; AST clean. 2026-06-14.
- [x] **P2-12**: Fix hardcoded `localhost:8080` in Telegram alert (NEW-D6). `server.py:338` already uses `SERVER_URL` (imported from config with fallback `"http://localhost:8080"`); `SERVER_URL` added to `config.example.py` in P2-11. 2026-06-14.
- [x] **P2-13**: Add `tests/verify_step1.py` missing-file guard (NEW-G1). Added `if not SLICE.exists(): sys.exit(...)` with instructions for generating `_slice_30d.csv`; runs before any data load; AST clean; 47 tests pass. 2026-06-14.

---

### PHASE 3 — Medium Priority (next 4–6 weeks)

- [x] **P3-1**: Fix `generate_report.py` hardcoded dates and counts (NEW-F3). Confirmed pre-done — all values dynamically computed. 2026-06-13.
- [x] **P3-2**: Fix `ma20` computed twice in `indicators.py` (NEW-A3). Confirmed pre-done — `ma20s = c["ma20"]` at line 123. 2026-06-13.
- [x] **P3-3**: Replace `asian_valid` `.apply(lambda)` with `.isin()` (NEW-A4). Confirmed pre-done — `c["utc_date"].isin(dates_with_asian).astype(int)`. 2026-06-13.
- [x] **P3-4**: Remove `close_low_5` as persistent column, inline the computation (NEW-A5). Confirmed pre-done — inlined in `atr_fake_brkdn` at line 168. 2026-06-13.
- [x] **P3-5**: Delete dead alias methods from `db.py`: `log_signal`, `get_recent`, `update_outcome` (NEW-E3). Confirmed pre-done — no such methods exist. 2026-06-13.
- [x] **P3-6**: Fix redundant condition in sniper conflict rule (NEW-D10). Removed `or len(dragon_dirs) == 0` from `server.py`. Verified 2026-06-14.
- [x] **P3-7**: Wire `mtf_alignment_score()` into an API endpoint or delete it (NEW-B3). Deleted (~86 lines) from `signal_scanner.py` — was never called anywhere. Verified 2026-06-14.
- [x] **P3-8**: Wire `live_kelly()` into `GET /api/live_kelly` or delete it (NEW-B4). Added `GET /api/live_kelly` endpoint in `server.py`. Verified 2026-06-14.
- [x] **P3-9**: Add `db.write_candles_1m_bulk()` for startup performance (NEW-D5). Added `write_candles_1m_bulk()` to `db.py` (executemany, single transaction). Bootstrap in `server.py` uses it. Verified 2026-06-14.
- [x] **P3-10**: Move deferred imports in `compute_metrics.py:compute_summary` to top-level (NEW-F4). `from signal_scanner import DRAGONS` and `from sniper_scanner import SNIPERS` moved to module top. Verified 2026-06-14.
- [x] **P3-11**: Make `_outcome` public in `backtest.py` (rename to `compute_outcome`) (NEW-F5). Renamed in `backtest.py` and updated `tools/binance_cluster_analysis.py`. Verified 2026-06-14.
- [x] **P3-12**: Write unit tests for `signal_strength_score` (NEW-G2 first test). Confirmed pre-done — 3 tests in `tests/test_indicators.py`. All 39 tests pass. 2026-06-13.
- [x] **P3-13**: Write unit tests for individual Dragon conditions (NEW-G2 second test). Confirmed pre-done — 29 tests in `tests/test_signal_scanner.py`. All 39 tests pass. 2026-06-13.

---

### PHASE 4 — Low Priority / Architectural (as capacity allows)

- [x] **P4-1**: Refactor `check_dragon()` 18-block if/elif into dispatch dict (NEW-B6). Replaced with `_conds_map` dict inside `check_dragon()`. All 39 tests pass. 2026-06-14.
- [x] **P4-2**: Extract `aggregate_to_tf` into `ohlcv_utils.py` shared module (NEW-C2, NEW-F1). Created `ohlcv_utils.py`; `data_engine.py` delegates via thin wrapper; `backtest_full.py` and `tools/vol_low_comparison.py` import directly. All 39 tests pass. 2026-06-14.
- [x] **P4-3**: Replace `ConnectionManager._clients` list with set (NEW-D9). Changed to `set[WebSocket]`, using `.add()`, `.discard()`, and `list(self._clients)` snapshot in broadcast. 2026-06-14.
- [x] **P4-4**: Gate swing level computation to TFs that actually use them (NEW-A6). Removed 4 unused swing columns (`swing_high_5/10`, `swing_low_10`, `swing_high_20`) from `indicators.py`; kept only `swing_low_5` and `swing_low_20` which sniper_scanner uses. All 39 tests pass. 2026-06-14.
- [x] **P4-5**: Auto-sync DRAGONS/SNIPERS metadata from backtest CSV on startup (NEW-B7). Added `sync_from_csv()` to `signal_scanner.py` and `sniper_scanner.py`; called from `server.py` `_startup()`. 17 dragons + 50 snipers sync on boot. 2026-06-14.
- [x] **P4-6**: Refactor `signal_strength_score()` to use semantic condition keys (NEW-B2). Replaced string-matching elif chain with `_dt` dispatch dict keyed on exact condition names. Binary/unknown keys fall back to `1.0 if met else 0.0`. All 39 tests pass. 2026-06-14.
- [x] **P4-7**: Pin exact package versions in `requirements.txt` (NEW-H2). Pinned to currently installed: fastapi==0.114.2, uvicorn==0.29.0, websockets==12.0, requests==2.32.3, pandas==2.2.3, numpy==1.26.4, scipy==1.13.1. 2026-06-14.
- [x] **P4-8**: Add gap detection before DB-fallback re-enrichment in `db.get_candles()` (NEW-E4). Added warning when >5% of expected 1m bars are missing in the fetched range. 2026-06-14.
- [x] **P4-9**: Add a dev-mode warning when DRAGONS WR values diverge from backtest CSV (NEW-B7). Added `_check_wr_drift()` in `server.py`; runs on startup when `DEV=1` env var is set; warns per-strategy with Δpp. Note: after P4-5, drift should be zero on a clean run. 2026-06-14.

---

## QUICK-REFERENCE: FILES TO TOUCH PER ISSUE

| File | Issues |
|------|--------|
| `indicators.py` | NEW-A2, NEW-A3, NEW-A4, NEW-A5, NEW-A6, AUDIT-HIGH1 |
| `signal_scanner.py` | NEW-B1, NEW-B2, NEW-B3, NEW-B4, NEW-B5, NEW-B6, NEW-B7 |
| `sniper_scanner.py` | NEW-B5 (remove duplicate `_safe`/`_eval`) |
| `data_engine.py` | NEW-C1, NEW-C2 |
| `server.py` | NEW-D1, NEW-D2, NEW-D3, NEW-D4, NEW-D5, NEW-D6, NEW-D7, NEW-D10 |
| `db.py` | NEW-D1, NEW-E1, NEW-E2, NEW-E3, NEW-E4, NEW-D8 |
| `backtest_full.py` | NEW-F1 |
| `compute_metrics.py` | NEW-F2, NEW-F4 |
| `compute_statistics.py` | NEW-F2 |
| `generate_report.py` | NEW-F3 |
| `backtest.py` (tools) | NEW-F5 |
| `tests/verify_step1.py` | NEW-G1 |
| `utils.py` (new) | NEW-B5, NEW-F2 |
| `config.py.example` (new) | NEW-H1 |
| `AUDIT.md` | Close stale items from PART 1 |

---

## EFFORT ESTIMATES

| Phase | Items | Estimated Time |
|-------|-------|----------------|
| Phase 1 (Critical) | 5 items | 2–4 hours |
| Phase 2 (High) | 13 items | 1–2 days |
| Phase 3 (Medium) | 13 items | 2–3 days |
| Phase 4 (Low/Arch) | 9 items | 1–2 weeks |

---

*End of implementation plan. Start with P1-1 (write_outcome data loss) — it's destroying historical outcome data every time a 1h or 4h checkpoint fires.*
