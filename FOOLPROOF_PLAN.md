# Dragon Command Center — Foolproof & State-of-the-Art Plan

> Written: 2026-06-14
> Status: Plan only — nothing implemented yet.
> Purpose: Roadmap for making the system fully resilient, self-monitoring, and production-grade.

---

## PRIORITY LEGEND

- 🔴 **High** — Significant reliability or safety impact, low effort
- 🟡 **Medium** — Meaningful improvement, moderate effort
- 🟢 **Low** — Nice-to-have, higher complexity

---

## CATEGORY 1: Resilience & Recovery

### 1.1 🔴 Auto-Restart on Windows (NSSM)

**Problem:** The server currently requires manually running `run.bat`. If it crashes, nobody restarts it. If Windows reboots, it stays dead.

**Solution:** Install the server as a Windows service using NSSM (Non-Sucking Service Manager — free, no install needed).

**What it does:**
- Auto-starts the server when Windows boots
- Auto-restarts the process within seconds if it crashes
- Logs stdout/stderr to `data/nssm.log`
- No more manual `run.bat`

**Implementation steps:**
1. Download `nssm.exe` and place in the project folder
2. Run once: `nssm install DragonServer "path\to\.venv\Scripts\uvicorn.exe" "server:app --host 0.0.0.0 --port 8080"`
3. Set working directory: `nssm set DragonServer AppDirectory "path\to\code"`
4. Set log file: `nssm set DragonServer AppStdout "data\nssm.log"`
5. Run: `nssm start DragonServer`

**Files affected:** None (external tool setup only)

---

### 1.2 🔴 Backfill Summary Telegram Notification

**Problem:** After a restart, `_backfill_reconnect` silently replays missed bars and scans for signals. You have no idea what fired while you were offline unless you check the analytics page.

**Solution:** After backfill completes, send a Telegram message summarising what happened.

**Example message:**
```
🔄 Dragon server back online.
Offline gap: 3h 12m
Bars replayed: 36 × 5m | 12 × 15m | 3 × 1h
Signals fired during gap:
  🐉 D7 fired at 02:14 UTC — UP — $67,420
  🐉 D10 fired at 04:00 UTC — UP — $66,980
No Snipers fired.
```

**Implementation steps:**
1. In `data_engine.py`, modify `_backfill_reconnect` to return a summary dict: `{tf: bars_replayed, signals_fired: [...]}`
2. In `server.py`, after the engine starts, hook into a new `'backfill_complete'` callback event
3. In `engine_callback`, handle `event_type == 'backfill_complete'` — format and send Telegram message
4. Reuse existing `_send_telegram_alert` infrastructure; add a `send_telegram_raw(text)` helper for freeform messages

**Files affected:** `data_engine.py`, `server.py`

---

### 1.3 🟡 Watchdog Thread

**Problem:** The Binance WebSocket can go stale silently — the connection stays open but stops sending messages (e.g. Binance-side issue, NAT timeout). The existing ping/pong timeout catches most cases but not all.

**Solution:** A lightweight watchdog that checks `engine._last_tick["ts"]` every 60 seconds. If no tick has arrived in 90 seconds, it forces the WebSocket to close, triggering the existing auto-reconnect logic.

**Implementation steps:**
1. Add a `_start_watchdog()` method to `BinanceDataEngine`
2. Run as a daemon thread alongside the engine thread
3. Every 60s: compare `time.time()` to `self._last_tick.get("ts", 0)`
4. If age > 90s and `self._running`: call `asyncio.run_coroutine_threadsafe(ws.close(), self._loop)` to force disconnect
5. Log a warning: `"Watchdog: no tick in 90s — forcing WS reconnect"`

**Files affected:** `data_engine.py`

---

### 1.4 🟡 `/health` Dead-Man's Switch (Windows Task Scheduler)

**Problem:** The `/health` endpoint exists and returns `"ok"` or `"stale"` — but nothing is watching it. If the server goes down at 2am you won't know until morning.

**Solution:** A Windows Task Scheduler job that hits `/health` every 5 minutes and sends a Telegram alert if the response is `"stale"` or the connection is refused.

**Implementation steps:**
1. Create `watchdog.py` in the project root — a small script that calls `http://localhost:8080/health` and sends a Telegram if unhealthy
2. In Windows Task Scheduler: create a task, trigger every 5 minutes, action = `python watchdog.py`
3. `watchdog.py` reads `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` from `config.py`

**`watchdog.py` logic (pseudocode):**
```python
try:
    r = requests.get("http://localhost:8080/health", timeout=5)
    data = r.json()
    if data["status"] != "ok":
        send_telegram(f"⚠️ Dragon server STALE — WS age: {data['ws_age_seconds']}s")
except ConnectionRefusedError:
    send_telegram("🔴 Dragon server is DOWN — connection refused")
```

