# Dragon Command Center

**Real-time BTC/USDT signal scanner and trading dashboard**  
*Financial Analytics Project — Backtested pattern-recognition strategies on 1-minute OHLCV data*

---

## Overview

Dragon Command Center monitors live Binance data against two families of quantitative trading strategies — **Dragon** (exhaustion/reversal) and **Sniper** (confluence/capitulation) — and fires alerts the instant a signal's conditions are met.

The system runs a FastAPI WebSocket server that streams live Binance candle data to a browser dashboard. When a candle closes, all active strategy conditions are evaluated and any signals that fire are broadcast instantly to connected clients.

**What it does:**
- Streams live BTC/USDT 1-minute candles from Binance
- Aggregates into 5m / 15m / 1h timeframes in real time
- Computes 20+ technical indicators on each bar close
- Evaluates 71 strategy conditions (D1–D18 + S1–S32 + SC1–SC21)
- Pushes alerts to the dashboard with audio notification
- Sizes position recommendations using quarter-Kelly criterion with Wilson CI correction
- Logs paper trades against Polymarket prediction markets for outcome tracking

---

## Strategy Families

### Dragon Strategies (D1–D18) — Exhaustion Reversals

Dragons target price exhaustion: consecutive candles in one direction on low volume, signalling momentum has run dry and a reversal is likely.

| ID | Name | TF | Direction | Win Rate | n (2024+) |
|---|---|---|---|---|---|
| D1 | Silent Green Exhaustion | 5m | DOWN | 53.0% | 934 |
| D2 | Extended Above-50 Exhaustion | 5m | DOWN | 52.5% | 1235 |
| D3 | Above-50 Bearish VWAP Trap | 15m | DOWN | 57.9% | 19 |
| D4 | Squeeze Exhaustion Fade | 1h | DOWN | 71.0% | 31 |
| D5 | Bear Regime Panic Snap | 15m | UP | 47.6% | 42 |
| D6 | Thursday Bull Dip Buy | 1h | UP | 64.3% | 14 |
| D7 | Bull Regime RSI Neutral Dip | 15m | UP | 58.5% | 82 |
| D8 | Monday Bull Dip VWAP Reload | 1h | UP | 61.1% | 18 |
| D9 | Bear Trend RSI Fade | 1h | DOWN | 66.7% | 36 |
| D10 | Triple Oversold Confluence | 15m | UP | 67.4% | 46 |
| D11 | BB Breakdown Vol Capitulation | 5m | UP | 54.5% | 707 |
| D12 | Bull BB Flush Low Vol | 15m | UP | 65.8% | 73 |
| D13 | 1H Bull Capitulation Reload | 1h | UP | 62.1% | 29 |
| D14 | 15m RSI Zone Capitulation | 15m | UP | 52.3% | 109 |
| D15 | 5m Extreme Oversold Capitulation | 5m | UP | 51.8% | 307 |
| D16 | Bull RSI Vol Spike Capitulation | 5m | UP | 55.7% | 822 |
| D18 | Bull RSI Deep Streak Low Vol | 15m | UP | 58.0% | 88 |

**Core Dragon logic:** every Dragon requires `vol_rank < 30th percentile` (quiet market), a streak of consecutive candles in the signal direction, and 2–3 additional regime/indicator filters. This combination isolates exhaustion moves where volume has dried up but price has pushed too far.

### Sniper Strategies (S1–S32 + SC1–SC21) — Confluence Signals

Snipers target sharper, higher-conviction setups. Simple Snipers (S) use streak + session/regime filters. Compound Snipers (SC) layer two or more independent condition groups — every layer must agree.

**Top Snipers by all-time 1h win rate:**

| ID | Name | TF | WR (all-time) | n (all-time) | Fires/week |
|---|---|---|---|---|---|
| SC17 | BB RSI Vol Spike Confluence | 5m | 57.6% | 17,204 | 39.1 |
| SC2 | Vol Spike RSI Capitulation Reversal | 5m | 57.6% | 11,382 | 25.9 |
| SC8 | Vol Spike + ATR Capitulation Confluence | 5m | 56.3% | 5,353 | 12.2 |
| S18 | Vol Spike ATR Contraction Reversal | 15m | 55.2% | 3,900 | 8.9 |
| S16 | Bull Regime RSI Oversold Vol Play | 15m | — | 205 | 4.2 |

