"""
data_engine.py
Binance WebSocket feed + multi-timeframe candle manager.

Architecture:
  • Connects to Binance 1m kline WebSocket stream
  • On each closed 1m candle, detects whether 5m / 15m / 1h bar also closed
  • When a higher-TF bar closes: fetches fresh REST candles, enriches, fires callback
  • Bootstraps all three timeframes from REST API on startup
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import deque
from pathlib import Path
from threading import Thread
from typing import Callable, Optional

import pandas as pd
import requests
import websockets

from indicators import enrich
from ohlcv_utils import aggregate_to_tf as _aggregate_df

logger = logging.getLogger(__name__)

BINANCE_WS    = "wss://stream.binance.com:9443/ws/btcusdt@kline_1m"
SCAN_TS_FILE  = Path(__file__).parent / "data" / "last_scan_ts.json"
BINANCE_REST = "https://api.binance.com/api/v3/klines"
SYMBOL       = "BTCUSDT"
# REST fetch depth. Must exceed WARMUP_BARS so the LAST closed bar has valid
# MA200 / vrank / rv_pct (all 200-bar windows). 300 was too thin once the live
# path fell back to the 500-cap 1m buffer; 500 gives healthy margin.
WARMUP_BARS  = 260          # min bars for a valid last row (rv_pct needs ~220)
CANDLE_LIMIT = 500          # REST fetch depth — must be > WARMUP_BARS
assert CANDLE_LIMIT > WARMUP_BARS, "CANDLE_LIMIT must exceed WARMUP_BARS"

TF_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400}

# Timeframes any strategy actually scans on (no strategy uses 1m or 30m).
SCAN_TFS = ("5m", "15m", "1h", "4h")
# Timeframes kept fresh in engine._dfs for the chart (no signals, just data).
CHART_TFS = ("30m",)

# Columns that MUST be finite on the last row before we fire/scan a bar.
# If any is NaN the indicators are not warmed → we refuse to trade on them.
CRITICAL_COLS = ("ma200", "bull", "above50", "vrank", "rv_pct", "atr", "rsi14")


# ─── Aggregation helper ──────────────────────────────────────────────────────

def aggregate_to_tf(buf_1m: list[dict], period: int) -> pd.DataFrame:
    """Aggregate a 1m candle buffer (list of dicts) to a higher timeframe."""
    if not buf_1m:
        return pd.DataFrame()
    return _aggregate_df(pd.DataFrame(buf_1m), period)


# ─── REST helper ─────────────────────────────────────────────────────────────

def fetch_candles_rest(interval: str, limit: int = CANDLE_LIMIT) -> Optional[pd.DataFrame]:
    """Fetch closed candles from Binance REST.  Returns None on failure."""
    try:
        resp = requests.get(
            BINANCE_REST,
            params={"symbol": SYMBOL, "interval": interval, "limit": limit + 1},
            timeout=10,
        )
        raw = resp.json()
        if not raw or isinstance(raw, dict):
            logger.warning(f"REST {interval}: unexpected response")
            return None

        cols = [
            "ts", "open", "high", "low", "close", "vol",
            "close_time", "qvol", "n_trades",
            "taker_buy_base", "taker_buy_quote", "ignore",
        ]
        df = pd.DataFrame(raw, columns=cols)[
            ["ts", "open", "high", "low", "close", "vol", "close_time"]
        ].copy()
        for col in ["open", "high", "low", "close", "vol"]:
            df[col] = df[col].astype(float)
        df["ts"]         = df["ts"].astype("int64") // 1000
        df["close_time"] = df["close_time"].astype("int64")

        # Drop any candle that hasn't actually closed yet. We used to just drop the
        # last row, assuming it was always the still-forming candle — but right at a
        # period boundary Binance can return the just-closed bar as the last row with
        # the next one not started yet, so blindly dropping it left the frame one full
        # bar stale (the root cause of momentum strategies repeatedly targeting an
        # already-passed Polymarket slot — see momentum.md §9). Filtering by close_time
        # against wall-clock time is exact regardless of timing.
        now_ms = int(time.time() * 1000)
        df = df[df["close_time"] < now_ms]

        df = df.rename(columns={"ts": "timestamp", "vol": "volume"})
        return df[["timestamp", "open", "high", "low", "close", "volume"]].reset_index(drop=True)

    except Exception as exc:
        logger.error(f"REST fetch {interval}: {exc}")
        return None


# ─── Engine ───────────────────────────────────────────────────────────────────

class BinanceDataEngine:
    """
    Background thread that streams Binance 1m klines and fires callbacks
    whenever a 5m, 15m or 1h bar closes.

    Callback signature:  fn(event_type: str, data: dict)

    event_type values:
      'tick'       — every 1m update (live price)
      'bar_close'  — higher-TF bar just closed  (data keys: tf, df)
    """

    def __init__(self) -> None:
        self._dfs:              dict[str, pd.DataFrame] = {}
        self._last_scan_ts:     dict[str, int]          = {tf: 0 for tf in TF_SECONDS}
        self._callbacks:        list[Callable]          = []
        self._running:          bool                    = False
        self._thread:           Optional[Thread]        = None
        self._last_tick:        dict                    = {}
        self._buf_1m:           deque                   = deque(maxlen=500)  # live 1m candle buffer
        self._connected_before: bool                    = False  # True after first WS connect

    # ── Scan-timestamp persistence (restart gap detection) ────────────────────

    def _save_scan_ts(self) -> None:
        """Write _last_scan_ts to disk so the next startup can detect missed bars."""
        try:
            SCAN_TS_FILE.parent.mkdir(exist_ok=True)
            with open(SCAN_TS_FILE, "w") as f:
                json.dump({tf: int(ts) for tf, ts in self._last_scan_ts.items() if ts > 0}, f)
        except Exception as exc:
            logger.warning(f"Could not save scan timestamps: {exc}")

    def _load_saved_scan_ts(self) -> dict:
        """Read scan timestamps saved by the previous run. Returns {} on any error."""
        try:
            if SCAN_TS_FILE.exists():
                with open(SCAN_TS_FILE) as f:
                    return json.load(f)
        except Exception as exc:
            logger.warning(f"Could not load saved scan timestamps: {exc}")
        return {}

    # ── Public API ────────────────────────────────────────────────────────────

    def add_callback(self, fn: Callable) -> None:
        self._callbacks.append(fn)

    def get_latest(self, tf: str) -> Optional[pd.DataFrame]:
        return self._dfs.get(tf)

    def get_candle_open(self, ts: int) -> Optional[float]:
        """
        Open price of the 1-minute candle starting at `ts`, or None if it
        hasn't closed/buffered yet. Used by MF2's early-check to read the
        open of the in-progress 5m bar (ts = that bar's own start, which is
        also the start of its first 1m sub-candle).
        """
        for c in reversed(self._buf_1m):
            if c["timestamp"] == ts:
                return float(c["open"])
        return None

    def get_last_candle(self, tf: str) -> Optional[dict]:
        df = self._dfs.get(tf)
        if df is None or df.empty:
            return None
        row = df.iloc[-1]
        return {
            "price":    float(row["close"]),
            "open":     float(row["open"]),
            "high":     float(row["high"]),
            "low":      float(row["low"]),
            "close":    float(row["close"]),
            "volume":   float(row["volume"]),
            "streak":   int(float(row.get("streak", 0) or 0)),
            "rsi14":    round(float(row.get("rsi14",  50) or 50), 1),
            "vratio":   round(float(row.get("vratio",  1) or 1),  2),
            "vwapd_pct":round(float(row.get("vwapd",  0) or 0) * 100, 3),
            "bull":     int(float(row.get("bull",    0) or 0)),
            "above50":  int(float(row.get("above50", 0) or 0)),
            "pctb":     round(float(row.get("pctb",  0.5) or 0.5), 3),
            "bw":       round(float(row.get("bw",    0) or 0), 4),
            "bwmin":    round(float(row.get("bwmin", 0) or 0), 4),
            "atr":      round(float(row.get("atr",   0) or 0), 2),
            "session":  str(row.get("session", "")),
            "dow":      int(float(row.get("dow", 0) or 0)),
            "timestamp":int(row["timestamp"]),
        }

    def bootstrap(self) -> None:
        """Fetch initial history for all timeframes before WebSocket starts."""
        logger.info("Bootstrapping candle history…")
        for tf in TF_SECONDS:
            limit = 500 if tf == "1m" else CANDLE_LIMIT
            df = fetch_candles_rest(tf, limit)
            if df is not None and not df.empty:
                enriched = enrich(df)
                self._dfs[tf]          = enriched
                self._last_scan_ts[tf] = int(df["timestamp"].iloc[-1])
                if tf == "1m":
                    self._buf_1m = deque(df[["timestamp", "open", "high", "low", "close", "volume"]].to_dict("records"), maxlen=500)
                logger.info(f"  {tf}: {len(df)} candles loaded  "
                            f"(last close ${float(df['close'].iloc[-1]):,.0f})")
            else:
                logger.warning(f"  {tf}: failed to bootstrap")

        # Restore pre-shutdown scan timestamps so the first WS connect triggers
        # _backfill_reconnect for any bars that closed during downtime.
        # Only override when the saved timestamp is strictly older than what bootstrap
        # fetched — that gap is exactly the window we need to replay.
        saved = self._load_saved_scan_ts()
        if saved:
            for tf in SCAN_TFS:
                saved_ts = int(saved.get(tf, 0))
                current  = self._last_scan_ts.get(tf, 0)
                if 0 < saved_ts < current:
                    self._last_scan_ts[tf] = saved_ts
                    gap_mins = (current - saved_ts) // 60
                    logger.info(f"  Restart gap detected on {tf}: "
                                f"last_scan={saved_ts}, now≈{current} "
                                f"(~{gap_mins}m of bars to replay)")

    def start(self) -> None:
        """Bootstrap then start WebSocket listener in a daemon thread."""
        self.bootstrap()
        self._running = True
        self._thread  = Thread(target=self._run_loop, daemon=True, name="BinanceEngine")
        self._thread.start()
        logger.info("Data engine started ✓")

    def stop(self) -> None:
        self._running = False

    # ── Internals ─────────────────────────────────────────────────────────────

    def _fire(self, event_type: str, data: dict) -> None:
        for cb in self._callbacks:
            try:
                cb(event_type, data)
            except Exception as exc:
                logger.error(f"Callback error [{event_type}]: {exc}")

    @staticmethod
    def _indicators_ready(df: Optional[pd.DataFrame]) -> bool:
        """True only if every CRITICAL_COLS value is finite on the last row.

        Guards against trading on a half-warmed frame (the root cause of the
        old 5m/15m corruption: NaN vrank → vol_low always False, etc.).
        """
        if df is None or df.empty:
            return False
        last = df.iloc[-1]
        for col in CRITICAL_COLS:
            val = last.get(col)
            if val is None:
                return False
            try:
                if math.isnan(float(val)):
                    return False
            except (TypeError, ValueError):
                return False
        return True

    def _backfill_reconnect(self, reconnect_ts: int) -> None:
        """
        On reconnect, replay bar_close for every TF bar that closed while disconnected.
        Fetches REST candles once per TF and slices the enriched DataFrame to the
        state that existed at each missed bar's close — so signal scans see the
        correct historical context, not just the latest snapshot.
        """
        for tf in SCAN_TFS:
            period       = TF_SECONDS[tf]
            last_scanned = self._last_scan_ts[tf]
            # last_scan_ts is keyed off close_ts (see _stream), which is numerically
            # the boundary timestamp itself — so it already equals "the slot most
            # recently opened", not "the period that closed". Comparing it directly
            # against the period containing reconnect_ts (no extra offset) is correct.
            current_bar  = (reconnect_ts // period) * period
            n_missed     = (current_bar - last_scanned) // period

            if n_missed <= 0:
                continue

            df = fetch_candles_rest(tf, CANDLE_LIMIT)
            if df is None or df.empty:
                logger.warning(f"Reconnect backfill {tf}: REST fetch failed — {n_missed} bars lost")
                continue

            enriched = enrich(df)
            if not self._indicators_ready(enriched):
                logger.warning(f"Reconnect backfill {tf}: indicators not ready — skipping")
                continue

            replayed = 0
            for step in range(1, n_missed + 1):
                bar_ts  = last_scanned + step * period
                # Slice the enriched DataFrame up to this bar's open time so the
                # last row represents the state at that specific bar's close.
                slice_df = enriched[enriched["timestamp"] <= bar_ts]
                if slice_df.empty:
                    continue
                self._dfs[tf]          = slice_df
                self._last_scan_ts[tf] = bar_ts
                self._fire("bar_close", {"tf": tf, "df": slice_df, "bar_start": bar_ts})
                replayed += 1

            if n_missed > 1:
                logger.warning(
                    f"Reconnect backfill {tf}: replayed {replayed}/{n_missed} missed bars "
                    f"(last_scanned={last_scanned}, current={current_bar})"
                )

    def _check_bar_closes(self, candle_ts: int) -> None:
        """
        Called on every closed 1m candle.
        For each higher TF: if a new bar has started since last scan, fetch that
        timeframe's CLOSED candles natively from Binance REST (fully warmed —
        ``fetch_candles_rest`` already drops the still-forming bar), enrich, and
        fire. We deliberately do NOT aggregate from the 500-cap 1m buffer: that
        starves MA200/vrank/rv_pct on 5m/15m and silently corrupts every signal.
        candle_ts is the START timestamp of the just-closed 1m candle.
        """
        for tf in SCAN_TFS:
            period    = TF_SECONDS[tf]
            bar_start = (candle_ts // period) * period
            if bar_start <= self._last_scan_ts[tf]:
                continue  # this TF bar hasn't rolled over yet

            df = fetch_candles_rest(tf, CANDLE_LIMIT)
            if df is None or df.empty:
                # Keep the last good frame; retry next minute. Never overwrite
                # valid indicators with nothing.
                logger.warning(f"{tf} bar close: REST fetch failed — keeping previous frame")
                continue

            enriched = enrich(df)
            if not self._indicators_ready(enriched):
                logger.warning(
                    f"indicator_warmup_incomplete tf={tf} — refusing to fire/scan this bar"
                )
                continue  # keep previous good frame, retry on next bar

            self._dfs[tf]          = enriched
            self._last_scan_ts[tf] = bar_start
            self._save_scan_ts()   # persist so restart can detect the gap
            self._fire("bar_close", {"tf": tf, "df": enriched, "bar_start": bar_start})
            logger.debug(f"Bar close fired: {tf}  bar_start={bar_start}")

        # Keep chart-only TFs (30m) fresh without scanning for signals.
        for tf in CHART_TFS:
            period    = TF_SECONDS[tf]
            bar_start = (candle_ts // period) * period
            if bar_start <= self._last_scan_ts[tf]:
                continue

            df = fetch_candles_rest(tf, CANDLE_LIMIT)
            if df is not None and not df.empty:
                self._dfs[tf]          = enrich(df)
                self._last_scan_ts[tf] = bar_start
                logger.debug(f"Chart TF refreshed: {tf}  bar_start={bar_start}")

    async def _stream(self) -> None:
        """Async WebSocket reader — auto-reconnects on error."""
        backoff = 1
        while self._running:
            try:
                async with websockets.connect(
                    BINANCE_WS,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=5,
                ) as ws:
                    logger.info("Binance WebSocket connected")
                    backoff = 1
                    # Always backfill — handles both mid-session reconnects AND cold
                    # restarts (bootstrap already rolled _last_scan_ts back to the
                    # pre-shutdown timestamp so the gap is visible here).
                    # No-op when there are zero missed bars.
                    self._backfill_reconnect(int(time.time()))
                    self._connected_before = True
                    async for raw in ws:
                        if not self._running:
                            break
                        try:
                            msg = json.loads(raw)
                            k   = msg.get("k", {})
                        except json.JSONDecodeError:
                            continue

                        price     = float(k.get("c", 0))
                        candle_ts = int(k.get("t", 0)) // 1000   # candle open time
                        close_ts  = int(k.get("T", 0)) // 1000 + 1  # close time → next second
                        closed    = bool(k.get("x", False))

                        tick = {
                            "price":  price,
                            "open":   float(k.get("o", price)),
                            "high":   float(k.get("h", price)),
                            "low":    float(k.get("l", price)),
                            "volume": float(k.get("v", 0)),
                            "ts":     candle_ts,
                            "closed": closed,
                        }
                        self._last_tick = tick
                        self._fire("tick", tick)

                        if closed:
                            # Accumulate 1m candle from WS tick data
                            self._buf_1m.append({
                                "timestamp": candle_ts,
                                "open": tick["open"],
                                "high": tick["high"],
                                "low": tick["low"],
                                "close": tick["price"],
                                "volume": tick["volume"],
                            })

                            # Enrich and store 1m
                            df_1m = enrich(pd.DataFrame(list(self._buf_1m)))
                            self._dfs["1m"] = df_1m
                            self._fire("bar_close", {"tf": "1m", "df": df_1m})

                            # Check all higher TF bar closes.
                            # Use close_ts (T+1s) so the 5m bar at 12:00-12:05
                            # detects at 12:05:00, not 12:06:00 (which is what
                            # the open time `t` of the first new-bar candle gives).
                            self._check_bar_closes(close_ts)

            except Exception as exc:
                if self._running:
                    logger.warning(f"WebSocket error: {exc}  — reconnecting in {backoff}s")
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._stream())
        finally:
            loop.close()
