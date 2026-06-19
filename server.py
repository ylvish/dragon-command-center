"""
server.py
FastAPI + WebSocket server for the Dragon Command Center.

Start:  uvicorn server:app --host 0.0.0.0 --port 8080
Then open:  http://localhost:8080
"""
from __future__ import annotations

import asyncio
import csv
import heapq
import json
import logging
import math
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# ─── Structured JSON logging ─────────────────────────────────────────────────

class JSONFormatter(logging.Formatter):
    """Output logs in JSON format for better log aggregation and debugging."""

    def format(self, record: logging.LogRecord) -> str:
        """Convert log record to JSON."""
        log_obj = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            log_obj["exception"] = self.formatException(record.exc_info)
        return json.dumps(log_obj)

import requests
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

from data_engine import BinanceDataEngine
from db import DragonDB
from signal_scanner import DRAGONS, get_dragon_status, scan_dragons, signal_strength_score, sync_from_csv as _sync_dragons
from sniper_scanner import SNIPERS, scan_snipers, get_sniper_status, sync_from_csv as _sync_snipers
from polymarket_client import (
    get_slug, get_slug_for_tf, get_token_ids, get_prices, get_market_resolution,
)
from momentum_strategy import MomentumStrategy
from momentum_strategy_15m import MomentumStrategy15m
from momentum_strategy_4h import MomentumStrategy4h
from momentum_strategy_mf2 import MomentumStrategyMF2
from momentum_strategy_mf2_15m import MomentumStrategyMF2_15m
from momentum_strategy_mf2_4h import MomentumStrategyMF2_4h

# Try to import config (optional)
try:
    from config import TELEGRAM_ENABLED, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, TELEGRAM_MIN_STRENGTH, SERVER_URL
except ImportError:
    TELEGRAM_ENABLED = False
    TELEGRAM_BOT_TOKEN = None
    TELEGRAM_CHAT_ID = None
    TELEGRAM_MIN_STRENGTH = 75
    SERVER_URL = "http://localhost:8080"

try:
    from config import (
        POLYMARKET_ENABLED, POLYMARKET_BANKROLL, POLYMARKET_KELLY_FRACTION,
        POLYMARKET_FLAT_STAKE, POLYMARKET_RESOLUTION_DELAY, POLYMARKET_MIN_EDGE,
    )
except ImportError:
    POLYMARKET_ENABLED        = True
    POLYMARKET_BANKROLL       = 1000.0
    POLYMARKET_KELLY_FRACTION = 0.25
    POLYMARKET_FLAT_STAKE     = 10.0
    POLYMARKET_RESOLUTION_DELAY = 300   # seconds after window_end before we check
    POLYMARKET_MIN_EDGE       = 0.0     # 0 = log a Kelly stake for every positive edge

try:
    from config import MOMENTUM_ENABLED, MOMENTUM_FLAT_STAKE, MOMENTUM_ENTRY_WINDOW
except ImportError:
    MOMENTUM_ENABLED      = True
    MOMENTUM_FLAT_STAKE   = 10.0
    MOMENTUM_ENTRY_WINDOW = 60   # seconds from slot open; skip if we're already past this

try:
    from config import MOMENTUM_EARLY_ENABLED
except ImportError:
    MOMENTUM_EARLY_ENABLED = True   # kill switch for MF1's predictive early entry
    # confidence threshold / fallback-displacement constants now live in
    # momentum_strategy.py (MomentumStrategy.resolve_early_check), mirroring
    # how MF2_CONFIDENCE_THRESHOLD lives in momentum_strategy_mf2.py

try:
    from config import (
        MF2_ENABLED, MF2_FLAT_STAKE, MF2_ENTRY_WINDOW,
        MF2_EARLY_CHECK_OFFSET, MF2_CONFIDENCE_THRESHOLD, MF2_CONFIDENT_DISPLACEMENT,
        MF2_USE_POLYMARKET_SIGNAL, MF2_RESOLUTION_DELAY,
    )
except ImportError:
    MF2_ENABLED               = True
    MF2_FLAT_STAKE            = 10.0
    MF2_ENTRY_WINDOW          = 60     # seconds after slot open still considered valid
    MF2_EARLY_CHECK_OFFSET    = 270    # seconds into the 5m bar to fire the early check
    MF2_CONFIDENCE_THRESHOLD  = 0.70   # p_green must be >= this (or <= 1-this) to bet early
    MF2_CONFIDENT_DISPLACEMENT = 0.0005  # 0.05% price move from candle open = full confidence (fallback only)
    MF2_USE_POLYMARKET_SIGNAL = True   # prefer the current bar's own Polymarket market price over the
                                        # local displacement heuristic (see MF2_IMPLEMENTATION_PLAN.md Revision 2)
    MF2_RESOLUTION_DELAY      = 120    # fixed seconds after a market's own window_end before we
                                        # query Gamma for settlement, regardless of the market's tf

# Singleton state machines — live for the lifetime of the server process
_momentum     = MomentumStrategy()
_momentum_15m = MomentumStrategy15m()
_momentum_4h  = MomentumStrategy4h()
_mf2          = MomentumStrategyMF2()
_mf2_15m      = MomentumStrategyMF2_15m()
_mf2_4h       = MomentumStrategyMF2_4h()

# MF2 early-entry bookkeeping (engine thread only — single-threaded, sequential
# tick/bar_close dispatch, so no lock needed; mirrors _momentum.state's lack of
# a lock for the same reason).
_mf2_last_early_bar: int = 0                                  # last 5m bar_start the early check fired for
_mf2_pending_early: dict[int, tuple[int, str]] = {}            # slot_start -> (trade_id, predicted_direction)

# Same bookkeeping, generalized for MF2-15m / MF2-4h (see _mf2_check_early_entry_tf).
_mf2_last_early_bar_tf: dict[str, int] = {"15m": 0, "4h": 0}
_mf2_pending_early_tf: dict[str, dict[int, tuple[int, str]]] = {"15m": {}, "4h": {}}
_mf2_strat_tf = {"15m": _mf2_15m, "4h": _mf2_4h}

# MF1 predictive early-entry — same ideology as MF2 (read the CURRENT bar's own
# Polymarket market price ~before it closes, use it to predict the candle's
# color, bet ahead of the official close), applied to MF1's ACTIVE/WAIT logic
# instead of MF2's always-bet logic. Lead times are deliberately NOT a fixed
# 30s like MF2 across all timeframes — longer bars get more lead time.
_MF1_EARLY_LEAD_SECONDS_TF = {"5m": 30, "15m": 60, "4h": 300}
_mf1_strat_tf       = {"5m": _momentum, "15m": _momentum_15m, "4h": _momentum_4h}
_mf1_last_early_bar: dict[str, int] = {"5m": 0, "15m": 0, "4h": 0}
_mf1_pending_early: dict[str, dict[int, tuple[int, str]]] = {"5m": {}, "15m": {}, "4h": {}}

# "Same ideology" as the 5m early check: fire ~30s before the bar closes,
# regardless of how long the bar is — the lead time exists to give the async
# Polymarket fetch+entry enough wall-clock time, which doesn't scale with
# candle length. Derived from the 5m config value so there's one source of
# truth (MF2_EARLY_CHECK_OFFSET) rather than a second config knob.
_MF2_EARLY_LEAD_SECONDS = 300 - MF2_EARLY_CHECK_OFFSET

# Pending outcome checks: {signal_id: (fired_ts, direction, entry_price, min_price, max_price)}
# Protected by _state_lock to prevent race conditions between engine thread and async loop
# min/max prices are updated every minute to compute MAE/MFE
_pending_outcomes: dict[int, tuple[int, str, float, float, float]] = {}

# Min-heap for efficient outcome check scheduling: [(next_check_ts, signal_id), ...]
# Only processes signals whose time has come (O(log n) instead of O(n) polling)
# Format: (next_check_ts, check_type, signal_id) where check_type in ['15m', '1h', '4h']
_outcome_heap: list[tuple[int, str, int]] = []

# Recent signal tracking for confluence detection: {(tf, direction): [(dragon_id, ts, strength), ...]}
_recent_signals: dict[tuple[str, str], list[tuple[str, int, float]]] = {}

# CSV deduplication: tracks timestamps already written in this process to prevent
# duplicate rows on restart (engine may fire bar_close for bars already in the file).
# Resets per UTC day so the set stays bounded (~1440 entries/day).
_csv_seen_ts: set[int] = set()
_csv_seen_date: str = ""

# Lock to protect shared state accessed by both engine thread and async loop
_state_lock = threading.Lock()

# API response cache: {cache_key: (cached_at, data)}
# 30-second TTL to avoid CPU spikes from repeated candle enrichment
_api_cache: dict[str, tuple[float, Any]] = {}
_cache_lock = threading.Lock()

# Configure logging with JSON formatter
_log_handler = logging.StreamHandler()
_log_handler.setFormatter(JSONFormatter())
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)
logger.addHandler(_log_handler)
# Suppress other loggers' output
logging.getLogger("uvicorn").setLevel(logging.WARNING)
logging.getLogger("websockets").setLevel(logging.WARNING)

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── startup ──────────────────────────────────────────────────────────────
    global _queue, _loop, _pending_outcomes
    _loop = asyncio.get_event_loop()
    _queue = asyncio.Queue(maxsize=1000)
    _seed_csv_seen_timestamps()   # MED-7: pre-populate dedup set before engine starts writing

    # Sync DRAGONS/SNIPERS wr/n/kelly_bet from backtest CSV (silently skips if CSV absent)
    _csv = str(DATA_DIR / "backtest_summary_2024.csv")
    n_d = _sync_dragons(_csv)
    n_s = _sync_snipers(_csv)
    if n_d + n_s > 0:
        logger.info(f"Metadata synced from CSV: {n_d} dragons, {n_s} snipers updated")

    _check_wr_drift()  # warn about any remaining drift after sync (should be zero)
    engine.add_callback(engine_callback)
    engine.start()

    # Persist bootstrapped 1m candles to DB so /api/candles serves real history
    # on first open (not just bars that have closed since this process started).
    # INSERT OR IGNORE makes this safe to run on every startup.
    bootstrap_df = engine.get_latest("1m")
    if bootstrap_df is not None and not bootstrap_df.empty:
        n_written = db.write_candles_1m_bulk(bootstrap_df)
        logger.info(f"Persisted {n_written} bootstrapped 1m candles to DB (single transaction)")

    asyncio.create_task(_broadcast_loop())
    asyncio.create_task(_check_outcomes_loop())
    asyncio.create_task(_resolve_polymarket_loop())
    asyncio.create_task(_resolve_momentum_loop())
    asyncio.create_task(_resolve_momentum_loop_tf("15m"))
    asyncio.create_task(_resolve_momentum_loop_tf("4h"))
    asyncio.create_task(_resolve_mf2_loop())
    asyncio.create_task(_resolve_mf2_loop_tf("15m"))
    asyncio.create_task(_resolve_mf2_loop_tf("4h"))

    # Load pending outcomes from DB on restart (initialize min/max = entry for MAE/MFE).
    # Each signal gets exactly ONE checkpoint matching its own TF.
    # Past-due checkpoints are scheduled ~60s from now; _fetch_price_at() then pulls
    # the correct historical Binance close price so the outcome is accurate.
    pending = db.get_outcomes_pending()
    now_ts = int(datetime.now(timezone.utc).timestamp())
    skipped_checkpoints = 0
    with _state_lock:
        for row in pending:
            signal_id   = row["id"]
            fired_ts    = row["ts"]
            tf          = row["tf"]
            direction   = row["direction"]
            entry_price = row["price"]
            _pending_outcomes[signal_id] = (fired_ts, direction, entry_price, entry_price, entry_price)

            # Skip if this signal's own TF outcome is already recorded
            own_outcome_col = f"outcome_{tf}"
            if row.get(own_outcome_col) is not None:
                skipped_checkpoints += 1
                continue

            offset   = _TF_SECONDS.get(tf, 900)
            check_ts = max(fired_ts + offset, now_ts + 60)
            heapq.heappush(_outcome_heap, (check_ts, tf, signal_id))

    logger.info(
        f"Loaded {len(pending)} pending outcomes from DB "
        f"({skipped_checkpoints} already-evaluated checkpoints skipped)"
    )

    logger.info("=" * 55)
    logger.info("  🐉  Dragon Command Center  — http://localhost:8080")
    logger.info("=" * 55)

    yield  # server is running

    # ── shutdown ─────────────────────────────────────────────────────────────
    engine.stop()


app    = FastAPI(title="Dragon Command Center", lifespan=lifespan)
engine = BinanceDataEngine()
db     = DragonDB(path=str(DATA_DIR / "dragon.db"))

# ─── WebSocket connection manager ─────────────────────────────────────────────

class ConnectionManager:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)
        logger.info(f"Dashboard connected  (total: {len(self._clients)})")

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)
        logger.info(f"Dashboard disconnected  (total: {len(self._clients)})")

    async def broadcast(self, payload: dict) -> None:
        dead = []
        text = json.dumps(payload, default=str)
        for ws in list(self._clients):  # snapshot to avoid mutation during iteration
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    @property
    def count(self) -> int:
        return len(self._clients)


manager  = ConnectionManager()
_queue:    asyncio.Queue | None = None   # thread-safe bridge
_loop:     asyncio.AbstractEventLoop | None = None  # event loop for thread-safe task scheduling

# ─── Engine → queue bridge ────────────────────────────────────────────────────

