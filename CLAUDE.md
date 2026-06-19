# Dragon Command Center — Claude Code Context

## What this is
Real-time BTC signal scanner + dashboard. Monitors Dragon strategies D1–D10 against live
Binance data, fires alerts when conditions are met, surfaces matching Polymarket markets.

## Stack
- **Backend**: Python 3.10+ · FastAPI · uvicorn · websockets · pandas · numpy · scipy
- **Data**: Binance REST + WebSocket (`wss://stream.binance.com:9443/ws/btcusdt@kline_1m`)
- **Frontend**: Single-file vanilla JS dashboard (`dashboard.html`) — no build step
- **Start**: `uvicorn server:app --host 0.0.0.0 --port 8080`

---

## File map

| File | Role |
|---|---|
| `indicators.py` | `enrich(df)` — computes all features on a raw OHLCV DataFrame |
| `signal_scanner.py` | Dragon definitions + `check_dragon()`, `scan_dragons()`, `get_dragon_status()` |
| `data_engine.py` | `BinanceDataEngine` — WebSocket stream, candle aggregation, fires callbacks |
| `server.py` | FastAPI app, WebSocket `/ws`, `GET /`, `GET /api/status` |
| `dashboard.html` | Browser client — WebSocket consumer, Dragon cards, alert panel |
| `requirements.txt` | pip deps |
| `run.bat` | Windows one-click start |

---

## Data flow

```
Binance 1m WS
  └─ data_engine.py  (BinanceDataEngine)
       ├─ fires 'tick'       → server.py → broadcast → dashboard price update
       └─ fires 'bar_close'  → server.py
            ├─ get_dragon_status() → 'dragon_status' msg → dashboard card update
            └─ scan_dragons()     → 'signal' msg        → dashboard alert + sound
```

Callbacks go through `asyncio.Queue` (thread-safe bridge between engine thread and async loop).

---

## indicators.py

Single function: `enrich(df: pd.DataFrame) -> pd.DataFrame`

**Input columns**: `timestamp` (unix seconds), `open`, `high`, `low`, `close`, `volume`

**Key output columns used by dragons**:

| Column | Description |
|---|---|
| `streak` | +N = N consecutive green candles, -N = N consecutive red |
| `vratio` | volume / 20-bar rolling mean |
| `bull` | 1.0 if close > MA200, else 0.0 |
| `above50` | 1.0 if close > MA50, else 0.0 |
| `rsi14` | RSI(14) via EWM |
| `vwapd` | (close - vwap) / vwap — resets each UTC day |
| `pctb` | Bollinger %B — negative = below lower band |
| `bw` | Bollinger width = (bbu - bbl) / ma20 |
| `bwmin` | Rolling 20-bar minimum of bw (squeeze = bw ≤ bwmin) |
| `atr` | ATR(14) via EWM |
| `atr_prev5` | atr shifted 5 bars (contracting = atr < atr_prev5) |
| `atr_mean14` | 14-bar rolling mean of atr (high = atr > atr_mean14 * 1.1) |
| `dow` | 0=Mon … 6=Sun |
| `session` | asian / lon_open / london / ny_open / ny / ny_aft / dead |

---

## signal_scanner.py

### Dragon dataclass
```python
Dragon(id, name, tf, direction, family, wr, n, kelly_bet, color)
```
`DRAGONS` dict has keys `'D1'` … `'D10'`.

### check_dragon(did, row) → (bool, dict[str, bool])
Evaluates one Dragon on a single pandas Series (last closed candle).
Returns `(fired, conditions_dict)` — all dict values must be True for fired=True.

### scan_dragons(df, tf) → list[dict]
Calls `check_dragon` on `df.iloc[-1]` for every Dragon matching `tf`.
Returns list of fired signal dicts (empty = no signals).

### get_dragon_status(df, tf) → dict[str, dict]
Returns `{dragon_id: {fired, met, total, pct, conditions}}` for dashboard heat-map.

---

## Dragon conditions (D1–D10)