**Files affected:** New `watchdog.py`

---

## CATEGORY 2: Signal Confidence & Edge Monitoring

### 2.1 🟡 CUSUM Change-Point Detector

**Problem:** A dragon can silently stop working — its live win rate decays from the backtest value but nothing alerts you. You keep trusting D4's 71% backtest WR while the live WR is running 40%.

**Solution:** Run a CUSUM (Cumulative Sum) test on each dragon's rolling live outcomes. When the test statistic crosses a threshold, flag the dragon as "degraded" in analytics and optionally pause its Telegram alerts.

**How CUSUM works here:**
- For each WIN, add `log(p / (1-p))` to a running sum (where `p` = backtest WR)
- For each LOSS, add `log((1-p) / p)`
- If the sum drops below `-threshold` (e.g. -5), the dragon has degraded significantly
- Reset the sum when the dragon recovers

**Implementation steps:**
1. Add `cusum_state` table to `db.py`: `(dragon_id, cusum_value, status, updated_at)`
2. After each outcome is written (`db.write_outcome_checkpoint`), update the CUSUM value for that dragon
3. In `analytics.html`, add a "Status" column to the All Signals table: 🟢 Active / 🟡 Watch / 🔴 Degraded
4. In `server.py`, if a dragon's status flips to Degraded, send a Telegram alert

**Files affected:** `db.py`, `server.py`, `analytics.html`

---

### 2.2 🟢 Bayesian Posterior per Dragon

**Problem:** "3/4 = 75% WR" on 4 live signals looks great but is statistically meaningless. A dragon with 4 signals has the same displayed confidence as one with 400.

**Solution:** Maintain a Beta distribution per dragon, seeded from the backtest WR as a prior, updated with each live WIN/LOSS. Display credible intervals instead of raw percentages.

**How it works:**
- Prior: `Beta(α, β)` where `α = backtest_wr * N_prior` and `β = (1 - backtest_wr) * N_prior` (N_prior = 50, representing confidence in the backtest)
- Each WIN: `α += 1`. Each LOSS: `β += 1`
- Posterior mean: `α / (α + β)`
- 95% credible interval: use `scipy.stats.beta.ppf([0.025, 0.975], α, β)`
- Display: `D7: 61.2% [52.4% – 69.8%]` — the interval shrinks as more signals come in

**Implementation steps:**
1. Add `get_bayesian_wr(dragon_id)` to `db.py` — queries wins/losses and computes posterior
2. Expose via `GET /api/performance` (add `bayes_wr`, `bayes_low`, `bayes_high` fields)
3. In `analytics.html`, show the interval in the All Signals table as a small range bar under the WR badge

**Files affected:** `db.py`, `server.py`, `analytics.html`

---

### 2.3 🟢 Multi-Horizon Outcome Tracking

**Problem:** Each signal currently gets one outcome checkpoint at its own TF (e.g. D7 on 15m checks the next 15m candle). You don't know whether a winning signal held direction for a full session or snapped back immediately.

**Solution:** Add optional 4h and 24h checkpoints for every signal, in addition to the existing own-TF checkpoint. This shows which dragons have genuine directional follow-through vs. which are short-lived scalps.

**New DB columns:** `outcome_4h`, `exit_price_4h`, `outcome_24h`, `exit_price_24h`

**Implementation steps:**
1. In `db.py`, add `outcome_4h`, `exit_price_4h`, `outcome_24h`, `exit_price_24h` columns to the signals table (ALTER TABLE or migration)
2. In `server.py` `_schedule_outcome_check`, push three heap items: own-TF offset, `+4h`, `+24h`
3. In `_check_outcomes_loop`, the existing `check_type` field already routes to the right DB column — just add `'4h'` and `'24h'` as valid `check_type` values
4. In `analytics.html`, add 4h and 24h outcome columns to the Recent Signals table
5. In `db.get_outcomes_pending`, include signals where any of the three checkpoints is still null

**Files affected:** `db.py`, `server.py`, `analytics.html`

---

## CATEGORY 3: Data Integrity

### 3.1 🟡 Indicator Sanity Check on Bar Close

**Problem:** The existing `_indicators_ready()` check catches NaN values but not corrupt-but-finite values (e.g. Binance sends a bad candle with RSI = 150, ATR = 0.0001, or a volume of 0 for an entire bar). A corrupt bar could trigger a false signal.

**Solution:** Add a `_indicators_sane()` method that checks value ranges before any signal scan.