def _seed_csv_seen_timestamps() -> None:
    """On startup, read today's CSV to pre-populate the dedup set and prevent restarts
    from re-writing candles that are already in the file."""
    global _csv_seen_ts, _csv_seen_date
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _csv_seen_date = today
    csv_path = DATA_DIR / f"btc_1m_{today}.csv"
    if not csv_path.exists():
        return
    try:
        with open(csv_path, "r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    ts = int(row.get("timestamp", 0))
                    if ts > 0:
                        _csv_seen_ts.add(ts)
                except (ValueError, TypeError):
                    pass
        logger.info(f"CSV dedup: seeded {len(_csv_seen_ts)} timestamps from {csv_path.name}")
    except Exception as exc:
        logger.warning(f"CSV dedup seed failed (non-fatal): {exc}")


def _write_csv_row(row_dict: dict) -> None:
    """Append a 1m candle row to daily CSV file. Skips timestamps already written
    this session or present in the file at startup (seeded by _seed_csv_seen_timestamps)."""
    global _csv_seen_ts, _csv_seen_date
    csv_path = None
    try:
        ts = int(row_dict.get("timestamp", 0))
        if ts <= 0:
            logger.warning(f"CSV write skipped: invalid timestamp {ts}")
            return

        date_str = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")

        # Reset dedup set at UTC day rollover (keeps memory bounded to ~1440 entries/day)
        if date_str != _csv_seen_date:
            _csv_seen_ts = set()
            _csv_seen_date = date_str

        if ts in _csv_seen_ts:
            return  # already written — skip to prevent duplicate rows on restart
        _csv_seen_ts.add(ts)

        csv_path = DATA_DIR / f"btc_1m_{date_str}.csv"

        columns = [
            "timestamp", "open", "high", "low", "close", "volume",
            "streak", "vratio", "vwapd", "rsi14", "bull", "above50",
            "pctb", "bw", "bwmin", "atr", "atr_prev5", "atr_mean14",
            "ma20", "ma50", "ma200", "vwap", "session", "dow",
        ]

        row = [str(row_dict.get(col, "")) for col in columns]

        # Validate row has correct number of values
        if len(row) != len(columns):
            logger.warning(
                f"CSV row mismatch: {len(row)} values vs {len(columns)} columns"
            )
            return

        with open(csv_path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if os.path.getsize(csv_path) == 0:  # empty or new file → write header
                w.writerow(columns)
            w.writerow(row)
    except OSError as exc:
        path_str = str(csv_path) if csv_path else "unknown"
        logger.error(f"CSV write error (file/OS): {exc} — path={path_str}")
    except Exception as exc:
        logger.error(f"CSV write error: {type(exc).__name__}: {exc}")


_TF_SECONDS = {"5m": 300, "15m": 900, "1h": 3600}


def _schedule_outcome_check(signal_id: int, fired_ts: int, tf: str, direction: str, entry_price: float) -> None:
    """Register signal for outcome tracking. One checkpoint only, matching the signal's own TF.
    A 5m signal checks the next 5m candle close; a 15m signal checks the next 15m candle close;
    a 1h signal checks the next 1h candle close. Cross-TF evaluation is meaningless."""
    global _pending_outcomes, _outcome_heap
    offset = _TF_SECONDS.get(tf, 900)
    with _state_lock:
        _pending_outcomes[signal_id] = (fired_ts, direction, entry_price, entry_price, entry_price)
        heapq.heappush(_outcome_heap, (fired_ts + offset, tf, signal_id))
    logger.info(f"  → Scheduled {tf} outcome check for signal_id={signal_id}")


async def _send_telegram_alert(sig: dict, strength: float) -> None:
    """Send Telegram notification for high-confidence signals (async, non-blocking)."""
    if not TELEGRAM_ENABLED or not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    if strength < TELEGRAM_MIN_STRENGTH:
        return

    try:
        message = (
            f"🐉 <b>{sig['dragon_id']}: {sig['name']}</b>\n"
            f"Direction: <b>{sig['direction']}</b>\n"
            f"Price: <b>${sig['price']:,.0f}</b>\n"
            f"Strength: <b>{strength:.0f}/100</b>\n"
            f"Win Rate: <b>{sig['wr']:.1%}</b>\n"
            f"Kelly Bet: <b>${sig['kelly_bet']}</b>\n"
            f"TF: {sig['tf']} | Session: {sig.get('session', '?')}\n"
            f"\n🔗 View: {SERVER_URL}/analytics"
        )
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        await asyncio.to_thread(
            requests.post,
            url,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=5,
        )
        logger.info(f"  → Telegram alert sent for {sig['dragon_id']}")
    except Exception as exc:
        logger.error(f"Telegram send error: {exc}")


def _compute_polymarket_ev(signal_wr: float, entry_price: float) -> dict:
    """Entry-time EV + Kelly sizing. Pure function, no IO. See §4 of POLYMARKET_INTEGRATION.md."""
    b = (1.0 - entry_price) / entry_price if entry_price > 0 else 0.0
    prob_edge = signal_wr - entry_price
    ev_per_dollar = (signal_wr * (1.0 - entry_price) / entry_price
                     - (1.0 - signal_wr)) if entry_price > 0 else None
    full_kelly = max(0.0, signal_wr - (1.0 - signal_wr) / b) if b > 0 else 0.0
    kelly_frac = full_kelly * POLYMARKET_KELLY_FRACTION
    kelly_stake = POLYMARKET_BANKROLL * kelly_frac if prob_edge >= POLYMARKET_MIN_EDGE else 0.0
    return {
        "prob_edge":      round(prob_edge, 4),
        "ev_per_dollar":  round(ev_per_dollar, 4) if ev_per_dollar is not None else None,
        "kelly_fraction": round(kelly_frac, 4),
        "kelly_stake":    round(kelly_stake, 2),
    }


async def _log_polymarket_trade(sig: dict) -> None:
    """
    Fire-and-forget after every signal. Fetches the live Polymarket price for the
    signal's direction, computes entry-time EV, writes one polymarket_trades row.
    NEVER raises — any failure is captured in the api_error column. NEVER blocks the
    signal broadcast (it runs as its own asyncio task scheduled via call_soon_threadsafe).
    Logs EVERY signal regardless of strength or edge — we are building a dataset.
    """
    try:
        fired_ts     = int(sig["ts"])
        direction    = sig["direction"]
        dragon_id    = sig.get("dragon_id") or sig.get("sniper_id")
        signal_type  = "sniper" if sig.get("sniper_id") else "dragon"
        window_start = (fired_ts // 300) * 300
        window_end   = window_start + 300
        slug         = get_slug(fired_ts)

        # Only enter in the first 2 minutes of the window.
        # Signals firing after 2:00 are too close to settlement — prices are stale/skewed.
        seconds_into_window = fired_ts - window_start
        if seconds_into_window > 120:
            logger.info(
                f"  PM skip {dragon_id} {direction}: fired {seconds_into_window}s into window (>2 min)"
            )
            return

        t0        = time.monotonic()
        token_ids = await asyncio.to_thread(get_token_ids, slug)
        prices    = await asyncio.to_thread(get_prices, *token_ids) if token_ids else None
        latency   = int((time.monotonic() - t0) * 1000)

        up_token = token_ids[0] if token_ids else None
        dn_token = token_ids[1] if token_ids else None

        entry_price = entry_token = None
        if prices:
            if direction == "UP":
                entry_price, entry_token = prices["up"], up_token
            else:
                entry_price, entry_token = prices["dn"], dn_token

        # Reject prices ≤ 0.01 — the market has already priced this side as a loser
        if entry_price is not None and entry_price <= 0.01:
            logger.info(
                f"  PM skip {dragon_id} {direction}: entry_price={entry_price:.4f} is stale (market settled)"
            )
            return

        if entry_price is not None:
            ev = _compute_polymarket_ev(float(sig["wr"]), entry_price)
            api_error = None
        else:
            ev = {"prob_edge": None, "ev_per_dollar": None,
                  "kelly_fraction": None, "kelly_stake": 0.0}
            api_error = "token_id_fetch_failed" if not token_ids else "price_fetch_failed"

        db.write_polymarket_trade({
            "signal_id":       sig["signal_id"],
            "dragon_id":       dragon_id,
            "signal_type":     signal_type,
            "direction":       direction,
            "tf":              sig["tf"],
            "market_asset":    "BTC",
            "slug":            slug,
            "window_start":    window_start,
            "window_end":      window_end,
            "window_index":    0,
            "up_token_id":     up_token,
            "dn_token_id":     dn_token,
            "entry_token_id":  entry_token,
            "entry_price":     entry_price,
            "seconds_into_window": fired_ts - window_start,
            "signal_wr":       float(sig["wr"]),
            "signal_strength": sig.get("strength"),
            "prob_edge":       ev["prob_edge"],
            "ev_per_dollar":   ev["ev_per_dollar"],
            "kelly_fraction":  ev["kelly_fraction"],
            "kelly_stake":     ev["kelly_stake"],
            "flat_stake":      POLYMARKET_FLAT_STAKE,
            "btc_price_entry":  sig["price"],
            "up_price_entry":   prices["up"] if prices else None,
            "dn_price_entry":   prices["dn"] if prices else None,
            "fetch_latency_ms": latency,
            "api_error":       api_error,
            "logged_at":       fired_ts,
        })
        logger.info(
            f"  📊 PM {slug} {direction} entry={entry_price} "
            f"edge={ev['prob_edge']} ev/$={ev['ev_per_dollar']} err={api_error}"
        )
    except Exception as exc:
        logger.error(f"_log_polymarket_trade error: {exc}")


def _check_confluence(tf: str, direction: str, dragon_id: str, fired_ts: int, strength: float) -> dict | None:
    """Check if this signal confluences with recent signals (within 5 minutes)."""
    global _recent_signals
    key = (tf, direction)
    now_ts = fired_ts
    confluence_window = 300  # 5 minutes

    with _state_lock:
        # Get recent signals for this TF/direction
        recent = _recent_signals.get(key, [])

        # Filter to signals fired in last 5 minutes
        active = [(did, ts, str_) for did, ts, str_ in recent if (now_ts - ts) <= confluence_window]

        # Update tracking with current signal's strength (no DB query needed)
        _recent_signals[key] = active + [(dragon_id, fired_ts, strength)]

    # Confluence if 2+ Dragons in same TF/direction within 5m window
    if len(active) >= 1:  # This signal + at least 1 previous
        confluencing_dragons = [did for did, *_ in active]
        all_strengths = [str_ for _, _, str_ in active] + [strength]
        avg_strength = sum(all_strengths) / len(all_strengths)

        return {
            "tf": tf,
            "direction": direction,
            "dragons": confluencing_dragons + [dragon_id],
            "count": len(confluencing_dragons) + 1,
            "avg_strength": round(avg_strength, 1),
            "window_minutes": confluence_window // 60,
        }

    return None


async def _fetch_price_at(target_ts: int) -> Optional[float]:
    """Return BTC/USDT close price of the 1m bar that contains target_ts.

    Used when a checkpoint fires late (server was down during the window) so the
    outcome is evaluated at the actual price from that time, not the current price.
    Makes a synchronous Binance REST call off the async loop via asyncio.to_thread.
    Returns None on any error so callers can fall back to the current live price.
    """
    bar_start_ms = (target_ts // 60) * 60 * 1000

    def _sync_fetch() -> Optional[float]:
        resp = requests.get(
            "https://api.binance.com/api/v3/klines",
            params={"symbol": "BTCUSDT", "interval": "1m", "startTime": bar_start_ms, "limit": 1},
            timeout=5,
        )
        data = resp.json()
        if data and len(data[0]) >= 5:
            return float(data[0][4])  # index 4 = 1m close price
        return None

    try:
        return await asyncio.to_thread(_sync_fetch)
    except Exception as exc:
        logger.warning(f"Historical price fetch failed for ts={target_ts}: {exc}")
        return None


async def _check_outcomes_loop() -> None:
    """
    Min-heap based outcome check loop — only processes signals whose checkpoint has arrived.
    O(log n) per checkpoint instead of O(n) per minute.
    Each signal gets 3 checkpoints: 15m, 1h, 4h (heap items pop when their time arrives).
    """
    global _pending_outcomes, _outcome_heap

    def _calc_outcome(direction: str, entry: float, current: float) -> str:
        """Determine WIN/LOSS based on direction and price movement."""
        pnl = current - entry
        return "WIN" if (direction == "UP" and pnl > 0) or (direction == "DOWN" and pnl < 0) else "LOSS"

    while True:
        try:
            await asyncio.sleep(30)  # Check every 30s (heap pops are O(log n), very fast)
            now_ts = int(datetime.now(timezone.utc).timestamp())

            # Get current price once per loop
            candle = engine.get_last_candle("1m")
            if not candle or not candle.get("price"):
                continue

            current_price = candle["price"]
            atr = candle.get("atr", 0)

            # Update min/max for ALL pending signals every 30s — continuous MAE/MFE tracking
            # so checkpoints see the true worst drawdown / best excursion, not just the
            # price at checkpoint-fire time.
            with _state_lock:
                for sid in list(_pending_outcomes.keys()):
                    ft, dir_, ep, mn, mx = _pending_outcomes[sid]
                    _pending_outcomes[sid] = (ft, dir_, ep, min(mn, current_price), max(mx, current_price))

            # Prune stale _recent_signals entries (older than 5-minute confluence window).
            # Without this, buckets that never fire again grow forever.
            with _state_lock:
                stale = [k for k, entries in _recent_signals.items()
                         if all((now_ts - e[1]) > 300 for e in entries)]
                for k in stale:
                    del _recent_signals[k]

            # Pop checkpoints that have arrived (heap maintains order).
            # Cap at 20 per 30-second tick to prevent a DB write burst on restart.
            processed_this_tick = 0
            while processed_this_tick < 20:
                # ── Phase 1: pop + capture state under lock ────────────────────
                skip = False
                check_ts = check_type = signal_id = None
                fired_ts = direction = entry_price = min_price = max_price = None
                is_past_due = False

                with _state_lock:
                    if not _outcome_heap or _outcome_heap[0][0] > now_ts:
                        break

                    check_ts, check_type, signal_id = heapq.heappop(_outcome_heap)

                    if signal_id not in _pending_outcomes:
                        skip = True  # already completed elsewhere, don't count
                    else:
                        fired_ts, direction, entry_price, min_price, max_price = _pending_outcomes[signal_id]
                        # A checkpoint is "past-due" when it popped more than 90s after its
                        # scheduled time — meaning the server was down during the window.
                        # We handle the price fetch outside the lock (it's async).
                        is_past_due = (now_ts - check_ts) > 90

                        if not is_past_due:
                            # Live checkpoint: fold current price while holding the lock
                            min_price = min(min_price, current_price)
                            max_price = max(max_price, current_price)

                        # Single checkpoint per signal — always remove after it fires
                        _pending_outcomes.pop(signal_id, None)

                if skip:
                    continue

                # ── Phase 2: determine the price to evaluate against ───────────
                # For live checkpoints: use the current tick price (already folded above).
                # For past-due checkpoints: fetch the actual Binance close price from that
                # minute so the outcome reflects what really happened, not today's price.
                if is_past_due:
                    hist = await _fetch_price_at(check_ts)
                    if hist is not None:
                        outcome_price = hist
                        min_price = min(min_price, hist)
                        max_price = max(max_price, hist)
                        logger.info(
                            f"  → Past-due {check_type} signal_id={signal_id}: "
                            f"historical {hist:.2f} ({now_ts - check_ts}s late)"
                        )
                    else:
                        # Binance fetch failed — fall back to live price with a warning
                        outcome_price = current_price
                        min_price = min(min_price, current_price)
                        max_price = max(max_price, current_price)
                        logger.warning(
                            f"  → Past-due {check_type} signal_id={signal_id}: "
                            f"historical fetch failed, using live {current_price:.2f}"
                        )
                else:
                    outcome_price = current_price  # already folded into min/max above

                # ── Phase 3: compute metrics and write to DB ───────────────────
                mae_pct = ((min_price - entry_price) / entry_price * 100) if direction == "UP" else ((max_price - entry_price) / entry_price * 100)
                mfe_pct = ((max_price - entry_price) / entry_price * 100) if direction == "UP" else ((min_price - entry_price) / entry_price * 100)
                pnl_1atr = ((outcome_price - entry_price) / atr) if atr > 0 else None

                target_1r = entry_price + atr if direction == "UP" else entry_price - atr
                target_2r = entry_price + 2 * atr if direction == "UP" else entry_price - 2 * atr
                hit_1r_target = 1 if ((direction == "UP" and max_price >= target_1r) or (direction == "DOWN" and min_price <= target_1r)) else 0
                hit_2r_target = 1 if ((direction == "UP" and max_price >= target_2r) or (direction == "DOWN" and min_price <= target_2r)) else 0

                outcome = _calc_outcome(direction, entry_price, outcome_price)

                db.write_outcome_checkpoint(
                    signal_id, check_type, outcome_price, outcome,
                    mae_pct=round(mae_pct, 2), mfe_pct=round(mfe_pct, 2),
                    pnl_1atr=round(pnl_1atr, 2) if pnl_1atr else None,
                    hit_1r_target=hit_1r_target, hit_2r_target=hit_2r_target,
                )
                logger.info(f"  ✓ {check_type} outcome for signal_id={signal_id}: {outcome}")

                processed_this_tick += 1

        except Exception as exc:
            logger.error(f"Outcome check loop error: {exc}")


async def _resolve_polymarket_loop() -> None:
    """
    Every 60s, resolve Polymarket trades whose window ended at least
    POLYMARKET_RESOLUTION_DELAY seconds ago and are still pending.
    Calls get_market_resolution() — the pluggable slot (currently a placeholder that
    returns None, so trades simply stay pending until the owner's resolver is added).
    Caps at 20 resolutions per tick to mirror _check_outcomes_loop's cap.
    """
    while True:
        try:
            await asyncio.sleep(60)
            if not POLYMARKET_ENABLED:
                continue
            now_ts = int(datetime.now(timezone.utc).timestamp())
            pending = db.get_unresolved_polymarket_trades()
            due = [t for t in pending
                   if (t["window_end"] + POLYMARKET_RESOLUTION_DELAY) <= now_ts]

            for trade in due[:20]:
                resolution = await asyncio.to_thread(
                    get_market_resolution,
                    trade["slug"], trade["window_start"], trade["window_end"],
                    trade.get("up_token_id"), trade.get("dn_token_id"),
                )
                if resolution not in ("UP", "DOWN"):
                    db.increment_polymarket_resolve_attempts(trade["id"])
                    attempts = (trade.get("resolve_attempts") or 0) + 1
                    if attempts >= 20:
                        logger.warning(
                            f"  ✗ PM giving up on {trade['slug']} after {attempts} attempts — marking UNRESOLVABLE"
                        )
                        db.update_polymarket_outcome(
                            trade["id"], "UNRESOLVABLE", "UNRESOLVABLE",
                            0.0, 0.0, 0.0, now_ts,
                        )
                    continue  # not resolvable yet — retry next tick

                ep = trade["entry_price"]
                outcome = "WIN" if resolution == trade["direction"] else "LOSS"
                pnl_per_dollar = ((1.0 - ep) / ep) if outcome == "WIN" else -1.0
                pnl_flat  = (trade["flat_stake"]  or 0.0) * pnl_per_dollar
                pnl_kelly = (trade["kelly_stake"] or 0.0) * pnl_per_dollar

                db.update_polymarket_outcome(
                    trade["id"], resolution, outcome,
                    round(pnl_per_dollar, 4), round(pnl_flat, 2), round(pnl_kelly, 2),
                    resolved_at=now_ts,
                )
                logger.info(
                    f"  ✓ PM resolved {trade['slug']} {resolution} ({outcome}) "
                    f"flat=${pnl_flat:.2f}"
                )
        except Exception as exc:
            logger.error(f"_resolve_polymarket_loop error: {exc}")


_MOMENTUM_CSV_COLUMNS = [
    "ts", "datetime_utc", "phase",
    "candle_color", "streak", "btc_price",
    "state_before", "state_after", "direction",
    "slot_start", "entry_price", "up_price", "dn_price",
    "seconds_into_window", "api_error", "outcome", "pnl_flat",
    "displacement_pct", "market_up_price", "market_dn_price",
    "p_green_source", "p_green", "predicted_direction",
]


def _rotate_csv_if_header_stale(csv_path, columns: list[str]) -> None:
    """
    If csv_path already exists with an OLDER header (fewer/different columns —
    e.g. before phase/p_green parity columns were added), rename it aside with
    a timestamp suffix so old rows aren't silently misaligned under a new
    header. The writer then starts a fresh file with the current header.
    """
    if not csv_path.exists() or csv_path.stat().st_size == 0:
        return
    try:
        with open(csv_path, "r", newline="", encoding="utf-8") as f:
            first_line = f.readline().strip()
        if first_line == ",".join(columns):
            return
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        rotated = csv_path.with_name(f"{csv_path.stem}.pre_{stamp}{csv_path.suffix}")
        csv_path.rename(rotated)
        logger.info(f"Rotated stale-schema CSV {csv_path.name} -> {rotated.name}")
    except Exception as exc:
        logger.error(f"_rotate_csv_if_header_stale({csv_path}) error: {exc}")


def _write_momentum_csv_row(row_data: dict) -> None:
    """Append one row to data/momentum_MF1.csv. Creates file + header if needed."""
    try:
        csv_path = DATA_DIR / "momentum_MF1.csv"
        _rotate_csv_if_header_stale(csv_path, _MOMENTUM_CSV_COLUMNS)
        is_new   = not csv_path.exists() or csv_path.stat().st_size == 0
        with open(csv_path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(_MOMENTUM_CSV_COLUMNS)
            w.writerow([row_data.get(c, "") for c in _MOMENTUM_CSV_COLUMNS])
    except Exception as exc:
        logger.error(f"_write_momentum_csv_row error: {exc}")


async def _fetch_momentum_prices(trade_id: int, direction: str | None, slot_start: int, now_ts: int) -> None:
    """
    Fetch Polymarket UP/DOWN prices for this slot and patch them onto the
    already-written momentum_trades row. Fire-and-forget, never raises.

    Runs for EVERY bar — bet or skip — so the trade log always shows what slot
    the system was watching and what the live market price was, even when no
    bet was placed. ``direction`` is None for skipped bars: up_price/dn_price
    are still recorded, but entry_price/entry_token stay None (no position).
    """
    try:
        # slot_start is already the TARGET slot (candle_ts + 300).
        # now_ts here is the bar-close timestamp, captured BEFORE any network call —
        # only good enough for this cheap early-exit gate. The value actually stored
        # as seconds_into_window is recomputed below, after the Polymarket calls
        # complete, so it reflects when we actually got the price (see momentum.md).
        seconds_since_open = now_ts - slot_start
        if seconds_since_open > MOMENTUM_ENTRY_WINDOW:
            logger.info(f"  MF1 price-skip id={trade_id}: {seconds_since_open}s after slot opened")
            db.update_momentum_prices(trade_id, api_error="entry_window_expired")
            return

        slug      = f"btc-updown-5m-{slot_start}"
        t0        = time.monotonic()
        token_ids = await asyncio.to_thread(get_token_ids, slug)
        prices    = await asyncio.to_thread(get_prices, *token_ids) if token_ids else None
        latency   = int((time.monotonic() - t0) * 1000)

        # Fresh timestamp taken right after the Polymarket calls actually completed —
        # this is the real "when did we get this price" moment, not the bar-close time.
        fetch_done_ts      = int(datetime.now(timezone.utc).timestamp())
        seconds_since_open = fetch_done_ts - slot_start

        up_token = token_ids[0] if token_ids else None
        dn_token = token_ids[1] if token_ids else None

        entry_price = entry_token = None
        if prices and direction is not None:
            entry_price = prices["up"] if direction == "UP" else prices["dn"]
            entry_token = up_token    if direction == "UP" else dn_token

        api_error = None
        if not token_ids:
            api_error = "token_id_fetch_failed"
        elif not prices:
            api_error = "price_fetch_failed"
        elif entry_price is not None and entry_price <= 0.01:
            api_error = "price_stale_settled"
            entry_price = None

        db.update_momentum_prices(trade_id,
            up_token_id         = up_token,
            dn_token_id         = dn_token,
            entry_token_id      = entry_token,
            entry_price         = entry_price,
            up_price            = prices["up"] if prices else None,
            dn_price            = prices["dn"] if prices else None,
            seconds_into_window = seconds_since_open,
            fetch_latency_ms    = latency,
            api_error           = api_error,
        )
        logger.info(
            f"  ⚡ MF1 prices id={trade_id} dir={direction or 'SKIP'} entry={entry_price} "
            f"up={prices['up'] if prices else None} secs_in={seconds_since_open} err={api_error}"
        )
    except Exception as exc:
        logger.error(f"_fetch_momentum_prices error: {exc}")


_MOMENTUM_PERIOD_TF = {"15m": 900, "4h": 14400}


def _write_momentum_csv_row_tf(tf: str, row_data: dict) -> None:
    """Append one row to data/momentum_MF1_{tf}.csv. Creates file + header if needed."""
    try:
        csv_path = DATA_DIR / f"momentum_MF1_{tf}.csv"
        _rotate_csv_if_header_stale(csv_path, _MOMENTUM_CSV_COLUMNS)
        is_new   = not csv_path.exists() or csv_path.stat().st_size == 0
        with open(csv_path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(_MOMENTUM_CSV_COLUMNS)
            w.writerow([row_data.get(c, "") for c in _MOMENTUM_CSV_COLUMNS])
    except Exception as exc:
        logger.error(f"_write_momentum_csv_row_tf({tf}) error: {exc}")


async def _fetch_momentum_prices_tf(
    tf: str, trade_id: int, direction: str | None, slot_start: int, now_ts: int,
) -> None:
    """Same logic as _fetch_momentum_prices, generalized for the 15m/4h tables.
    Runs for EVERY bar — bet or skip — so the log always shows the live market
    price even when no bet was placed."""
    try:
        # now_ts here is the bar-close timestamp, captured BEFORE any network call —
        # only good enough for this cheap early-exit gate. The value actually stored
        # as seconds_into_window is recomputed below, after the Polymarket calls
        # complete, so it reflects when we actually got the price.
        seconds_since_open = now_ts - slot_start
        if seconds_since_open > MOMENTUM_ENTRY_WINDOW:
            logger.info(f"  MF1-{tf} price-skip id={trade_id}: {seconds_since_open}s after slot opened")
            db.update_momentum_prices_tf(tf, trade_id, api_error="entry_window_expired")
            return

        slug      = get_slug_for_tf(slot_start, tf)
        t0        = time.monotonic()
        token_ids = await asyncio.to_thread(get_token_ids, slug)
        prices    = await asyncio.to_thread(get_prices, *token_ids) if token_ids else None
        latency   = int((time.monotonic() - t0) * 1000)

        # Fresh timestamp taken right after the Polymarket calls actually completed —
        # this is the real "when did we get this price" moment, not the bar-close time.
        fetch_done_ts      = int(datetime.now(timezone.utc).timestamp())
        seconds_since_open = fetch_done_ts - slot_start

        up_token = token_ids[0] if token_ids else None
        dn_token = token_ids[1] if token_ids else None

        entry_price = entry_token = None
        if prices and direction is not None:
            entry_price = prices["up"] if direction == "UP" else prices["dn"]
            entry_token = up_token    if direction == "UP" else dn_token

        api_error = None
        if not token_ids:
            api_error = "token_id_fetch_failed"
        elif not prices:
            api_error = "price_fetch_failed"
        elif entry_price is not None and entry_price <= 0.01:
            api_error = "price_stale_settled"
            entry_price = None

        db.update_momentum_prices_tf(tf, trade_id,
            up_token_id         = up_token,
            dn_token_id         = dn_token,
            entry_token_id      = entry_token,
            entry_price         = entry_price,
            up_price            = prices["up"] if prices else None,
            dn_price            = prices["dn"] if prices else None,
            seconds_into_window = seconds_since_open,
            fetch_latency_ms    = latency,
            api_error           = api_error,
        )
        logger.info(
            f"  ⚡ MF1-{tf} prices id={trade_id} dir={direction or 'SKIP'} entry={entry_price} "
            f"up={prices['up'] if prices else None} secs_in={seconds_since_open} err={api_error}"
        )
    except Exception as exc:
        logger.error(f"_fetch_momentum_prices_tf({tf}) error: {exc}")


async def _resolve_momentum_loop_tf(tf: str) -> None:
    """Every 60s, resolve momentum_trades_{tf} rows whose slot ended at least
    POLYMARKET_RESOLUTION_DELAY ago. Same logic as _resolve_momentum_loop (5m)."""
    period = _MOMENTUM_PERIOD_TF[tf]
    while True:
        try:
            await asyncio.sleep(60)
            if not MOMENTUM_ENABLED:
                continue
            now_ts  = int(datetime.now(timezone.utc).timestamp())
            pending = db.get_unresolved_momentum_trades_tf(tf)
            due     = [t for t in pending if (t["slot_start"] + period + POLYMARKET_RESOLUTION_DELAY) <= now_ts]

            for trade in due[:20]:
                slot_start = trade["slot_start"]
                slot_end   = slot_start + period
                slug       = trade["slug"] or get_slug_for_tf(slot_start, tf)
                resolution = await asyncio.to_thread(
                    get_market_resolution,
                    slug, slot_start, slot_end,
                    trade.get("up_token_id"), trade.get("dn_token_id"),
                )
                if resolution not in ("UP", "DOWN"):
                    db.increment_momentum_resolve_attempts_tf(tf, trade["id"])
                    continue

                ep      = trade["entry_price"]
                outcome = "WIN" if resolution == trade["direction"] else "LOSS"
                pnl_per_dollar = ((1.0 - ep) / ep) if outcome == "WIN" else -1.0
                pnl_flat = (trade["flat_stake"] or 0.0) * pnl_per_dollar

                db.update_momentum_outcome_tf(
                    tf, trade["id"], resolution, outcome,
                    round(pnl_flat, 2), now_ts,
                )
                logger.info(
                    f"  ✓ MF1-{tf} resolved {slug} {resolution} ({outcome}) flat=${pnl_flat:.2f}"
                )
        except Exception as exc:
            logger.error(f"_resolve_momentum_loop_tf({tf}) error: {exc}")


async def _resolve_momentum_loop() -> None:
    """Every 60s, resolve momentum_trades whose slot ended at least 300s ago."""
    while True:
        try:
            await asyncio.sleep(60)
            if not MOMENTUM_ENABLED:
                continue
            now_ts  = int(datetime.now(timezone.utc).timestamp())
            pending = db.get_unresolved_momentum_trades()
            due     = [t for t in pending if (t["slot_start"] + 300 + POLYMARKET_RESOLUTION_DELAY) <= now_ts]

            for trade in due[:20]:
                slot_start = trade["slot_start"]
                slot_end   = slot_start + 300
                slug       = trade["slug"] or f"btc-updown-5m-{slot_start}"
                resolution = await asyncio.to_thread(
                    get_market_resolution,
                    slug, slot_start, slot_end,
                    trade.get("up_token_id"), trade.get("dn_token_id"),
                )
                if resolution not in ("UP", "DOWN"):
                    db.increment_momentum_resolve_attempts(trade["id"])
                    continue

                ep      = trade["entry_price"]
                outcome = "WIN" if resolution == trade["direction"] else "LOSS"
                pnl_per_dollar = ((1.0 - ep) / ep) if outcome == "WIN" else -1.0
                pnl_flat = (trade["flat_stake"] or 0.0) * pnl_per_dollar

                db.update_momentum_outcome(
                    trade["id"], resolution, outcome,
                    round(pnl_flat, 2), now_ts,
                )
                logger.info(
                    f"  ✓ MF1 resolved {slug} {resolution} ({outcome}) flat=${pnl_flat:.2f}"
                )
        except Exception as exc:
            logger.error(f"_resolve_momentum_loop error: {exc}")


# ── MF2 — Pure Continuation + Predictive Early Entry ─────────────────────────

_MF2_CSV_COLUMNS = [
    "ts", "datetime_utc", "phase",
    "candle_open_price", "price_at_check", "displacement_pct", "local_p_green",
    "market_up_price", "market_dn_price", "p_green_source", "p_green",
    "predicted_direction", "actual_color", "confirmed",
    "state_before", "state_after", "direction",
    "slot_start", "seconds_into_window",
    "entry_price", "up_price", "dn_price",
    "api_error", "outcome", "pnl_flat",
]


def _write_mf2_csv_row(row_data: dict) -> None:
    """Append one row to data/momentum_MF2.csv. Creates file + header if needed."""
    try:
        csv_path = DATA_DIR / "momentum_MF2.csv"
        is_new   = not csv_path.exists() or csv_path.stat().st_size == 0
        with open(csv_path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(_MF2_CSV_COLUMNS)
            w.writerow([row_data.get(c, "") for c in _MF2_CSV_COLUMNS])
    except Exception as exc:
        logger.error(f"_write_mf2_csv_row error: {exc}")


async def _fetch_mf2_prices(trade_id: int, direction: str | None, slot_start: int) -> None:
    """
    Fetch Polymarket UP/DOWN prices for this slot and patch them onto the
    already-written momentum_trades_mf2 row. Fire-and-forget, never raises.

    Unlike MF1's fetch (which always finds a live slug since it only runs at
    bar close, after the slot has already opened), MF2's EARLY phase can fire
    up to ~30s BEFORE the slot opens — the Polymarket market may not exist
    yet. This polls get_token_ids on a short interval until either the slug
    appears or the entry-window budget (slot_start + MF2_ENTRY_WINDOW) runs out.
    """
    try:
        slug = f"btc-updown-5m-{slot_start}"
        deadline = slot_start + MF2_ENTRY_WINDOW
        token_ids = None
        t0 = time.monotonic()
        while True:
            now_ts = int(datetime.now(timezone.utc).timestamp())
            if now_ts > deadline:
                break
            token_ids = await asyncio.to_thread(get_token_ids, slug)
            if token_ids:
                break
            await asyncio.sleep(1.5)

        now_ts = int(datetime.now(timezone.utc).timestamp())
        seconds_since_open = now_ts - slot_start  # negative = fetched before slot opened
        latency = int((time.monotonic() - t0) * 1000)

        if not token_ids:
            logger.info(f"  MF2 price-skip id={trade_id}: slug never went live within entry window")
            db.update_mf2_prices(trade_id, seconds_into_window=seconds_since_open,
                                  fetch_latency_ms=latency, api_error="token_id_fetch_failed")
            return

        prices = await asyncio.to_thread(get_prices, *token_ids)
        up_token, dn_token = token_ids

        entry_price = entry_token = None
        if prices and direction is not None:
            entry_price = prices["up"] if direction == "UP" else prices["dn"]
            entry_token = up_token    if direction == "UP" else dn_token

        api_error = None
        if not prices:
            api_error = "price_fetch_failed"
        elif entry_price is not None and entry_price <= 0.01:
            api_error = "price_stale_settled"
            entry_price = None

        db.update_mf2_prices(trade_id,
            up_token_id         = up_token,
            dn_token_id         = dn_token,
            entry_token_id      = entry_token,
            entry_price         = entry_price,
            up_price            = prices["up"] if prices else None,
            dn_price            = prices["dn"] if prices else None,
            seconds_into_window = seconds_since_open,
            fetch_latency_ms    = latency,
            api_error           = api_error,
        )
        logger.info(
            f"  ⚡ MF2 prices id={trade_id} dir={direction or 'SKIP'} entry={entry_price} "
            f"up={prices['up'] if prices else None} secs_in={seconds_since_open} err={api_error}"
        )
    except Exception as exc:
        logger.error(f"_fetch_mf2_prices error: {exc}")


def _mf2_settlement_color(resolution: str) -> str:
    """Map a Gamma settlement ('UP'/'DOWN') onto the 'green'/'red' color vocabulary
    the predicted/actual badge already uses."""
    return "green" if resolution == "UP" else "red"


async def _resolve_mf2_loop() -> None:
    """
    Every 60s, resolve momentum_trades_mf2 rows whose slot ended at least
    MF2_RESOLUTION_DELAY ago (fixed 120s after the market's own window_end,
    regardless of timeframe — NOT the longer POLYMARKET_RESOLUTION_DELAY used by
    MF1, and NOT gated on Binance's candle in any way). This single Gamma query
    is also what now drives the predicted/actual/confirmed badge for EARLY bets
    (see patch_mf2_bar_close below) — there is no Binance-derived "actual" left
    in the MF2 pipeline.
    """
    while True:
        try:
            await asyncio.sleep(60)
            if not MF2_ENABLED:
                continue
            now_ts  = int(datetime.now(timezone.utc).timestamp())
            pending = db.get_unresolved_mf2_trades()
            due     = [t for t in pending if (t["slot_start"] + 300 + MF2_RESOLUTION_DELAY) <= now_ts]

            for trade in due[:20]:
                slot_start = trade["slot_start"]
                slot_end   = slot_start + 300
                slug       = trade["slug"] or f"btc-updown-5m-{slot_start}"
                resolution = await asyncio.to_thread(
                    get_market_resolution,
                    slug, slot_start, slot_end,
                    trade.get("up_token_id"), trade.get("dn_token_id"),
                )
                if resolution not in ("UP", "DOWN"):
                    attempts = (trade.get("resolve_attempts") or 0) + 1
                    db.increment_mf2_resolve_attempts(trade["id"])
                    if attempts in (10, 30, 60, 120, 360, 720, 1440):
                        logger.error(
                            f"  ⚠ MF2 {slug} still unresolved after {attempts} attempts "
                            f"(~{attempts}min) — Gamma market may be stuck (id={trade['id']})"
                        )
                    continue

                predicted_direction = trade.get("predicted_direction")
                if predicted_direction:
                    confirmed = int(predicted_direction == resolution)
                    db.patch_mf2_bar_close(trade["id"], _mf2_settlement_color(resolution), confirmed)

                ep = trade["entry_price"]
                outcome = "WIN" if resolution == trade["direction"] else "LOSS"
                if ep:
                    pnl_per_dollar = ((1.0 - ep) / ep) if outcome == "WIN" else -1.0
                    pnl_flat = (trade["flat_stake"] or 0.0) * pnl_per_dollar
                else:
                    pnl_flat = 0.0
                    logger.warning(
                        f"  MF2 {slug} resolved {resolution} but entry_price is missing — "
                        f"outcome recorded, PnL left at $0 (id={trade['id']})"
                    )

                db.update_mf2_outcome(
                    trade["id"], resolution, outcome,
                    round(pnl_flat, 2), now_ts,
                )
                logger.info(
                    f"  ✓ MF2 resolved {slug} {resolution} ({outcome}) flat=${pnl_flat:.2f}"
                )
        except Exception as exc:
            logger.error(f"_resolve_mf2_loop error: {exc}")


# ── MF2-15m / MF2-4h — same logic as the 5m functions above, generalized by tf ──

def _write_mf2_csv_row_tf(tf: str, row_data: dict) -> None:
    """Append one row to data/momentum_MF2_{tf}.csv. Creates file + header if needed."""
    try:
        csv_path = DATA_DIR / f"momentum_MF2_{tf}.csv"
        is_new   = not csv_path.exists() or csv_path.stat().st_size == 0
        with open(csv_path, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(_MF2_CSV_COLUMNS)
            w.writerow([row_data.get(c, "") for c in _MF2_CSV_COLUMNS])
    except Exception as exc:
        logger.error(f"_write_mf2_csv_row_tf({tf}) error: {exc}")


async def _fetch_mf2_prices_tf(tf: str, trade_id: int, direction: str | None, slot_start: int) -> None:
    """Same logic as _fetch_mf2_prices, generalized for the 15m/4h tables."""
    try:
        slug     = get_slug_for_tf(slot_start, tf)
        deadline = slot_start + MF2_ENTRY_WINDOW
        token_ids = None
        t0 = time.monotonic()
        while True:
            now_ts = int(datetime.now(timezone.utc).timestamp())
            if now_ts > deadline:
                break
            token_ids = await asyncio.to_thread(get_token_ids, slug)
            if token_ids:
                break
            await asyncio.sleep(1.5)

        now_ts = int(datetime.now(timezone.utc).timestamp())
        seconds_since_open = now_ts - slot_start
        latency = int((time.monotonic() - t0) * 1000)

        if not token_ids:
            logger.info(f"  MF2-{tf} price-skip id={trade_id}: slug never went live within entry window")
            db.update_mf2_prices_tf(tf, trade_id, seconds_into_window=seconds_since_open,
                                     fetch_latency_ms=latency, api_error="token_id_fetch_failed")
            return

        prices = await asyncio.to_thread(get_prices, *token_ids)
        up_token, dn_token = token_ids

        entry_price = entry_token = None
        if prices and direction is not None:
            entry_price = prices["up"] if direction == "UP" else prices["dn"]
            entry_token = up_token    if direction == "UP" else dn_token

        api_error = None
        if not prices:
            api_error = "price_fetch_failed"
        elif entry_price is not None and entry_price <= 0.01:
            api_error = "price_stale_settled"
            entry_price = None

        db.update_mf2_prices_tf(tf, trade_id,
            up_token_id         = up_token,
            dn_token_id         = dn_token,
            entry_token_id      = entry_token,
            entry_price         = entry_price,
            up_price            = prices["up"] if prices else None,
            dn_price            = prices["dn"] if prices else None,
            seconds_into_window = seconds_since_open,
            fetch_latency_ms    = latency,
            api_error           = api_error,
        )
        logger.info(
            f"  ⚡ MF2-{tf} prices id={trade_id} dir={direction or 'SKIP'} entry={entry_price} "
            f"up={prices['up'] if prices else None} secs_in={seconds_since_open} err={api_error}"
        )
    except Exception as exc:
        logger.error(f"_fetch_mf2_prices_tf({tf}) error: {exc}")


async def _resolve_mf2_loop_tf(tf: str) -> None:
    """Every 60s, resolve momentum_trades_mf2_{tf} rows whose slot ended at least
    MF2_RESOLUTION_DELAY (fixed 120s) ago. Same logic as _resolve_mf2_loop (5m)."""
    period = _MOMENTUM_PERIOD_TF[tf]
    while True:
        try:
            await asyncio.sleep(60)
            if not MF2_ENABLED:
                continue
            now_ts  = int(datetime.now(timezone.utc).timestamp())
            pending = db.get_unresolved_mf2_trades_tf(tf)
            due     = [t for t in pending if (t["slot_start"] + period + MF2_RESOLUTION_DELAY) <= now_ts]

            for trade in due[:20]:
                slot_start = trade["slot_start"]
                slot_end   = slot_start + period
                slug       = trade["slug"] or get_slug_for_tf(slot_start, tf)
                resolution = await asyncio.to_thread(
                    get_market_resolution,
                    slug, slot_start, slot_end,
                    trade.get("up_token_id"), trade.get("dn_token_id"),
                )
                if resolution not in ("UP", "DOWN"):
                    attempts = (trade.get("resolve_attempts") or 0) + 1
                    db.increment_mf2_resolve_attempts_tf(tf, trade["id"])
                    if attempts in (10, 30, 60, 120, 360, 720, 1440):
                        logger.error(
                            f"  ⚠ MF2-{tf} {slug} still unresolved after {attempts} attempts "
                            f"(~{attempts}min) — Gamma market may be stuck (id={trade['id']})"
                        )
                    continue

                predicted_direction = trade.get("predicted_direction")
                if predicted_direction:
                    confirmed = int(predicted_direction == resolution)
                    db.patch_mf2_bar_close_tf(tf, trade["id"], _mf2_settlement_color(resolution), confirmed)

                ep = trade["entry_price"]
                outcome = "WIN" if resolution == trade["direction"] else "LOSS"
                if ep:
                    pnl_per_dollar = ((1.0 - ep) / ep) if outcome == "WIN" else -1.0
                    pnl_flat = (trade["flat_stake"] or 0.0) * pnl_per_dollar
                else:
                    pnl_flat = 0.0
                    logger.warning(
                        f"  MF2-{tf} {slug} resolved {resolution} but entry_price is missing — "
                        f"outcome recorded, PnL left at $0 (id={trade['id']})"
                    )

                db.update_mf2_outcome_tf(
                    tf, trade["id"], resolution, outcome,
                    round(pnl_flat, 2), now_ts,
                )
                logger.info(
                    f"  ✓ MF2-{tf} resolved {slug} {resolution} ({outcome}) flat=${pnl_flat:.2f}"
                )
        except Exception as exc:
            logger.error(f"_resolve_mf2_loop_tf({tf}) error: {exc}")


def _row_to_candle(row) -> dict:
    """Convert last DataFrame row to a clean dict for the dashboard."""
    def f(key, default=0):
        try:
            v = row.get(key, default)
            return float(v) if v == v else default   # NaN guard
        except Exception:
            return default

    return {
        "price":     round(f("close"), 2),
        "open":      round(f("open"),  2),
        "high":      round(f("high"),  2),
        "low":       round(f("low"),   2),
        "streak":    int(f("streak")),
        "rsi14":     round(f("rsi14", 50), 1),
        "vratio":    round(f("vratio", 1),  2),
        "vwapd_pct": round(f("vwapd") * 100, 3),
        "bull":      int(f("bull")),
        "above50":   int(f("above50")),
        "pctb":      round(f("pctb", 0.5), 3),
        "bw":        round(f("bw"),    4),
        "bwmin":     round(f("bwmin"), 4),
        "atr":       round(f("atr"),   2),
        "rv_pct":    round(f("rv_pct", 50), 1),
        "vrank":     round(f("vrank", 50), 1),
        "session":   str(row.get("session", "")),
        "dow":       int(f("dow")),
        "ts":        int(f("timestamp")),
    }


def _mf2_check_early_entry(tick_data: dict) -> None:
    """
    Called on every 'tick' event. Detects (synchronously, on the engine
    thread) the single moment per 5m bar where MF2_EARLY_CHECK_OFFSET
    seconds have elapsed, then hands off to the async resolver — fetching
    Polymarket's current-bar price is network I/O and must not block the
    engine thread (see MF2_IMPLEMENTATION_PLAN.md Revision 2).
    """
    global _mf2_last_early_bar

    now_wall     = time.time()
    bar_start_5m = (int(now_wall) // 300) * 300
    seconds_in   = int(now_wall) - bar_start_5m

    if seconds_in < MF2_EARLY_CHECK_OFFSET or bar_start_5m == _mf2_last_early_bar:
        return

    candle_open = engine.get_candle_open(bar_start_5m)
    if candle_open is None or candle_open <= 0:
        return  # not buffered yet — retry on the next tick, still well within the offset window

    _mf2_last_early_bar = bar_start_5m  # mark fired even if the rest below fails — never re-fire this bar

    current_price = tick_data.get("price")
    slot_start    = bar_start_5m + 300

    if _loop:
        _loop.call_soon_threadsafe(
            lambda bs=bar_start_5m, ss=slot_start, co=candle_open, cp=current_price:
                _loop.create_task(_mf2_resolve_early_check(bs, ss, co, cp))
        )
    else:
        logger.error("_mf2_check_early_entry: no event loop available — early check dropped for this bar")


async def _mf2_resolve_early_check(bar_start_5m: int, slot_start: int, candle_open: float, current_price: float) -> None:
    """
    The async half of the early check. Fetches Polymarket's price for the
    CURRENT (about-to-close) bar's own market — slug btc-updown-5m-{bar_start_5m},
    NOT the next slot we're betting into — and uses it as the green-probability
    signal in preference to the local displacement heuristic (see
    MomentumStrategyMF2.resolve_early_check and MF2_IMPLEMENTATION_PLAN.md
    Revision 2 for the rationale). That market has been trading on real order
    flow for ~4.5 minutes by now, so it should normally be live; if the fetch
    fails for any reason this falls back to the local displacement estimate
    rather than skipping the bar.
    """
    current_slug   = f"btc-updown-5m-{bar_start_5m}"
    entry_slug     = f"btc-updown-5m-{slot_start}"
    market_p_green = None
    market_up = market_dn = None

    if MF2_USE_POLYMARKET_SIGNAL:
        try:
            token_ids = await asyncio.to_thread(get_token_ids, current_slug)
            prices    = await asyncio.to_thread(get_prices, *token_ids) if token_ids else None
            if prices:
                market_up, market_dn = prices["up"], prices["dn"]
                denom = market_up + market_dn
                if denom > 0:
                    market_p_green = market_up / denom
        except Exception as exc:
            logger.error(f"_mf2_resolve_early_check current-bar price fetch error: {exc}")
            # market_p_green stays None — resolve_early_check() falls back to displacement

    try:
        result = _mf2.resolve_early_check(candle_open, current_price, market_p_green)
    except Exception as exc:
        logger.error(f"_mf2_resolve_early_check resolve_early_check error: {exc}")
        return

    predicted = result["predicted_direction"]
    phase     = "EARLY" if predicted else "SKIP_LOW_CONFIDENCE"
    now_ts    = int(datetime.now(timezone.utc).timestamp())

    trade_id = db.write_mf2_trade({
        "ts":                  now_ts,
        "phase":               phase,
        "candle_open_price":   candle_open,
        "price_at_check":      current_price,
        "displacement_pct":    result["displacement_pct"],
        "local_p_green":       result["local_p_green"],
        "market_up_price":     market_up,
        "market_dn_price":     market_dn,
        "p_green_source":      result["source"],
        "p_green":             result["p_green"],
        "predicted_direction": predicted,
        "state_before":        "active",
        "state_after":         "active",
        "direction":           predicted,
        "btc_price":           current_price,
        "slot_start":          slot_start,
        "slug":                entry_slug,
        "flat_stake":          MF2_FLAT_STAKE,
    })

    _write_mf2_csv_row({
        "ts":                  now_ts,
        "datetime_utc":        datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "phase":               phase,
        "candle_open_price":   candle_open,
        "price_at_check":      current_price,
        "displacement_pct":    round(result["displacement_pct"], 4),
        "local_p_green":       round(result["local_p_green"], 4),
        "p_green":             round(result["p_green"], 4),
        "p_green_source":      result["source"],
        "market_up_price":     market_up,
        "market_dn_price":     market_dn,
        "predicted_direction": predicted or "",
        "state_before":        "active",
        "state_after":         "active",
        "direction":           predicted or "SKIP",
        "slot_start":          slot_start,
    })

    if _queue is not None:
        _queue.put_nowait({
            "type":              "momentum_update",
            "tf":                "5m-mf2",
            "state":             "active",
            "phase":             phase,
            "p_green":           result["p_green"],
            "p_green_source":    result["source"],
            "market_up_price":   market_up,
            "market_dn_price":   market_dn,
            "predicted":         predicted,
            "displacement_pct":  result["displacement_pct"],
            "slot_start":        slot_start,
            "ts":                now_ts,
        })

    logger.info(
        f"⚡ MF2 EARLY  phase={phase}  source={result['source']}  p_green={result['p_green']:.3f}  "
        f"(local={result['local_p_green']:.3f}  mkt_up={market_up}  mkt_dn={market_dn})  "
        f"predicted={predicted or 'NONE'}  id={trade_id}"
    )

    if predicted:
        _mf2_pending_early[slot_start] = (trade_id, predicted)
        if _loop:
            _loop.call_soon_threadsafe(
                lambda tid=trade_id, d=predicted, ss=slot_start:
                    _loop.create_task(_fetch_mf2_prices(tid, d, ss))
            )


def _mf2_check_early_entry_tf(tf: str, tick_data: dict) -> None:
    """
    Same idea as _mf2_check_early_entry, generalized for MF2-15m / MF2-4h —
    fires ~30s before THAT timeframe's bar closes (see _MF2_EARLY_LEAD_SECONDS).
    Checked on every tick for every active tf; cheap (a couple of integer ops)
    until the offset is actually crossed.
    """
    period = _MOMENTUM_PERIOD_TF[tf]

    now_wall  = time.time()
    bar_start = (int(now_wall) // period) * period
    seconds_in = int(now_wall) - bar_start
    offset     = period - _MF2_EARLY_LEAD_SECONDS

    if seconds_in < offset or bar_start == _mf2_last_early_bar_tf[tf]:
        return

    candle_open = engine.get_candle_open(bar_start)
    if candle_open is None or candle_open <= 0:
        return  # not buffered yet — retry on the next tick

    _mf2_last_early_bar_tf[tf] = bar_start  # mark fired even if the rest below fails

    current_price = tick_data.get("price")
    slot_start    = bar_start + period

    if _loop:
        _loop.call_soon_threadsafe(
            lambda t=tf, bs=bar_start, ss=slot_start, co=candle_open, cp=current_price:
                _loop.create_task(_mf2_resolve_early_check_tf(t, bs, ss, co, cp))
        )
    else:
        logger.error(f"_mf2_check_early_entry_tf({tf}): no event loop available — early check dropped for this bar")


async def _mf2_resolve_early_check_tf(
    tf: str, bar_start: int, slot_start: int, candle_open: float, current_price: float,
) -> None:
    """Same logic as _mf2_resolve_early_check, generalized for MF2-15m / MF2-4h."""
    strat          = _mf2_strat_tf[tf]
    current_slug   = get_slug_for_tf(bar_start, tf)
    entry_slug     = get_slug_for_tf(slot_start, tf)
    market_p_green = None
    market_up = market_dn = None

    if MF2_USE_POLYMARKET_SIGNAL:
        try:
            token_ids = await asyncio.to_thread(get_token_ids, current_slug)
            prices    = await asyncio.to_thread(get_prices, *token_ids) if token_ids else None
            if prices:
                market_up, market_dn = prices["up"], prices["dn"]
                denom = market_up + market_dn
                if denom > 0:
                    market_p_green = market_up / denom
        except Exception as exc:
            logger.error(f"_mf2_resolve_early_check_tf({tf}) current-bar price fetch error: {exc}")

    try:
        result = strat.resolve_early_check(candle_open, current_price, market_p_green)
    except Exception as exc:
        logger.error(f"_mf2_resolve_early_check_tf({tf}) resolve_early_check error: {exc}")
        return

    predicted = result["predicted_direction"]
    phase     = "EARLY" if predicted else "SKIP_LOW_CONFIDENCE"
    now_ts    = int(datetime.now(timezone.utc).timestamp())

    trade_id = db.write_mf2_trade_tf(tf, {
        "ts":                  now_ts,
        "phase":               phase,
        "candle_open_price":   candle_open,
        "price_at_check":      current_price,
        "displacement_pct":    result["displacement_pct"],
        "local_p_green":       result["local_p_green"],
        "market_up_price":     market_up,
        "market_dn_price":     market_dn,
        "p_green_source":      result["source"],
        "p_green":             result["p_green"],
        "predicted_direction": predicted,
        "state_before":        "active",
        "state_after":         "active",
        "direction":           predicted,
        "btc_price":           current_price,
        "slot_start":          slot_start,
        "slug":                entry_slug,
        "flat_stake":          MF2_FLAT_STAKE,
    })

    _write_mf2_csv_row_tf(tf, {
        "ts":                  now_ts,
        "datetime_utc":        datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "phase":               phase,
        "candle_open_price":   candle_open,
        "price_at_check":      current_price,
        "displacement_pct":    round(result["displacement_pct"], 4),
        "local_p_green":       round(result["local_p_green"], 4),
        "p_green":             round(result["p_green"], 4),
        "p_green_source":      result["source"],
        "market_up_price":     market_up,
        "market_dn_price":     market_dn,
        "predicted_direction": predicted or "",
        "state_before":        "active",
        "state_after":         "active",
        "direction":           predicted or "SKIP",
        "slot_start":          slot_start,
    })

    if _queue is not None:
        _queue.put_nowait({
            "type":              "momentum_update",
            "tf":                f"{tf}-mf2",
            "state":             "active",
            "phase":             phase,
            "p_green":           result["p_green"],
            "p_green_source":    result["source"],
            "market_up_price":   market_up,
            "market_dn_price":   market_dn,
            "predicted":         predicted,
            "displacement_pct":  result["displacement_pct"],
            "slot_start":        slot_start,
            "ts":                now_ts,
        })

    logger.info(
        f"⚡ MF2-{tf} EARLY  phase={phase}  source={result['source']}  p_green={result['p_green']:.3f}  "
        f"(local={result['local_p_green']:.3f}  mkt_up={market_up}  mkt_dn={market_dn})  "
        f"predicted={predicted or 'NONE'}  id={trade_id}"
    )

    if predicted:
        _mf2_pending_early_tf[tf][slot_start] = (trade_id, predicted)
        if _loop:
            _loop.call_soon_threadsafe(
                lambda t=tf, tid=trade_id, d=predicted, ss=slot_start:
                    _loop.create_task(_fetch_mf2_prices_tf(t, tid, d, ss))
            )


def _mf1_check_early_entry(tf: str, tick_data: dict) -> None:
    """
    MF1's version of MF2's predictive early entry — same ideology (read the
    CURRENT bar's own Polymarket market price before it closes, use it to
    predict the candle's color, act ahead of the official close), but feeds
    the prediction through MomentumStrategy.predict_bet() instead of MF2's
    always-bet logic, so MF1's ACTIVE/WAIT skip-on-red behavior is preserved.

    Fires once per bar, MOMENTUM_EARLY_LEAD_SECONDS_TF[tf] before that bar
    closes (lead time chosen per-timeframe, not a fixed fraction — see the
    module-level _MF1_EARLY_LEAD_SECONDS_TF comment).
    """
    period     = _MOMENTUM_PERIOD_TF.get(tf, 300)
    now_wall   = time.time()
    bar_start  = (int(now_wall) // period) * period
    seconds_in = int(now_wall) - bar_start
    offset     = period - _MF1_EARLY_LEAD_SECONDS_TF[tf]

    if seconds_in < offset or bar_start == _mf1_last_early_bar[tf]:
        return

    candle_open = engine.get_candle_open(bar_start)
    if candle_open is None or candle_open <= 0:
        return  # not buffered yet — retry on the next tick

    _mf1_last_early_bar[tf] = bar_start  # mark fired even if the rest below fails

    current_price = tick_data.get("price")
    slot_start    = bar_start + period

    if _loop:
        _loop.call_soon_threadsafe(
            lambda t=tf, bs=bar_start, ss=slot_start, co=candle_open, cp=current_price:
                _loop.create_task(_mf1_resolve_early_check(t, bs, ss, co, cp))
        )
    else:
        logger.error(f"_mf1_check_early_entry({tf}): no event loop available — early check dropped for this bar")


async def _mf1_resolve_early_check(
    tf: str, bar_start: int, slot_start: int, candle_open: float, current_price: float,
) -> None:
    """
    Async half of the MF1 early check — same ideology and shape as
    _mf2_resolve_early_check: fetches the CURRENT (about-to-close) bar's own
    Polymarket market price, hands it to MomentumStrategy.resolve_early_check()
    (which prefers it over the local displacement estimate, same as MF2), and
    always writes a row — phase EARLY (confident, bet placed via predict_bet's
    ACTIVE/WAIT logic) or SKIP_LOW_CONFIDENCE (ambiguous, no bet) — so MF1's
    low-confidence skips are counted in stats exactly like MF2's are.
    """
    strat        = _mf1_strat_tf[tf]
    current_slug = get_slug_for_tf(bar_start, tf)
    entry_slug   = get_slug_for_tf(slot_start, tf)

    market_p_green = None
    market_up = market_dn = None
    try:
        token_ids = await asyncio.to_thread(get_token_ids, current_slug)
        prices    = await asyncio.to_thread(get_prices, *token_ids) if token_ids else None
        if prices:
            market_up, market_dn = prices["up"], prices["dn"]
            denom = market_up + market_dn
            if denom > 0:
                market_p_green = market_up / denom
    except Exception as exc:
        logger.error(f"_mf1_resolve_early_check({tf}) current-bar price fetch error: {exc}")

    result          = strat.resolve_early_check(candle_open, current_price, market_p_green)
    predicted_color = result["predicted_color"]
    direction       = result["direction"]
    predicted_state = result["predicted_state"]
    p_green         = result["p_green"]
    source          = result["source"]
    phase           = "EARLY" if predicted_color is not None else "SKIP_LOW_CONFIDENCE"

    now_ts = int(datetime.now(timezone.utc).timestamp())

    write_fn = db.write_momentum_trade if tf == "5m" else (
        lambda data: db.write_momentum_trade_tf(tf, data)
    )
    csv_fn = _write_momentum_csv_row if tf == "5m" else (
        lambda data: _write_momentum_csv_row_tf(tf, data)
    )

    trade_id = write_fn({
        "ts":                  now_ts,
        "state_before":        strat.state,
        "state_after":         predicted_state,
        "candle_color":        "pending",   # patched to the real color at bar close
        "direction":           direction,
        "btc_price":           current_price,
        "slot_start":          slot_start,
        "slug":                entry_slug,
        "flat_stake":          MOMENTUM_FLAT_STAKE,
        "phase":               phase,
        "market_up_price":     market_up,
        "market_dn_price":     market_dn,
        "p_green_source":      source,
        "p_green":             p_green,
        "predicted_direction": direction,
    })

    csv_fn({
        "ts":                  now_ts,
        "datetime_utc":        datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "phase":               phase,
        "state_before":        strat.state,
        "state_after":         predicted_state,
        "direction":           direction or "SKIP",
        "btc_price":           current_price,
        "slot_start":          slot_start,
        "displacement_pct":    round(result["displacement_pct"], 4),
        "market_up_price":     market_up,
        "market_dn_price":     market_dn,
        "p_green_source":      source,
        "p_green":             round(p_green, 4),
        "predicted_direction": direction or "",
    })

    if _queue is not None:
        _queue.put_nowait({
            "type":       "momentum_update",
            "tf":         tf,
            "state":      predicted_state,
            "phase":      phase,
            "p_green":    p_green,
            "p_green_source": source,
            "predicted":  direction,
            "slot_start": slot_start,
            "ts":         now_ts,
        })

    if predicted_color is None:
        logger.info(
            f"⚡ MF1-{tf} EARLY  SKIP_LOW_CONFIDENCE  source={source}  p_green={p_green:.3f}  "
            f"(mkt_up={market_up} mkt_dn={market_dn})  id={trade_id}"
        )
        return  # not stashed as pending — bar close falls through to the normal FALLBACK path

    _mf1_pending_early[tf][slot_start] = (trade_id, predicted_color)

    logger.info(
        f"⚡ MF1-{tf} EARLY  predicted={predicted_color}  source={source}  p_green={p_green:.3f}  "
        f"(mkt_up={market_up} mkt_dn={market_dn})  bet={direction or 'SKIP'}  id={trade_id}"
    )

    if direction and _loop:
        fetch_fn = _fetch_momentum_prices if tf == "5m" else (
            lambda tid, d, ss, nt: _fetch_momentum_prices_tf(tf, tid, d, ss, nt)
        )
        _loop.call_soon_threadsafe(
            lambda tid=trade_id, d=direction, ss=slot_start, nt=now_ts:
                _loop.create_task(fetch_fn(tid, d, ss, nt))
        )


def engine_callback(event_type: str, data: Any) -> None:
    """Called from the data-engine thread — enqueues messages for the async loop."""
    global _queue
    if _queue is None:
        return

    try:
        if event_type == "tick":
            # Compute live vratio: forming-candle vol vs 20-bar avg from last closed 1m bar
            vol20 = 0.0
            df_1m = engine.get_latest("1m")
            if df_1m is not None and not df_1m.empty and "vol20" in df_1m.columns:
                v = df_1m["vol20"].iloc[-1]
                try:
                    vf = float(v)
                    if vf == vf and vf > 0:   # NaN guard
                        vol20 = vf
                except (TypeError, ValueError):
                    pass
            cur_vol = data.get("volume", 0.0) or 0.0
            live_vratio = round(cur_vol / vol20, 2) if vol20 > 0 else None

            _queue.put_nowait({
                "type":        "tick",
                "price":       data["price"],
                "high":        data["high"],
                "low":         data["low"],
                "ts":          data["ts"],
                "vol":         round(cur_vol, 2),
                "vol20":       round(vol20, 2),
                "live_vratio": live_vratio,
            })

            # ── MF2 early check — fires once per bar, ~30s before close ──
            # Piggybacks on the high-frequency tick stream since there's no
            # dedicated per-second timer (see MF2_IMPLEMENTATION_PLAN.md §0.2).
            if MF2_ENABLED:
                _mf2_check_early_entry(data)
                _mf2_check_early_entry_tf("15m", data)
                _mf2_check_early_entry_tf("4h", data)

            # ── MF1 early check — same ideology, ACTIVE/WAIT-aware ──
            if MOMENTUM_ENABLED and MOMENTUM_EARLY_ENABLED:
                _mf1_check_early_entry("5m", data)
                _mf1_check_early_entry("15m", data)
                _mf1_check_early_entry("4h", data)

        elif event_type == "bar_close":
            tf        = data["tf"]
            df        = data["df"]
            row       = df.iloc[-1]
            bar_start = data.get("bar_start")  # WS-clock-derived; never lags REST publish timing

            # Write 1m candle to DB + CSV, then skip — no dragons/snipers use 1m
            if tf == "1m":
                row_dict = row.to_dict()
                db.write_candle_1m(row_dict)
                _write_csv_row(row_dict)
                return  # avoid scan_dragons / scan_snipers / status broadcast on 1m

            candle = _row_to_candle(row)
            status = get_dragon_status(df, tf)

            _queue.put_nowait({
                "type":   "dragon_status",
                "tf":     tf,
                "candle": candle,
                "status": status,
                "ts":     int(row["timestamp"]),
            })

            # Sniper status (V2)
            sniper_status = get_sniper_status(df, tf)
            _queue.put_nowait({
                "type":   "sniper_status",
                "tf":     tf,
                "candle": candle,
                "status": sniper_status,
                "ts":     int(row["timestamp"]),
            })

            # Check for fired Dragons
            now_ts = int(datetime.now(timezone.utc).timestamp())
            fired = scan_dragons(df, tf)
            for sig in fired:
                sig["ts"] = now_ts  # stamp before DB write — scanners don't set ts
                strength = signal_strength_score(sig["dragon_id"], row)
                sig_id = db.write_signal(sig, strength)
                sig["strength"] = strength
                sig["signal_id"] = sig_id

                # Schedule outcome tracking
                _schedule_outcome_check(
                    signal_id=sig_id,
                    fired_ts=now_ts,
                    tf=sig["tf"],
                    direction=sig["direction"],
                    entry_price=sig["price"],
                )

                # Check for confluence
                confluence = _check_confluence(tf, sig["direction"], sig["dragon_id"], now_ts, strength)
                if confluence:
                    logger.info(f"  🌟 CONFLUENCE: {confluence['count']} Dragons aligned on {tf} {sig['direction']}")
                    confluence_msg = {
                        "type": "confluence",
                        "ts": int(datetime.now(timezone.utc).timestamp()),
                        **confluence,
                    }
                    _queue.put_nowait(confluence_msg)

                # Send Telegram alert (async, non-blocking) via thread-safe event loop.
                # Default-argument capture (s=sig, st=strength) binds each iteration's
                # values immediately — without it all lambdas share the last iteration.
                if _loop:
                    _loop.call_soon_threadsafe(
                        lambda s=sig, st=strength: _loop.create_task(_send_telegram_alert(s, st))
                    )

                # Schedule Polymarket paper-trade logger (fire-and-forget, never blocks).
                # dict(sig) snapshot prevents later mutations to sig from affecting the task.
                if _loop and POLYMARKET_ENABLED:
                    _loop.call_soon_threadsafe(
                        lambda s=dict(sig): _loop.create_task(_log_polymarket_trade(s))
                    )

                logger.info(
                    f"🐉 FIRED  {sig['dragon_id']} {sig['name']:35s}  "
                    f"{sig['direction']}  ${sig['price']:,.0f}  WR={sig['wr']:.1%}  STR={strength:.0f}"
                )
                _queue.put_nowait({
                    "type": "signal",
                    **sig,
                })

            # Scan Snipers on same bar close (V2)
            fired_snipers = scan_snipers(df, tf)

            # Apply conflict rule: if Dragon fired opposite direction, suppress Sniper
            dragon_dirs = {s["direction"] for s in fired}
            filtered_snipers = [
                s for s in fired_snipers
                if s["direction"] not in dragon_dirs
            ]

            for sig in filtered_snipers:
                sig["ts"] = now_ts  # stamp before DB write — scanners don't set ts
                strength = signal_strength_score(sig["sniper_id"], row)
                sig_id = db.write_signal(sig, strength, signal_type="sniper")
                sig["strength"] = strength
                sig["signal_id"] = sig_id

                # Schedule outcome tracking
                _schedule_outcome_check(
                    signal_id=sig_id,
                    fired_ts=now_ts,
                    tf=sig["tf"],
                    direction=sig["direction"],
                    entry_price=sig["price"],
                )

                # Schedule Polymarket paper-trade logger (fire-and-forget, never blocks).
                if _loop and POLYMARKET_ENABLED:
                    _loop.call_soon_threadsafe(
                        lambda s=dict(sig): _loop.create_task(_log_polymarket_trade(s))
                    )

                logger.info(
                    f"🎯 SNIPER {sig['sniper_id']} {sig['name']:35s}  "
                    f"{sig['direction']}  ${sig['price']:,.0f}  WR={sig['wr']:.1%}  STR={strength:.0f}"
                )
                _queue.put_nowait({
                    "type": "sniper",
                    **sig,
                })

            # ── Momentum strategy (5m only) ──────────────────────────────────
            if tf == "5m" and MOMENTUM_ENABLED:
                # bar_start (from data_engine.py) is derived from the kline's close_ts,
                # which IS the slot boundary timestamp — so bar_start already equals
                # the slot that just opened. (Earlier version added +300 here, which
                # double-counted: that's correct only for the row["timestamp"] fallback,
                # where the last REST candle's own start is one period BEHIND the slot.)
                if bar_start is not None:
                    slot_start = int(bar_start)
                else:
                    candle_ts  = int(float(row.get("timestamp", now_ts) or now_ts))
                    slot_start = candle_ts + 300

                state_before = _momentum.state
                direction    = _momentum.on_bar_close(row)   # always runs — authoritative state update
                state_after  = _momentum.state
                candle_color = _momentum.last_color or "red"

                early_pending = _mf1_pending_early["5m"].pop(slot_start, None)

                if early_pending:
                    # A confident early prediction already bet (or correctly skipped)
                    # this slot — patch the real color + accuracy onto that row.
                    # No new row, no second bet/price-fetch (see _mf1_resolve_early_check).
                    early_trade_id, predicted_color = early_pending
                    confirmed = int(predicted_color == candle_color)
                    db.patch_momentum_bar_close(early_trade_id, candle_color, confirmed)

                    if _queue is not None:
                        _queue.put_nowait({
                            "type":       "momentum_update",
                            "tf":         "5m",
                            "state":      state_after,
                            "last_color": candle_color,
                            "direction":  direction,
                            "slot_start": slot_start,
                            "ts":         now_ts,
                        })

                    logger.info(
                        f"⚡ MF1 CONFIRM  predicted={predicted_color}  actual={candle_color}  "
                        f"confirmed={bool(confirmed)}  state={state_before}→{state_after}  id={early_trade_id}"
                    )
                else:
                    try:
                        streak = int(float(row.get("streak", 0) or 0))
                    except (TypeError, ValueError):
                        streak = 0

                    # Write the bar record SYNCHRONOUSLY — always, every 5m bar.
                    # Skipped bars get outcome='SKIPPED' and direction=NULL.
                    # This guarantees a row exists even if the async PM fetch fails.
                    slug = f"btc-updown-5m-{slot_start}"

                    trade_id = db.write_momentum_trade({
                        "ts":           now_ts,
                        "state_before": state_before,
                        "state_after":  state_after,
                        "candle_color": candle_color,
                        "streak":       streak,
                        "direction":    direction,
                        "btc_price":    float(row.get("close", 0) or 0),
                        "slot_start":   slot_start,
                        "slug":         slug,
                        "outcome":      "SKIPPED" if not direction else None,
                        "flat_stake":   MOMENTUM_FLAT_STAKE,
                        "phase":        "FALLBACK",
                    })

                    # Write a row to the momentum CSV for later data analysis
                    _write_momentum_csv_row({
                        "ts":           now_ts,
                        "datetime_utc": datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                        "phase":        "FALLBACK",
                        "candle_color": candle_color,
                        "streak":       streak,
                        "btc_price":    float(row.get("close", 0) or 0),
                        "state_before": state_before,
                        "state_after":  state_after,
                        "direction":    direction or "SKIP",
                        "slot_start":   slot_start,
                    })

                    # Broadcast live state to all connected pages
                    if _queue is not None:
                        _queue.put_nowait({
                            "type":       "momentum_update",
                            "tf":         "5m",
                            "state":      state_after,
                            "last_color": candle_color,
                            "direction":  direction,
                            "slot_start": slot_start,
                            "ts":         now_ts,
                        })

                    logger.info(
                        f"⚡ MF1 {'BET '+direction if direction else 'SKIP'}  "
                        f"color={candle_color}  streak={streak}  "
                        f"state={state_before}→{state_after}  id={trade_id}"
                    )

                    # Kick off async PM price fetch to patch the row — for EVERY bar,
                    # bet or skip, so the log always shows the live market price and
                    # confirms the system was watching this slot (see momentum.md §3).
                    if _loop:
                        _loop.call_soon_threadsafe(
                            lambda tid=trade_id, d=direction, ss=slot_start, nt=now_ts:
                                _loop.create_task(
                                    _fetch_momentum_prices(tid, d, ss, nt)
                                )
                        )

            # ── MF2 — Pure Continuation + Predictive Early Entry (5m only) ───
            if tf == "5m" and MF2_ENABLED:
                # Same slot_start derivation as MF1 above — must match exactly,
                # since it's the dict key the early check used to stash its
                # prediction (see _mf2_check_early_entry).
                if bar_start is not None:
                    mf2_slot_start = int(bar_start)
                else:
                    candle_ts      = int(float(row.get("timestamp", now_ts) or now_ts))
                    mf2_slot_start = candle_ts + 300

                # on_bar_close() still reads the just-closed Binance candle, but ONLY
                # as a strategy INPUT for the FALLBACK bet below (MF2 bets continuation
                # of the candle that just closed when no early prediction was made).
                # It is NOT used to verify an early prediction anymore — that
                # verification now waits for the real Polymarket settlement, fetched
                # by _resolve_mf2_loop at slot_end + MF2_RESOLUTION_DELAY (see there).
                actual_direction = _mf2.on_bar_close(row)          # always "UP" or "DOWN"
                actual_color     = _mf2.last_color or "red"

                pending = _mf2_pending_early.pop(mf2_slot_start, None)

                if pending:
                    # An EARLY bet already committed to this slot. Its bar has now
                    # closed, but "actual"/"confirmed" are intentionally left NULL
                    # here — they get patched once Polymarket settles the bet's own
                    # market (_resolve_mf2_loop), not from this Binance candle.
                    early_trade_id, predicted_direction = pending

                    if _queue is not None:
                        _queue.put_nowait({
                            "type":       "momentum_update",
                            "tf":         "5m-mf2",
                            "state":      "active",
                            "phase":      "EARLY",
                            "predicted":  predicted_direction,
                            "awaiting_settlement": True,
                            "slot_start": mf2_slot_start,
                            "ts":         now_ts,
                        })

                    logger.info(
                        f"⚡ MF2 BAR_CLOSE  predicted={predicted_direction}  "
                        f"awaiting Polymarket settlement  id={early_trade_id}"
                    )
                elif now_ts > mf2_slot_start + MF2_ENTRY_WINDOW:
                    # This bar closed long enough ago that the slot's entry window
                    # has already expired — happens when the engine replays bars
                    # that closed while the server was down/restarting (see
                    # data_engine._backfill_reconnect / bootstrap restart-gap replay).
                    # Placing a bet here would be guaranteed-stale: Polymarket's
                    # market for that slot is long past its tradeable window, so the
                    # price fetch always fails and the trade sits with no entry_price
                    # forever. Skip it — no DB row, no bet, just a log line.
                    logger.warning(
                        f"MF2 SKIP_STALE  slot_start={mf2_slot_start}  "
                        f"now={now_ts}  ({now_ts - mf2_slot_start}s past slot open, "
                        f"entry window={MF2_ENTRY_WINDOW}s) — restart catch-up bar, no bet placed"
                    )
                else:
                    # No (confident) early prediction was made for this slot —
                    # fall back to betting the actual closed-candle color.
                    # MF2 never skips a LIVE slot: direction is always set here.
                    fallback_slug = f"btc-updown-5m-{mf2_slot_start}"
                    trade_id = db.write_mf2_trade({
                        "ts":             now_ts,
                        "phase":          "FALLBACK",
                        "actual_color":   actual_color,
                        "state_before":   "active",
                        "state_after":    "active",
                        "direction":      actual_direction,
                        "btc_price":      float(row.get("close", 0) or 0),
                        "slot_start":     mf2_slot_start,
                        "slug":           fallback_slug,
                        "flat_stake":     MF2_FLAT_STAKE,
                    })

                    _write_mf2_csv_row({
                        "ts":                  now_ts,
                        "datetime_utc":        datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                        "phase":               "FALLBACK",
                        "actual_color":        actual_color,
                        "state_before":        "active",
                        "state_after":         "active",
                        "direction":           actual_direction,
                        "slot_start":          mf2_slot_start,
                    })

                    if _queue is not None:
                        _queue.put_nowait({
                            "type":       "momentum_update",
                            "tf":         "5m-mf2",
                            "state":      "active",
                            "phase":      "FALLBACK",
                            "actual":     actual_direction,
                            "slot_start": mf2_slot_start,
                            "ts":         now_ts,
                        })

                    logger.info(
                        f"⚡ MF2 FALLBACK  BET {actual_direction}  color={actual_color}  id={trade_id}"
                    )

                    if _loop:
                        _loop.call_soon_threadsafe(
                            lambda tid=trade_id, d=actual_direction, ss=mf2_slot_start:
                                _loop.create_task(_fetch_mf2_prices(tid, d, ss))
                        )

            # ── MF2-15m / MF2-4h ──────────────────────────────────────────────
            if tf in ("15m", "4h") and MF2_ENABLED:
                mf2_strat = _mf2_strat_tf[tf]
                mf2_period = _MOMENTUM_PERIOD_TF[tf]

                if bar_start is not None:
                    mf2_slot_start_tf = int(bar_start)
                else:
                    candle_ts         = int(float(row.get("timestamp", now_ts) or now_ts))
                    mf2_slot_start_tf = candle_ts + mf2_period

                actual_direction_tf = mf2_strat.on_bar_close(row)
                actual_color_tf     = mf2_strat.last_color or "red"

                pending_tf = _mf2_pending_early_tf[tf].pop(mf2_slot_start_tf, None)

                if pending_tf:
                    # Same as the 5m case: "actual"/"confirmed" are NOT patched from
                    # this Binance candle anymore — they wait for Polymarket's own
                    # settlement, fetched by _resolve_mf2_loop_tf at
                    # slot_end + MF2_RESOLUTION_DELAY.
                    early_trade_id_tf, predicted_direction_tf = pending_tf

                    if _queue is not None:
                        _queue.put_nowait({
                            "type":       "momentum_update",
                            "tf":         f"{tf}-mf2",
                            "state":      "active",
                            "phase":      "EARLY",
                            "predicted":  predicted_direction_tf,
                            "awaiting_settlement": True,
                            "slot_start": mf2_slot_start_tf,
                            "ts":         now_ts,
                        })

                    logger.info(
                        f"⚡ MF2-{tf} BAR_CLOSE  predicted={predicted_direction_tf}  "
                        f"awaiting Polymarket settlement  id={early_trade_id_tf}"
                    )
                elif now_ts > mf2_slot_start_tf + MF2_ENTRY_WINDOW:
                    # Same restart catch-up guard as the 5m branch above.
                    logger.warning(
                        f"MF2-{tf} SKIP_STALE  slot_start={mf2_slot_start_tf}  "
                        f"now={now_ts}  ({now_ts - mf2_slot_start_tf}s past slot open, "
                        f"entry window={MF2_ENTRY_WINDOW}s) — restart catch-up bar, no bet placed"
                    )
                else:
                    fallback_slug_tf = get_slug_for_tf(mf2_slot_start_tf, tf)
                    trade_id_tf = db.write_mf2_trade_tf(tf, {
                        "ts":             now_ts,
                        "phase":          "FALLBACK",
                        "actual_color":   actual_color_tf,
                        "state_before":   "active",
                        "state_after":    "active",
                        "direction":      actual_direction_tf,
                        "btc_price":      float(row.get("close", 0) or 0),
                        "slot_start":     mf2_slot_start_tf,
                        "slug":           fallback_slug_tf,
                        "flat_stake":     MF2_FLAT_STAKE,
                    })

                    _write_mf2_csv_row_tf(tf, {
                        "ts":                  now_ts,
                        "datetime_utc":        datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                        "phase":               "FALLBACK",
                        "actual_color":        actual_color_tf,
                        "state_before":        "active",
                        "state_after":         "active",
                        "direction":           actual_direction_tf,
                        "slot_start":          mf2_slot_start_tf,
                    })

                    if _queue is not None:
                        _queue.put_nowait({
                            "type":       "momentum_update",
                            "tf":         f"{tf}-mf2",
                            "state":      "active",
                            "phase":      "FALLBACK",
                            "actual":     actual_direction_tf,
                            "slot_start": mf2_slot_start_tf,
                            "ts":         now_ts,
                        })

                    logger.info(
                        f"⚡ MF2-{tf} FALLBACK  BET {actual_direction_tf}  color={actual_color_tf}  id={trade_id_tf}"
                    )

                    if _loop:
                        _loop.call_soon_threadsafe(
                            lambda t=tf, tid=trade_id_tf, d=actual_direction_tf, ss=mf2_slot_start_tf:
                                _loop.create_task(_fetch_mf2_prices_tf(t, tid, d, ss))
                        )

            # ── Momentum strategy — MF1-15m / MF1-4h ─────────────────────────
            if tf in ("15m", "4h") and MOMENTUM_ENABLED:
                strat        = _momentum_15m if tf == "15m" else _momentum_4h
                period       = _MOMENTUM_PERIOD_TF[tf]
                state_before = strat.state
                direction    = strat.on_bar_close(row)
                state_after  = strat.state
                candle_color = strat.last_color or "red"

                # Same as MF1 5m: bar_start already equals the slot that just opened.
                if bar_start is not None:
                    slot_start = int(bar_start)
                else:
                    candle_ts  = int(float(row.get("timestamp", now_ts) or now_ts))
                    slot_start = candle_ts + period

                early_pending = _mf1_pending_early[tf].pop(slot_start, None)
                if early_pending:
                    early_trade_id, predicted_color = early_pending
                    confirmed = int(predicted_color == candle_color)
                    db.patch_momentum_bar_close_tf(tf, early_trade_id, candle_color, confirmed)

                    if _queue is not None:
                        _queue.put_nowait({
                            "type":       "momentum_update",
                            "tf":         tf,
                            "state":      state_after,
                            "last_color": candle_color,
                            "direction":  direction,
                            "slot_start": slot_start,
                            "ts":         now_ts,
                        })

                    logger.info(
                        f"⚡ MF1-{tf} CONFIRM  predicted={predicted_color}  actual={candle_color}  "
                        f"confirmed={bool(confirmed)}  state={state_before}→{state_after}  id={early_trade_id}"
                    )
                else:
                    try:
                        streak = int(float(row.get("streak", 0) or 0))
                    except (TypeError, ValueError):
                        streak = 0

                    slug = get_slug_for_tf(slot_start, tf)

                    trade_id = db.write_momentum_trade_tf(tf, {
                        "ts":           now_ts,
                        "state_before": state_before,
                        "state_after":  state_after,
                        "candle_color": candle_color,
                        "streak":       streak,
                        "direction":    direction,
                        "btc_price":    float(row.get("close", 0) or 0),
                        "slot_start":   slot_start,
                        "slug":         slug,
                        "outcome":      "SKIPPED" if not direction else None,
                        "flat_stake":   MOMENTUM_FLAT_STAKE,
                        "phase":        "FALLBACK",
                    })

                    _write_momentum_csv_row_tf(tf, {
                        "ts":           now_ts,
                        "datetime_utc": datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                        "phase":        "FALLBACK",
                        "candle_color": candle_color,
                        "streak":       streak,
                        "btc_price":    float(row.get("close", 0) or 0),
                        "state_before": state_before,
                        "state_after":  state_after,
                        "direction":    direction or "SKIP",
                        "slot_start":   slot_start,
                    })

                    if _queue is not None:
                        _queue.put_nowait({
                            "type":       "momentum_update",
                            "tf":         tf,
                            "state":      state_after,
                            "last_color": candle_color,
                            "direction":  direction,
                            "slot_start": slot_start,
                            "ts":         now_ts,
                        })

                    logger.info(
                        f"⚡ MF1-{tf} {'BET '+direction if direction else 'SKIP'}  "
                        f"color={candle_color}  streak={streak}  "
                        f"state={state_before}→{state_after}  id={trade_id}"
                    )

                    if _loop:
                        _loop.call_soon_threadsafe(
                            lambda t=tf, tid=trade_id, d=direction, ss=slot_start, nt=now_ts:
                                _loop.create_task(
                                    _fetch_momentum_prices_tf(t, tid, d, ss, nt)
                                )
                        )

    except asyncio.QueueFull:
        pass   # drop the message rather than block the engine thread
    except Exception as exc:
        logger.error(f"engine_callback error: {exc}")


# ─── Async broadcast loop ─────────────────────────────────────────────────────

async def _broadcast_loop() -> None:
    """Drain the queue and push every message to all connected dashboards."""
    while True:
        msg = await _queue.get()
        if manager.count:
            await manager.broadcast(msg)


# ─── Dev-mode WR drift check ─────────────────────────────────────────────────

def _check_wr_drift() -> None:
    """Compare hardcoded DRAGONS/SNIPERS wr values against backtest_summary_2024.csv.

    Logs a WARNING for any strategy whose hardcoded wr diverges by >2 percentage
    points from the CSV's wr_1h column.  Silently skips if the CSV is missing.
    Set env var DEV=1 to enable; no-op in production without the flag.
    """
    if not os.environ.get("DEV"):
        return
    csv_path = DATA_DIR / "backtest_summary_2024.csv"
    if not csv_path.exists():
        return
    try:
        import csv as _csv
        with open(csv_path, newline="") as fh:
            reader = _csv.DictReader(fh)
            csv_wr: dict[str, float] = {}
            for row in reader:
                sid = row.get("id", "").strip()
                raw = row.get("wr_1h", "").strip()
                if sid and raw:
                    try:
                        csv_wr[sid] = float(raw) / 100.0  # CSV stores as percentage
                    except ValueError:
                        pass
    except Exception as exc:
        logger.warning(f"wr_drift_check: could not read CSV — {exc}")
        return

    all_strats: dict[str, Any] = {**DRAGONS, **SNIPERS}
    drifted: list[str] = []
    for sid, meta in all_strats.items():
        if sid not in csv_wr:
            continue
        delta = abs(meta.wr - csv_wr[sid])
        if delta > 0.02:
            drifted.append(
                f"{sid}: hardcoded={meta.wr:.3f} csv={csv_wr[sid]:.3f} Δ={delta*100:.1f}pp"
            )
    if drifted:
        logger.warning("WR drift >2pp detected — consider updating signal_scanner.py / sniper_scanner.py:")
        for line in drifted:
            logger.warning(f"  {line}")
    else:
        logger.info("WR drift check: all hardcoded WR values within 2pp of backtest CSV")


# ─── Routes ──────────────────────────────────────────────────────────────────

@app.get("/")
async def serve_dashboard():
    return FileResponse(BASE_DIR / "dashboard.html")


@app.get("/health")
async def health():
    """
    Health check endpoint for process supervisors (PM2, systemd, etc).
    Returns 'ok' if WebSocket feed is recent (< 90s old), 'stale' otherwise.
    """
    last_tick = engine._last_tick
    age = int(datetime.now(timezone.utc).timestamp()) - last_tick.get("ts", 0) if last_tick else 999
    return JSONResponse({
        "status": "ok" if age < 90 else "stale",
        "ws_age_seconds": age,
        "connected_clients": manager.count,
        "engine_running": engine._running,
    })


@app.get("/api/status")
async def api_status():
    result: dict[str, Any] = {"connected_clients": manager.count, "timeframes": {}}
    for tf in ["5m", "15m", "1h"]:
        candle = engine.get_last_candle(tf)
        if candle:
            candle = {k: (None if isinstance(v, float) and not math.isfinite(v) else v)
                      for k, v in candle.items()}
        result["timeframes"][tf] = candle
    return JSONResponse(result)


@app.get("/signals")
async def serve_signals():
    return FileResponse(BASE_DIR / "signals.html")


@app.get("/shared_header.js")
async def serve_shared_header():
    return FileResponse(BASE_DIR / "shared_header.js", media_type="application/javascript")


@app.get("/chart")
async def serve_chart():
    return FileResponse(BASE_DIR / "chart.html")


@app.get("/analytics")
async def serve_analytics():
    return FileResponse(BASE_DIR / "analytics.html")


@app.get("/polymarket")
async def serve_polymarket():
    return FileResponse(BASE_DIR / "polymarket.html")


@app.get("/momentum")
async def serve_momentum_hub():
    """Hub page: one card per timeframe, click through to its own trade log."""
    return FileResponse(BASE_DIR / "momentum_hub.html")


@app.get("/momentum/5m")
async def serve_momentum():
    return FileResponse(BASE_DIR / "momentum.html")


@app.get("/api/momentum")
async def api_momentum(limit: int = 200):
    """All momentum_trades rows for the strategy page table."""
    try:
        return JSONResponse(db.get_momentum_trades(limit))
    except Exception as exc:
        logger.error(f"api_momentum error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/momentum/stats")
async def api_momentum_stats():
    """Aggregated live stats for the momentum strategy."""
    try:
        stats = db.get_momentum_stats()
        stats["state"]               = _momentum.state
        stats["last_color"]          = _momentum.last_color
        stats["last_p_green"]        = _momentum.last_p_green
        stats["last_predicted"]      = _momentum.last_predicted
        stats["last_p_green_source"] = _momentum.last_p_green_source
        return JSONResponse(stats)
    except Exception as exc:
        logger.error(f"api_momentum_stats error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/momentum/15m")
async def serve_momentum_15m():
    return FileResponse(BASE_DIR / "momentum_15m.html")


@app.get("/momentum/4h")
async def serve_momentum_4h():
    return FileResponse(BASE_DIR / "momentum_4h.html")


@app.get("/api/momentum/15m")
async def api_momentum_15m(limit: int = 200):
    """All momentum_trades_15m rows for the MF1-15m strategy page table."""
    try:
        return JSONResponse(db.get_momentum_trades_tf("15m", limit))
    except Exception as exc:
        logger.error(f"api_momentum_15m error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/momentum/15m/stats")
async def api_momentum_15m_stats():
    try:
        stats = db.get_momentum_stats_tf("15m")
        stats["state"]      = _momentum_15m.state
        stats["last_color"] = _momentum_15m.last_color
        return JSONResponse(stats)
    except Exception as exc:
        logger.error(f"api_momentum_15m_stats error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/api/momentum/4h")
async def api_momentum_4h(limit: int = 200):
    """All momentum_trades_4h rows for the MF1-4h strategy page table."""
    try:
        return JSONResponse(db.get_momentum_trades_tf("4h", limit))
    except Exception as exc:
        logger.error(f"api_momentum_4h error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/momentum/4h/stats")
async def api_momentum_4h_stats():
    try:
        stats = db.get_momentum_stats_tf("4h")
        stats["state"]      = _momentum_4h.state
        stats["last_color"] = _momentum_4h.last_color
        return JSONResponse(stats)
    except Exception as exc:
        logger.error(f"api_momentum_4h_stats error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/momentum2")
async def serve_momentum2():
    return FileResponse(BASE_DIR / "momentum2.html")


@app.get("/api/momentum2")
async def api_momentum2(limit: int = 200):
    """All momentum_trades_mf2 rows for the MF2 strategy page table."""
    try:
        return JSONResponse(db.get_mf2_trades(limit))
    except Exception as exc:
        logger.error(f"api_momentum2 error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/momentum2/stats")
async def api_momentum2_stats():
    """Aggregated live stats for MF2 — includes prediction-accuracy metrics MF1 doesn't have."""
    try:
        stats = db.get_mf2_stats()
        stats["state"]          = _mf2.state
        stats["last_color"]     = _mf2.last_color
        stats["last_p_green"]        = _mf2.last_p_green
        stats["last_predicted"]      = _mf2.last_predicted
        stats["last_p_green_source"] = _mf2.last_p_green_source
        return JSONResponse(stats)
    except Exception as exc:
        logger.error(f"api_momentum2_stats error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/momentum2/15m")
async def serve_momentum2_15m():
    return FileResponse(BASE_DIR / "momentum2_15m.html")


@app.get("/momentum2/4h")
async def serve_momentum2_4h():
    return FileResponse(BASE_DIR / "momentum2_4h.html")


@app.get("/api/momentum2/15m")
async def api_momentum2_15m(limit: int = 200):
    """All momentum_trades_mf2_15m rows for the MF2-15m strategy page table."""
    try:
        return JSONResponse(db.get_mf2_trades_tf("15m", limit))
    except Exception as exc:
        logger.error(f"api_momentum2_15m error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/momentum2/15m/stats")
async def api_momentum2_15m_stats():
    try:
        stats = db.get_mf2_stats_tf("15m")
        stats["state"]               = _mf2_15m.state
        stats["last_color"]          = _mf2_15m.last_color
        stats["last_p_green"]        = _mf2_15m.last_p_green
        stats["last_predicted"]      = _mf2_15m.last_predicted
        stats["last_p_green_source"] = _mf2_15m.last_p_green_source
        return JSONResponse(stats)
    except Exception as exc:
        logger.error(f"api_momentum2_15m_stats error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/api/momentum2/4h")
async def api_momentum2_4h(limit: int = 200):
    """All momentum_trades_mf2_4h rows for the MF2-4h strategy page table."""
    try:
        return JSONResponse(db.get_mf2_trades_tf("4h", limit))
    except Exception as exc:
        logger.error(f"api_momentum2_4h error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/momentum2/4h/stats")
async def api_momentum2_4h_stats():
    try:
        stats = db.get_mf2_stats_tf("4h")
        stats["state"]               = _mf2_4h.state
        stats["last_color"]          = _mf2_4h.last_color
        stats["last_p_green"]        = _mf2_4h.last_p_green
        stats["last_predicted"]      = _mf2_4h.last_predicted
        stats["last_p_green_source"] = _mf2_4h.last_p_green_source
        return JSONResponse(stats)
    except Exception as exc:
        logger.error(f"api_momentum2_4h_stats error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/api/dragons")
async def api_dragons():
    """Return all Dragon metadata as JSON. Allows dashboard to stay in sync without hardcoding."""
    return JSONResponse({
        did: {
            "id": d.id,
            "name": d.name,
            "tf": d.tf,
            "direction": d.direction,
            "family": d.family,
            "wr": d.wr,
            "n": d.n,
            "kelly_bet": d.kelly_bet,
            "color": d.color,
        }
        for did, d in DRAGONS.items()
    })


@app.get("/api/snipers")
async def api_snipers():
    """Return all Sniper metadata as JSON (name, color, tf, direction, wr, etc.)."""
    return JSONResponse({
        sid: {
            "id":        s.id,
            "name":      s.name,
            "tf":        s.tf,
            "direction": s.direction,
            "family":    s.family,
            "wr":        s.wr,
            "n":         s.n,
            "fires_pw":  s.fires_pw,
            "kelly_bet": s.kelly_bet,
            "color":     s.color,
        }
        for sid, s in SNIPERS.items()
    })


@app.get("/api/signals")
async def api_signals(dragon_id: str = None, limit: int = 200):
    """Return fired signals with outcomes. Optional dragon_id filter."""
    try:
        signals = db.get_signals_with_outcomes(limit=limit)
        if dragon_id:
            signals = [s for s in signals if s.get("dragon_id") == dragon_id]
        return JSONResponse(signals)
    except Exception as exc:
        logger.error(f"api_signals error: {exc}")
        return JSONResponse([], status_code=500)


_VALID_TF = frozenset({"1m", "5m", "15m", "1h", "4h"})


@app.get("/api/candles/{tf}")
async def api_candles(tf: str, limit: int = 500):
    """Return candles for a timeframe with all indicator data. Cached for 30 seconds."""
    if tf not in _VALID_TF:
        return JSONResponse({"error": f"Invalid timeframe: {tf!r}"}, status_code=400)
    cache_key = f"candles:{tf}:{limit}"
    now = datetime.now(timezone.utc).timestamp()

    # Check cache (read without lock first, then verify)
    with _cache_lock:
        if cache_key in _api_cache:
            cached_at, data = _api_cache[cache_key]
            if now - cached_at < 30:  # 30-second TTL
                logger.info(f"api_candles cache hit: {tf}")
                return JSONResponse(data)

    try:
        # Prefer live engine data — fetched directly from Binance REST, gap-free,
        # properly warmed indicators. The DB path re-enriches from stored 1m rows
        # which can have multi-day gaps (server downtime) that corrupt BB/MA calcs.
        df = engine.get_latest(tf)
        if df is not None and not df.empty:
            records = df.tail(limit).to_dict("records")
        else:
            # Engine not yet warmed for this TF (e.g. 30m mid-session) — fall back to DB.
            records = db.get_candles(tf, limit)

        # Sanitize NaN/inf → null (JSON encoder rejects non-finite floats).
        candles = [
            {k: (None if isinstance(v, float) and not math.isfinite(v) else v)
             for k, v in c.items()}
            for c in records
        ]

        with _cache_lock:
            _api_cache[cache_key] = (now, candles)
            # Evict expired entries to prevent unbounded growth
            expired = [k for k, (ts, _) in _api_cache.items() if now - ts >= 30]
            for k in expired:
                del _api_cache[k]

        return JSONResponse(candles)
    except Exception as exc:
        logger.error(f"api_candles error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/performance")
async def api_performance():
    """Return per-Dragon performance stats."""
    try:
        perf = db.get_performance()
        return JSONResponse(perf)
    except Exception as exc:
        logger.error(f"api_performance error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/api/performance_by_session")
async def api_performance_by_session():
    """Return per-Dragon performance stats grouped by session."""
    try:
        perf = db.get_performance_by_session()
        return JSONResponse(perf)
    except Exception as exc:
        logger.error(f"api_performance_by_session error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/api/chart_data")
async def api_chart_data(tf: str, center_ts: int, bars: int = 50):
    """Fetch OHLCV candles from Binance for the trade chart modal."""
    if tf not in _TF_SECONDS:
        return JSONResponse({"error": "invalid tf"}, status_code=400)
    bars = min(max(bars, 10), 200)
    period = _TF_SECONDS[tf]
    start_ms = (center_ts - period * 20) * 1000  # 20 bars before signal

    def _sync():
        r = requests.get(
            "https://api.binance.com/api/v3/klines",
            params={"symbol": "BTCUSDT", "interval": tf, "startTime": start_ms, "limit": bars},
            timeout=10,
        )
        return r.json()

    try:
        raw = await asyncio.to_thread(_sync)
        candles = [
            {"time": int(k[0]) // 1000, "open": float(k[1]),
             "high": float(k[2]), "low": float(k[3]), "close": float(k[4])}
            for k in raw
        ]
        return JSONResponse(candles)
    except Exception as exc:
        logger.error(f"api_chart_data error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/live_kelly")
async def api_live_kelly():
    """Return live Kelly fraction for each Dragon based on actual live win rate.
    Only Dragons with 30+ signals get a Kelly estimate; others return null."""
    try:
        sizing = db.get_live_kelly_sizing()
        return JSONResponse(sizing)
    except Exception as exc:
        logger.error(f"api_live_kelly error: {exc}")
        return JSONResponse({}, status_code=500)


@app.get("/api/polymarket")
async def api_polymarket(dragon_id: str = None, limit: int = 500, resolved_only: bool = False):
    """All logged Polymarket paper trades (for the analytics table)."""
    try:
        return JSONResponse(db.get_polymarket_trades(dragon_id, limit, resolved_only))
    except Exception as exc:
        logger.error(f"api_polymarket error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/polymarket/performance")
async def api_polymarket_performance():
    """Per-strategy Polymarket aggregates (paper WR, avg edge, ROI)."""
    try:
        return JSONResponse(db.get_polymarket_performance())
    except Exception as exc:
        logger.error(f"api_polymarket_performance error: {exc}")
        return JSONResponse([], status_code=500)


@app.get("/api/polymarket/edge")
async def api_polymarket_edge():
    """Strategies ranked by avg_ev_per_dollar descending (which the crowd underprices)."""
    try:
        perf = db.get_polymarket_performance()
        ranked = sorted(perf, key=lambda r: (r.get("avg_ev_per_dollar") or -9), reverse=True)
        return JSONResponse(ranked)
    except Exception as exc:
        logger.error(f"api_polymarket_edge error: {exc}")
        return JSONResponse([], status_code=500)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await manager.connect(ws)

    # ── Send full state on connect ─────────────────────────────────────────
    try:
        init: dict[str, Any] = {"type": "init", "dragons": {}, "snipers": {}, "candles": {}}
        for tf in ["5m", "15m", "1h"]:
            df = engine.get_latest(tf)
            if df is not None and not df.empty:
                init["dragons"].update(get_dragon_status(df, tf))
                init["snipers"].update(get_sniper_status(df, tf))
                init["candles"][tf] = _row_to_candle(df.iloc[-1])
        await ws.send_text(json.dumps(init, default=str))
    except Exception as exc:
        logger.error(f"Init send error: {exc}")

    # ── Keep connection alive ──────────────────────────────────────────────
    try:
        while True:
            await ws.receive_text()   # absorb pings from client
    except WebSocketDisconnect:
        manager.disconnect(ws)
    except Exception:
        manager.disconnect(ws)