---

## Technical Indicators

All indicators are computed in `indicators.py` via `enrich(df)` on the raw OHLCV DataFrame.

| Indicator | Description |
|---|---|
| `streak` | +N = N consecutive green candles, −N = N consecutive red |
| `vrank` | Percentile rank of current volume in 200-bar rolling window |
| `vratio` | Volume / 20-bar rolling mean |
| `bull` | 1.0 if close > MA200, else 0.0 — regime filter |
| `above50` | 1.0 if close > MA50, else 0.0 |
| `rsi14` | RSI(14) via exponential weighted mean |
| `vwapd` | (close − VWAP) / VWAP — resets each UTC day |
| `pctb` | Bollinger %B — negative = below lower band |
| `bw` | Bollinger bandwidth = (upper − lower) / MA20 |
| `bwmin` | Rolling 20-bar minimum of `bw` — squeeze detector |
| `atr` | ATR(14) via EWM |
| `atr_prev5` | ATR shifted 5 bars — contraction = `atr < atr_prev5` |
| `atr_mean14` | 14-bar rolling mean of ATR — elevated = `atr > mean * 1.1` |
| `rv_pct` | Realized volatility percentile rank — high-vol regime filter |
| `session` | `asian` / `lon_open` / `london` / `ny_open` / `ny` / `ny_aft` / `dead` |
| `dow` | 0 = Monday … 6 = Sunday (UTC) |
| `vol_spike_big_dn` | 1 if volume spike + large red candle body |
| `ma_dbl_touch_below` | 1 if price has touched a key MA from below twice recently |

---

## Backtesting

Backtesting is done in `backtest.py` and `backtest_full.py` against `btcusd_1-min_data.csv` (Binance, 2018–2026, ~400MB, not committed due to size).

**Methodology:**
- Signal fires at bar close (no look-ahead)
- Win = price moves in signal direction within the hold window (5m / 15m / 1h / 4h)
- Walk-forward validation: 70% in-sample, 30% out-of-sample, rolling windows
- Wilson 95% CI bounds used for Kelly sizing on small samples (n < 100)

Results are in `data/`:
- `backtest_summary_alltime.csv` — win rates across all four hold windows for all strategies
- `backtest_summary_2024.csv` — 2024+ only (recent regime)
- `walk_forward.csv` — out-of-sample walk-forward results
- `backtest_verdicts.csv` — pass/fail per strategy based on CI lower bound
- `cofire_matrix.csv` — strategy co-firing correlation matrix

---

## Architecture

```
Binance 1m WebSocket
  └── data_engine.py  (BinanceDataEngine)
       ├── 'tick'      → server.py → broadcast → price update on dashboard
       └── 'bar_close' → server.py
            ├── get_dragon_status() + get_sniper_status()
            │     → 'dragon_status' msg → dashboard card heat-map
            └── scan_dragons() + scan_snipers()
                  → 'signal' msg → dashboard alert + sound
```

**Stack:** Python 3.10 · FastAPI · uvicorn · websockets · pandas · numpy · scipy  
**Frontend:** Single-file vanilla JS — no build step (`dashboard.html`)

---

## Local Setup

```bash
# 1. Clone
git clone https://github.com/YOUR_USERNAME/dragon-command-center.git
cd dragon-command-center

# 2. Create virtual environment
python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Mac/Linux

# 3. Install dependencies
pip install -r requirements.txt

# 4. (Optional) Configure secrets
copy config.example.py config.py
# Edit config.py — set BANKROLL, TELEGRAM_BOT_TOKEN, etc.

# 5. Start the server
uvicorn server:app --host 0.0.0.0 --port 8080

# 6. Open browser
# http://localhost:8080
```

---