**Checks to add:**
```python
assert 0 <= rsi14 <= 100
assert atr > 0
assert 0 <= vrank <= 100
assert 0 <= rv_pct <= 100
assert vratio >= 0
assert -1 <= vwapd <= 1       # >1% deviation from VWAP is unusual
assert 0 <= pctb <= 1.5       # clipped in indicators.py but double-check
assert volume >= 0
assert high >= low
assert high >= close >= 0
```

If any check fails: skip the bar, log a warning with the offending values, and keep the previous good frame.

**Files affected:** `data_engine.py`

---

### 3.2 🟡 Duplicate Signal Suppression at DB Level

**Problem:** During reconnect backfill, a bar can be replayed that also gets processed by the live WS stream (the overlap window). This can write the same `(dragon_id, bar_timestamp)` twice to the signals table.

**Solution:** Add a unique index on `(dragon_id, ts_bar)` in the signals table and use `INSERT OR IGNORE` instead of plain `INSERT`.

**Implementation steps:**
1. In `db.py`, add `CREATE UNIQUE INDEX IF NOT EXISTS idx_signal_dedup ON signals(dragon_id, ts_bar)` — requires adding a `ts_bar` column (the bar's open timestamp, distinct from the wall-clock `ts` the signal was processed)
2. In `signal_scanner.py` `_build_signal`, add `ts_bar: int(row["timestamp"])` to the signal dict
3. In `db.write_signal`, change `INSERT INTO` to `INSERT OR IGNORE INTO` and pass `ts_bar`
4. Return `None` from `write_signal` when the row was ignored (duplicate) so `_schedule_outcome_check` is not called twice

**Files affected:** `db.py`, `signal_scanner.py`, `sniper_scanner.py`

---

## CATEGORY 4: Observability

### 4.1 🔴 Structured Log File with Daily Rotation

**Problem:** All logs go to the console only. If the server crashes or misbehaves at 3am, there's no record of what happened. NSSM can capture stdout to a file but that's a single growing file with no rotation.

**Solution:** Add a `TimedRotatingFileHandler` that writes JSON logs to `data/logs/server-YYYY-MM-DD.log`, rotating at midnight UTC and keeping 30 days of history.

**Implementation steps:**
1. In `server.py`, after the `JSONFormatter` class, add:
```python
from logging.handlers import TimedRotatingFileHandler
_log_dir = BASE_DIR / "data" / "logs"
_log_dir.mkdir(exist_ok=True)
_file_handler = TimedRotatingFileHandler(
    _log_dir / "server.log",
    when="midnight", utc=True, backupCount=30,
)
_file_handler.setFormatter(JSONFormatter())
logging.getLogger().addHandler(_file_handler)
```
2. No other changes needed — all existing `logger.info/warning/error` calls flow through automatically

**Files affected:** `server.py`

---

### 4.2 🟢 `/api/system_status` Endpoint

**Problem:** There's no single endpoint that gives a full health picture — WS age, pending outcomes, queue depth, signals today, last bar times per TF.

**Solution:** A new `GET /api/system_status` endpoint that returns everything needed to understand the system's current state at a glance.

**Response shape:**
```jsonc
{
  "ws_age_seconds": 12,
  "engine_running": true,
  "pending_outcomes": 4,
  "queue_depth": 0,
  "signals_today": 7,
  "last_bar": {
    "5m":  {"ts": 1718312700, "age_seconds": 43},
    "15m": {"ts": 1718312100, "age_seconds": 643},
    "1h":  {"ts": 1718308800, "age_seconds": 3943}
  },
  "backfill_last_gap_minutes": 0
}
```

**Files affected:** `server.py`, `db.py` (add `count_signals_today()`)

---

## BUILD ORDER

Build in this sequence — each item is usable standalone:

| # | Item | Category | Effort |
|---|---|---|---|
| 1 | 1.1 NSSM auto-restart | Resilience | 10 min (no code) |
| 2 | 4.1 Log file rotation | Observability | 15 min |
| 3 | 1.2 Backfill summary Telegram | Resilience | 1–2h |
| 4 | 3.2 Duplicate signal suppression | Data integrity | 1–2h |
| 5 | 1.3 Watchdog thread | Resilience | 2h |
| 6 | 3.1 Indicator sanity check | Data integrity | 1h |
| 7 | 1.4 `/health` dead-man's switch | Resilience | 1h |
| 8 | 2.1 CUSUM detector | Edge monitoring | 3–4h |
| 9 | 2.3 Multi-horizon outcomes | Signal analysis | 2–3h |
| 10 | 4.2 `/api/system_status` | Observability | 1h |
| 11 | 2.2 Bayesian posterior | Edge monitoring | 3–4h |