| ID | TF | Dir | Conditions |
|---|---|---|---|
| D1 | 5m | DOWN | streak≥4, vol_low, vwapd>0.001, atr<atr_prev5 |
| D2 | 5m | DOWN | streak≥4, vol_low, above50==1, atr<atr_prev5 |
| D3 | 15m | DOWN | streak≥4, vol_low, above50==1, vwapd<-0.001 |
| D4 | 1h | DOWN | streak≥4, vol_low, above50==1, bw≤bwmin |
| D5 | 15m | UP | streak≤-3, vol_low, bull==0, atr>atr_mean14*1.1 |
| D6 | 1h | UP | streak≤-4, vol_low, bull==1, dow==3 (Thu) |
| D7 | 15m | UP | streak≤-4, vol_low, bull==1, 30≤rsi14<40 |
| D8 | 1h | UP | streak≤-3, vol_low, bull==1, vwapd<-0.001, dow==0 (Mon) |
| D9 | 1h | DOWN | streak≥3, vol_low, bull==0, above50==1, 60≤rsi14<70 |
| D10 | 15m | UP | streak≤-3, vol_low, bull==1, pctb<0, rsi14<40 |

`vol_low` = `vrank < 30` — volume in bottom 30th percentile of 200-bar empirical rank (used by every Dragon).
Note: the dashboard condition label shows "vol < 0.7× avg" (vratio) — this is a known label mismatch (see AUDIT.md CRIT-1).

---

## data_engine.py

### BinanceDataEngine
```python
engine = BinanceDataEngine()
engine.add_callback(fn)   # fn(event_type: str, data: dict)
engine.start()            # bootstrap REST then launch WS thread
engine.get_latest(tf)     # → enriched DataFrame or None
engine.get_last_candle(tf)# → clean dict for JSON or None
engine.stop()
```

**Bar close detection**: on each closed 1m candle (timestamp `ts`),
computes `bar_start = (ts // period) * period` for each TF.
If `bar_start > last_scan_ts[tf]` → fetch REST, enrich, fire `'bar_close'`.

**Callback events**:
- `'tick'` → `{price, open, high, low, volume, ts, closed}`
- `'bar_close'` → `{tf: str, df: pd.DataFrame}`

---

## server.py

### WebSocket messages (server → browser)

```jsonc
// On connect
{"type":"init", "dragons":{...status per id...}, "candles":{"5m":{...},"15m":{...},"1h":{...}}}

// Every 1m tick
{"type":"tick", "price":64260.0, "high":..., "low":..., "ts":...}

// On each TF bar close
{"type":"dragon_status", "tf":"15m", "candle":{...}, "status":{...}, "ts":...}

// When a dragon fires
{"type":"signal", "dragon_id":"D7", "name":"...", "tf":"15m", "direction":"UP",
 "wr":0.675, "n":117, "kelly_bet":85, "color":"#00e5ff",
 "conditions":{...}, "price":64260.0, "streak":-4, "rsi14":34.2, ...}
```

### Candle dict shape (used in all status/init messages)
```jsonc
{"price":64260.0, "open":..., "high":..., "low":..., "streak":-4,
 "rsi14":34.2, "vratio":0.46, "vwapd_pct":-0.12,
 "bull":1, "above50":1, "pctb":0.32, "bw":0.041, "bwmin":0.038,
 "atr":85.2, "session":"london", "dow":1, "ts":1234567890}
```
Note: `vwapd_pct` = `vwapd * 100` (percentage, not ratio).

---

## Adding more Dragons (D11–D18)

1. Add entry to `DRAGONS` dict in `signal_scanner.py`
2. Add `elif did == 'D11': return _eval({...})` block in `check_dragon()`
3. Add entry to `D` object in `dashboard.html` (JS)
4. Add condition labels to `COND_HUMAN` dict in `dashboard.html`
No other files need changing.

## Adding Telegram alerts

In `server.py`, inside `engine_callback` under `fired` loop, add:
```python
import requests
requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage",
    json={"chat_id": CHAT_ID, "text": f"🐉 {sig['dragon_id']} fired...", "parse_mode":"HTML"})
```
Token and chat_id go in a `config.py` file (git-ignored).

## Known edge cases / gotchas

- `vratio` can be NaN for the first ~20 candles of a new day — `_safe()` returns None, conditions evaluate False.
- VWAP resets at UTC midnight — `vwapd` will be near zero at session open; VWAP-dependent Dragons (D1, D3, D8) fire less in first 15m of day.
- D6 (Thursday) and D8 (Monday) use `dow` from pandas `.dayofweek` — **0=Monday, 3=Thursday**. This is UTC day-of-week.
- `atr_prev5` requires 5+ candles of ATR history. Engine bootstraps 300 candles, so always satisfied in production.
- The Binance REST call inside `_check_bar_closes` is synchronous (runs in the engine thread, not the async loop). This is intentional — keeps the async loop clean.
- `asyncio.Queue(maxsize=1000)` — if the broadcast loop falls behind it silently drops ticks. Signals are never dropped (they're processed first).
