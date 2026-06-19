# Dragon Command Center — Remaining Work

**System Status (2026-06-13):** 71 signals live (D1–D18 + S1–S32 + SC1–SC21), dashboard + chart + analytics + signals pages all running. Full backtest complete — see `data/backtest_checkpoint.md` for CP1–CP10 results and `data/backtest_verdicts.csv` for FUND/WATCH/REJECT.

---

## 🟡 MEDIUM PRIORITY

### 6. Analytics: Backtest vs. Live Win Rate Comparison
- Add table: Dragon | Backtest WR | Live WR | Δ — highlight positive deltas green, negative red
- Backtest WR already in `DRAGONS` dict; live WR from `/api/performance`
- **Files:** `analytics.html`, `server.py`

### 7. Session Performance Heatmap
- 7×18 grid: Dragons (rows) × Sessions (columns), cell = live win rate %
- Add `GROUP BY dragon_id, session` query to `db.py`
- **Files:** `db.py`, `analytics.html`

### 8. Telegram Alerts
- Scaffold exists in `server.py`; needs `config.py` with `TELEGRAM_TOKEN` and `CHAT_ID`
- Copy `config.example.py` → `config.py`, fill in credentials
- Alerts fire for signals with strength > 75

### 9. Graceful Shutdown
- `engine.stop()` should `join()` the engine thread (currently just sets `_running = False`)
- **File:** `data_engine.py` — add `self._thread.join(timeout=5)` in `stop()`

---

## 🟢 LOW PRIORITY / FUTURE

### 10. Backtesting Engine API
- `GET /api/backtest?dragon_id=D7&start=2024-01-01&end=2024-12-31`
- Load historical 1m CSV, resample, scan, output equity curve + Sharpe + max DD

### 11. PM2 / systemd Service
- Create `ecosystem.config.js` for PM2 auto-restart + health check at `/health`

### 12. pydantic-settings Config
- Replace `config.py` with `.env`-based config using `pydantic-settings`
- Variables: `telegram_enabled`, `db_path`, `binance_symbol`, `host`, `port`

### 13. Prometheus Metrics Endpoint
- `GET /metrics` — signals/min, WS reconnects, queue depth, DB latency

### 14. Mobile Responsiveness
- Stack cards vertically < 768px in `dashboard.html`, `analytics.html`, `signals.html`

### 15. Email Daily Summary
- APScheduler task at 08:00 UTC — send HTML email with yesterday's signal count, WR, best dragon

### 16. Kelly Position Sizing Display
- Show "$XX Kelly bet" on each dragon card in dashboard + chart
- Values are in `DRAGONS[id].kelly_bet`

### 17. Backtesting / Live Edge Monitor
- Per-dragon Bayesian posterior (Beta-Binomial, prior from backtest WR)
- CUSUM change-point detector to auto-pause a dragon when live WR decays
- New page `/edge`

### 18. Multi-Pair Support
- Add pair selector; refactor `BinanceDataEngine` to accept symbol parameter

### 19. Paper Trading Engine
- `trader.py` — proper trade lifecycle: SIGNAL → FILL → OPEN → CLOSE → SETTLED
- Realistic fill simulation with slippage model
- Per-dragon exit policy (stop/target in R-units, time-stop)