## Free Deployment on Render.com

Render's free tier supports Python web services with WebSocket support. The app spins down after 15 minutes of inactivity and restarts on next request (~30s cold start).

### Step 1 — Push to GitHub

```bash
git init
git add .
git commit -m "initial commit"
gh repo create dragon-command-center --public --source=. --remote=origin --push
```

Or create the repo manually on github.com and then:
```bash
git remote add origin https://github.com/YOUR_USERNAME/dragon-command-center.git
git push -u origin main
```

### Step 2 — Create a Render Web Service

1. Go to [render.com](https://render.com) and sign up (free, no credit card required)
2. Click **New → Web Service**
3. Connect your GitHub account and select the `dragon-command-center` repo
4. Render auto-detects the `render.yaml` in this repo and pre-fills all settings

Or configure manually:

| Setting | Value |
|---|---|
| **Environment** | Python 3 |
| **Build Command** | `pip install -r requirements.txt` |
| **Start Command** | `uvicorn server:app --host 0.0.0.0 --port $PORT` |
| **Instance Type** | Free |

5. Click **Create Web Service**
6. Render builds and deploys — takes ~2 minutes
7. Your live URL will be: `https://dragon-command-center.onrender.com`

### Step 3 — (Optional) Set Environment Variables

In the Render dashboard → **Environment** tab:

| Key | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | your bot token |
| `TELEGRAM_CHAT_ID` | your chat ID |
| `BANKROLL` | your account size in USD |

These override the defaults in `config.example.py`.

### Notes on the Free Tier

- **Spin-down:** the service sleeps after 15 min idle. First request after sleep takes ~30s.
- **WebSocket:** Render free tier supports WebSocket connections on HTTPS/WSS.
- **Binance:** the server makes outbound WebSocket connections to Binance — this works fine on Render.
- **Upgrade:** Render's Starter plan ($7/month) keeps the service always-on.

---

## File Map

| File | Role |
|---|---|
| `indicators.py` | `enrich(df)` — computes all features on a raw OHLCV DataFrame |
| `signal_scanner.py` | Dragon D1–D18 definitions + scanner |
| `sniper_scanner.py` | Sniper S1–S32 + SC1–SC21 definitions + scanner |
| `data_engine.py` | Binance WebSocket stream, candle aggregation, bar-close callbacks |
| `server.py` | FastAPI app, WebSocket `/ws`, REST endpoints |
| `db.py` | SQLite persistence for signal history and paper trades |
| `backtest.py` | Historical signal backtest runner |
| `compute_metrics.py` | Edge, CI, MFE/MAE computation |
| `compute_statistics.py` | Statistical summary and significance tests |
| `dashboard.html` | Main live dashboard — Dragon + Sniper cards, alert panel |
| `signals.html` | Signal history browser |
| `chart.html` | Candlestick chart with signal overlays |
| `analytics.html` | Backtest analytics and walk-forward results |
| `config.example.py` | Template for secrets (copy to `config.py`, git-ignored) |
| `requirements.txt` | pip dependencies |
| `render.yaml` | Render.com one-click deployment config |

---

## Position Sizing

Kelly bet displayed on each signal uses **quarter-Kelly** with **Wilson 95% CI correction** for small samples:

```
wr_adj = Wilson_lower_bound(wr, n)   # if n < 100
f*     = max(0, 2 * wr_adj - 1)      # fractional Kelly edge
bet    = BANKROLL * 0.25 * f*         # quarter-Kelly
```

For n < 50, the bet is halved again (~12.5% Kelly) due to very wide CI. Strategies with a CI lower bound below 50% show a $0 bet.

---

## Limitations

- Backtested win rates use simple directional win (price moves in signal direction within the hold window) — not actual P&L accounting for spread, fees, or slippage
- Live fills will differ from backtest due to execution delay and market impact
- Small sample sizes (n < 50) carry wide confidence intervals; treat Kelly bets as indicative only
- The Binance free WebSocket may disconnect; the engine reconnects automatically but gaps up to ~2 minutes are possible
