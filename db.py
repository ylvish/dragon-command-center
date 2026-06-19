"""
db.py
SQLite database manager for Dragon signals, candles, and outcomes.
Stores all 1m candles + indicator data, all signal fires, and outcome tracking.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd

from indicators import enrich
from signal_scanner import DRAGONS
from sniper_scanner import SNIPERS
from utils import safe_float


class DragonDB:
    """Thread-safe SQLite manager for Dragon Command Center."""

    def __init__(self, path: str = "data/dragon.db"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

        # Create persistent connection with WAL mode enabled
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        # Row objects support dict(row) and row["col"] — set once, never mutated per-query
        self._conn.row_factory = sqlite3.Row
        # Enable WAL mode for better concurrency (readers don't block writers)
        self._conn.execute("PRAGMA journal_mode=WAL")
        # NORMAL sync mode is safer than FULL but still fast (1 fsync per transaction)
        self._conn.execute("PRAGMA synchronous=NORMAL")
        # 32 MB page cache for better performance
        self._conn.execute("PRAGMA cache_size=-32000")
        # Store temp tables in memory instead of disk
        self._conn.execute("PRAGMA temp_store=MEMORY")

        # Create tables with proper constraints
        conn = self._conn
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS candles_1m (
                ts          INTEGER PRIMARY KEY,
                open        REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL,
                close       REAL NOT NULL, volume REAL NOT NULL,
                streak      INTEGER,
                vratio      REAL, vwapd REAL, rsi14 REAL,
                bull        INTEGER, above50 INTEGER,
                pctb        REAL, bw REAL, bwmin REAL,
                atr         REAL, atr_prev5 REAL, atr_mean14 REAL,
                ma20        REAL, ma50 REAL, ma200 REAL, vwap REAL,
                session     TEXT, dow INTEGER
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signals (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                ts          INTEGER NOT NULL,
                dragon_id   TEXT NOT NULL,
                name        TEXT NOT NULL,
                tf          TEXT NOT NULL,
                direction   TEXT NOT NULL,
                price       REAL NOT NULL,
                strength    REAL,
                wr          REAL,
                kelly_bet   INTEGER,
                streak      INTEGER,
                rsi14       REAL,
                vratio      REAL,
                vwapd       REAL,
                atr         REAL,
                session     TEXT,
                dow         INTEGER,
                conditions  TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_outcomes (
                signal_id           INTEGER PRIMARY KEY,
                price_15m           REAL, outcome_15m  TEXT,
                price_1h            REAL, outcome_1h   TEXT,
                price_4h            REAL, outcome_4h   TEXT,
                checked_at          INTEGER,
                mae_pct             REAL,
                mfe_pct             REAL,
                pnl_1atr            REAL,
                hit_1r_target       INTEGER,
                hit_2r_target       INTEGER,
                FOREIGN KEY (signal_id) REFERENCES signals(id) ON DELETE CASCADE
            )
            """
        )
        # Create index on signals.dragon_id for faster queries
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_signals_dragon_id ON signals(dragon_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_signals_ts ON signals(ts)"
        )

        # Migrate older DBs: add any columns that didn't exist at schema creation time
        existing = {row[1] for row in conn.execute("PRAGMA table_info(signal_outcomes)")}
        for col, decl in (
            ("mae_pct", "REAL"), ("mfe_pct", "REAL"), ("pnl_1atr", "REAL"),
            ("hit_1r_target", "INTEGER"), ("hit_2r_target", "INTEGER"),
            ("price_5m", "REAL"), ("outcome_5m", "TEXT"),   # 5m prediction checkpoint
        ):
            if col not in existing:
                conn.execute(f"ALTER TABLE signal_outcomes ADD COLUMN {col} {decl}")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS polymarket_trades (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,

                -- link back to the signal
                signal_id       INTEGER NOT NULL,
                dragon_id       TEXT    NOT NULL,
                signal_type     TEXT    NOT NULL,
                direction       TEXT    NOT NULL,
                tf              TEXT    NOT NULL,

                -- market identity
                market_asset    TEXT    NOT NULL DEFAULT 'BTC',
                slug            TEXT    NOT NULL,
                window_start    INTEGER NOT NULL,
                window_end      INTEGER NOT NULL,
                window_index    INTEGER NOT NULL DEFAULT 0,

                -- tokens + entry price
                up_token_id     TEXT,
                dn_token_id     TEXT,
                entry_token_id  TEXT,
                entry_price     REAL,

                -- timing
                seconds_into_window INTEGER,

                -- entry-time EV
                signal_wr       REAL    NOT NULL,
                signal_strength REAL,
                prob_edge       REAL,
                ev_per_dollar   REAL,

                -- sizing
                kelly_fraction  REAL,
                kelly_stake     REAL,
                flat_stake      REAL,

                -- context
                btc_price_entry REAL,
                up_price_entry  REAL,
                dn_price_entry  REAL,

                -- api metadata
                fetch_latency_ms INTEGER,
                api_error        TEXT,
                logged_at        INTEGER NOT NULL,

                -- outcome (filled by _resolve_polymarket_loop, NULL until resolved)
                resolution            TEXT    DEFAULT NULL,
                outcome               TEXT    DEFAULT NULL,
                btc_price_window_start REAL   DEFAULT NULL,
                btc_price_window_end   REAL   DEFAULT NULL,
                pnl_per_dollar        REAL    DEFAULT NULL,
                pnl_flat              REAL    DEFAULT NULL,
                pnl_kelly             REAL    DEFAULT NULL,
                resolved_at           INTEGER DEFAULT NULL,

                FOREIGN KEY (signal_id) REFERENCES signals(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pm_signal_id  ON polymarket_trades(signal_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pm_dragon     ON polymarket_trades(dragon_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pm_window_end ON polymarket_trades(window_end)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_pm_pending    ON polymarket_trades(resolution) "
            "WHERE resolution IS NULL"
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS momentum_trades (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                ts                  INTEGER NOT NULL,
                state_before        TEXT    NOT NULL,
                state_after         TEXT    NOT NULL,
                candle_color        TEXT    NOT NULL,
                streak              INTEGER,
                direction           TEXT,
                btc_price           REAL,
                slot_start          INTEGER,
                slug                TEXT,
                up_token_id         TEXT,
                dn_token_id         TEXT,
                entry_token_id      TEXT,
                entry_price         REAL,
                up_price            REAL,
                dn_price            REAL,
                seconds_into_window INTEGER,
                fetch_latency_ms    INTEGER,
                api_error           TEXT,
                flat_stake          REAL    DEFAULT 10.0,
                resolution          TEXT    DEFAULT NULL,
                outcome             TEXT    DEFAULT NULL,
                pnl_flat            REAL    DEFAULT NULL,
                resolved_at         INTEGER DEFAULT NULL,
                resolve_attempts    INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mt_ts         ON momentum_trades(ts)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mt_pending    ON momentum_trades(resolution) "
            "WHERE resolution IS NULL AND direction IS NOT NULL"
        )

        # MF1-15m / MF1-4h — same schema as momentum_trades, separate tables so each
        # timeframe's paper-trading log is independent (see momentum.md §9).
        for suffix in ("15m", "4h"):
            table = f"momentum_trades_{suffix}"
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {table} (
                    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts                  INTEGER NOT NULL,
                    state_before        TEXT    NOT NULL,
                    state_after         TEXT    NOT NULL,
                    candle_color        TEXT    NOT NULL,
                    streak              INTEGER,
                    direction           TEXT,
                    btc_price           REAL,
                    slot_start          INTEGER,
                    slug                TEXT,
                    up_token_id         TEXT,
                    dn_token_id         TEXT,
                    entry_token_id      TEXT,
                    entry_price         REAL,
                    up_price            REAL,
                    dn_price            REAL,
                    seconds_into_window INTEGER,
                    fetch_latency_ms    INTEGER,
                    api_error           TEXT,
                    flat_stake          REAL    DEFAULT 10.0,
                    resolution          TEXT    DEFAULT NULL,
                    outcome             TEXT    DEFAULT NULL,
                    pnl_flat            REAL    DEFAULT NULL,
                    resolved_at         INTEGER DEFAULT NULL,
                    resolve_attempts    INTEGER DEFAULT 0
                )
                """
            )
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_mt_{suffix}_ts ON {table}(ts)")
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_mt_{suffix}_pending ON {table}(resolution) "
                "WHERE resolution IS NULL AND direction IS NOT NULL"
            )

        # MF2 — Pure Continuation + Predictive Early Entry (see momentum_MF2.md).
        # Separate table from momentum_trades (MF1): different schema (phase,
        # displacement_pct, p_green, predicted_direction, actual_color, confirmed)
        # and an independent paper-trading log.
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS momentum_trades_mf2 (
                id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                ts                  INTEGER NOT NULL,
                phase               TEXT    NOT NULL,   -- EARLY | FALLBACK | SKIP_LOW_CONFIDENCE
                candle_open_price   REAL,
                price_at_check      REAL,
                displacement_pct    REAL,
                local_p_green       REAL,               -- always computed (no I/O) — diagnostic, comparable to p_green
                market_up_price     REAL,                -- CURRENT bar's own Polymarket market price (prediction source)
                market_dn_price     REAL,
                p_green_source      TEXT,                -- "polymarket" | "displacement_fallback"
                p_green             REAL,                -- the value actually used to decide predicted_direction
                predicted_direction TEXT,
                actual_color        TEXT,
                confirmed           INTEGER,            -- 1 = predicted matched actual, 0 = mismatch, NULL = n/a
                state_before        TEXT    NOT NULL,
                state_after         TEXT    NOT NULL,
                direction           TEXT,
                btc_price           REAL,
                slot_start          INTEGER,
                slug                TEXT,
                up_token_id         TEXT,
                dn_token_id         TEXT,
                entry_token_id      TEXT,
                entry_price         REAL,
                up_price            REAL,
                dn_price            REAL,
                seconds_into_window INTEGER,
                fetch_latency_ms    INTEGER,
                api_error           TEXT,
                flat_stake          REAL    DEFAULT 10.0,
                resolution          TEXT    DEFAULT NULL,
                outcome             TEXT    DEFAULT NULL,
                pnl_flat            REAL    DEFAULT NULL,
                resolved_at         INTEGER DEFAULT NULL,
                resolve_attempts    INTEGER DEFAULT 0
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_mt_mf2_ts ON momentum_trades_mf2(ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_mt_mf2_slot ON momentum_trades_mf2(slot_start)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_mt_mf2_pending ON momentum_trades_mf2(resolution) "
            "WHERE resolution IS NULL AND direction IS NOT NULL"
        )

        # MF2-15m / MF2-4h — same schema as momentum_trades_mf2, separate tables so
        # each timeframe's paper-trading log is independent (same reasoning as
        # MF1-15m/4h — see momentum.md §9).
        for suffix in ("15m", "4h"):
            table = f"momentum_trades_mf2_{suffix}"
            conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {table} (
                    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts                  INTEGER NOT NULL,
                    phase               TEXT    NOT NULL,
                    candle_open_price   REAL,
                    price_at_check      REAL,
                    displacement_pct    REAL,
                    local_p_green       REAL,
                    market_up_price     REAL,
                    market_dn_price     REAL,
                    p_green_source      TEXT,
                    p_green             REAL,
                    predicted_direction TEXT,
                    actual_color        TEXT,
                    confirmed           INTEGER,
                    state_before        TEXT    NOT NULL,
                    state_after         TEXT    NOT NULL,
                    direction           TEXT,
                    btc_price           REAL,
                    slot_start          INTEGER,
                    slug                TEXT,
                    up_token_id         TEXT,
                    dn_token_id         TEXT,
                    entry_token_id      TEXT,
                    entry_price         REAL,
                    up_price            REAL,
                    dn_price            REAL,
                    seconds_into_window INTEGER,
                    fetch_latency_ms    INTEGER,
                    api_error           TEXT,
                    flat_stake          REAL    DEFAULT 10.0,
                    resolution          TEXT    DEFAULT NULL,
                    outcome             TEXT    DEFAULT NULL,
                    pnl_flat            REAL    DEFAULT NULL,
                    resolved_at         INTEGER DEFAULT NULL,
                    resolve_attempts    INTEGER DEFAULT 0
                )
                """
            )
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_mt_mf2_{suffix}_ts ON {table}(ts)")
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_mt_mf2_{suffix}_slot ON {table}(slot_start)")
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_mt_mf2_{suffix}_pending ON {table}(resolution) "
                "WHERE resolution IS NULL AND direction IS NOT NULL"
            )

        # Migrations: add new columns to existing DB files (silently ignore if already present)
        for col_def in [
            "ALTER TABLE polymarket_trades ADD COLUMN up_price_entry REAL",
            "ALTER TABLE polymarket_trades ADD COLUMN dn_price_entry REAL",
            "ALTER TABLE polymarket_trades ADD COLUMN btc_price_window_start REAL",
            "ALTER TABLE polymarket_trades ADD COLUMN btc_price_window_end REAL",
            "ALTER TABLE polymarket_trades ADD COLUMN resolve_attempts INTEGER DEFAULT 0",
            "ALTER TABLE momentum_trades_mf2 ADD COLUMN local_p_green REAL",
            "ALTER TABLE momentum_trades_mf2 ADD COLUMN market_up_price REAL",
            "ALTER TABLE momentum_trades_mf2 ADD COLUMN market_dn_price REAL",
            "ALTER TABLE momentum_trades_mf2 ADD COLUMN p_green_source TEXT",
            # MF1 predictive early-entry columns (5m/15m/4h) — additive, same idea as
            # MF2's early-check fields above, NULL on every pre-existing row.
            *[
                f"ALTER TABLE {table} ADD COLUMN {col_def}"
                for table in ("momentum_trades", "momentum_trades_15m", "momentum_trades_4h")
                for col_def in (
                    "phase TEXT", "market_up_price REAL", "market_dn_price REAL",
                    "p_green_source TEXT", "p_green REAL", "predicted_direction TEXT",
                    "actual_color TEXT", "confirmed INTEGER",
                )
            ],
        ]:
            try:
                conn.execute(col_def)
            except Exception:
                pass

        conn.commit()

    def write_candle_1m(self, row: dict) -> None:
        """Write a 1m candle to the database. Idempotent (INSERT OR IGNORE)."""
        ts = int(row.get("timestamp", 0))
        if ts <= 0:
            return  # guard against corrupted/negative timestamps
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO candles_1m
                (ts, open, high, low, close, volume, streak, vratio, vwapd, rsi14,
                 bull, above50, pctb, bw, bwmin, atr, atr_prev5, atr_mean14,
                 ma20, ma50, ma200, vwap, session, dow)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    safe_float(row.get("open")),
                    safe_float(row.get("high")),
                    safe_float(row.get("low")),
                    safe_float(row.get("close")),
                    safe_float(row.get("volume")),
                    int(safe_float(row.get("streak", 0)) or 0),
                    safe_float(row.get("vratio")),
                    safe_float(row.get("vwapd")),
                    safe_float(row.get("rsi14")),
                    int(safe_float(row.get("bull", 0)) or 0),
                    int(safe_float(row.get("above50", 0)) or 0),
                    safe_float(row.get("pctb")),
                    safe_float(row.get("bw")),
                    safe_float(row.get("bwmin")),
                    safe_float(row.get("atr")),
                    safe_float(row.get("atr_prev5")),
                    safe_float(row.get("atr_mean14")),
                    safe_float(row.get("ma20")),
                    safe_float(row.get("ma50")),
                    safe_float(row.get("ma200")),
                    safe_float(row.get("vwap")),
                    str(row.get("session", "")),
                    int(safe_float(row.get("dow", 0)) or 0),
                ),
            )
            self._conn.commit()

    def write_candles_1m_bulk(self, df: "pd.DataFrame") -> int:
        """Write multiple 1m candles in a single transaction. Returns count inserted."""
        rows = []
        for _, row in df.iterrows():
            ts = int(row.get("timestamp", 0))
            if ts <= 0:
                continue
            rows.append((
                ts,
                safe_float(row.get("open")),
                safe_float(row.get("high")),
                safe_float(row.get("low")),
                safe_float(row.get("close")),
                safe_float(row.get("volume")),
                int(safe_float(row.get("streak", 0)) or 0),
                safe_float(row.get("vratio")),
                safe_float(row.get("vwapd")),
                safe_float(row.get("rsi14")),
                int(safe_float(row.get("bull", 0)) or 0),
                int(safe_float(row.get("above50", 0)) or 0),
                safe_float(row.get("pctb")),
                safe_float(row.get("bw")),
                safe_float(row.get("bwmin")),
                safe_float(row.get("atr")),
                safe_float(row.get("atr_prev5")),
                safe_float(row.get("atr_mean14")),
                safe_float(row.get("ma20")),
                safe_float(row.get("ma50")),
                safe_float(row.get("ma200")),
                safe_float(row.get("vwap")),
                str(row.get("session", "")),
                int(safe_float(row.get("dow", 0)) or 0),
            ))
        if not rows:
            return 0
        with self._lock:
            self._conn.executemany(
                """
                INSERT OR IGNORE INTO candles_1m
                (ts, open, high, low, close, volume, streak, vratio, vwapd, rsi14,
                 bull, above50, pctb, bw, bwmin, atr, atr_prev5, atr_mean14,
                 ma20, ma50, ma200, vwap, session, dow)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            self._conn.commit()
        return len(rows)

    def write_signal(self, sig: dict, strength: float, signal_type: str = "dragon") -> int:
        """Write a fired signal and return its ID. Works for both dragons and snipers."""
        with self._lock:
            cursor = self._conn.cursor()
            # Support both dragon_id (D1–D18) and sniper_id (S1–SC21)
            sig_id_str = str(sig.get("dragon_id") or sig.get("sniper_id") or "")
            cursor.execute(
                """
                INSERT INTO signals
                (ts, dragon_id, name, tf, direction, price, strength, wr, kelly_bet,
                 streak, rsi14, vratio, vwapd, atr, session, dow, conditions)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(sig.get("ts", 0)),
                    sig_id_str,
                    str(sig.get("name", "")),
                    str(sig.get("tf", "")),
                    str(sig.get("direction", "")),
                    float(sig.get("price", 0)),
                    float(strength),
                    float(sig.get("wr", 0)),
                    int(sig.get("kelly_bet", 0)),
                    int(sig.get("streak", 0)),
                    float(safe_float(sig.get("rsi14")) or 0),
                    float(safe_float(sig.get("vratio")) or 0),
                    float(safe_float(sig.get("vwapd")) or 0),
                    float(safe_float(sig.get("atr")) or 0),
                    str(sig.get("session", "")),
                    int(sig.get("dow", 0)),
                    json.dumps(sig.get("conditions", {})),
                ),
            )
            self._conn.commit()
            return cursor.lastrowid

    def write_outcome_checkpoint(
        self, signal_id: int, check_type: str, price: float, outcome: str,
        mae_pct: Optional[float] = None, mfe_pct: Optional[float] = None,
        pnl_1atr: Optional[float] = None, hit_1r_target: Optional[int] = None,
        hit_2r_target: Optional[int] = None,
    ) -> None:
        """
        Write outcome for one checkpoint (15m, 1h, or 4h) without overwriting other checkpoints.
        Uses INSERT OR IGNORE + UPDATE so the 15m row is never wiped when the 1h or 4h fires.
        MAE/MFE are cumulative from entry and are updated on every checkpoint.
        """
        field_map = {
            "5m":  ("price_5m",  "outcome_5m"),
            "15m": ("price_15m", "outcome_15m"),
            "1h":  ("price_1h",  "outcome_1h"),
            "4h":  ("price_4h",  "outcome_4h"),
        }
        price_col, outcome_col = field_map[check_type]  # KeyError if invalid — intentional
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO signal_outcomes (signal_id) VALUES (?)",
                (signal_id,),
            )
            # MAE/MFE/targets are cumulative across the signal's lifetime and should
            # always be updated with the latest (widest) values from each checkpoint.
            # price_col / outcome_col come from the trusted field_map above, not user input
            self._conn.execute(
                "UPDATE signal_outcomes SET checked_at=?, mae_pct=?, mfe_pct=?, "
                "pnl_1atr=?, hit_1r_target=?, hit_2r_target=? WHERE signal_id=?",
                (int(datetime.now().timestamp()),
                 mae_pct, mfe_pct, pnl_1atr, hit_1r_target, hit_2r_target, signal_id),
            )
            # Write the outcome and checkpoint price only if not yet set.
            # This write-once guard prevents a server restart from re-evaluating an
            # already-correct outcome at the wrong (current) price and overwriting it.
            self._conn.execute(
                f"UPDATE signal_outcomes SET {price_col}=?, {outcome_col}=? "
                f"WHERE signal_id=? AND {outcome_col} IS NULL",
                (price, outcome, signal_id),
            )
            self._conn.commit()

    def write_outcome(
        self, signal_id: int, price_15m: Optional[float], outcome_15m: Optional[str],
        price_1h: Optional[float], outcome_1h: Optional[str],
        price_4h: Optional[float], outcome_4h: Optional[str],
        mae_pct: Optional[float] = None, mfe_pct: Optional[float] = None,
        pnl_1atr: Optional[float] = None, hit_1r_target: Optional[int] = None,
        hit_2r_target: Optional[int] = None
    ) -> None:
        """
        Full outcome upsert — overwrites all columns. Only use when writing all 3 checkpoints
        at once. For individual checkpoint writes use write_outcome_checkpoint() instead.
        """
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO signal_outcomes
                (signal_id, price_15m, outcome_15m, price_1h, outcome_1h, price_4h, outcome_4h,
                 checked_at, mae_pct, mfe_pct, pnl_1atr, hit_1r_target, hit_2r_target)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    signal_id,
                    price_15m,
                    outcome_15m,
                    price_1h,
                    outcome_1h,
                    price_4h,
                    outcome_4h,
                    int(datetime.now().timestamp()),
                    mae_pct,
                    mfe_pct,
                    pnl_1atr,
                    hit_1r_target,
                    hit_2r_target,
                ),
            )
            self._conn.commit()

    def diagnose_wiped_checkpoints(self) -> dict:
        """Return count of signals that lost checkpoint data from the old INSERT OR REPLACE bug."""
        with self._lock:
            row = self._conn.execute(
                """SELECT
                    SUM(CASE WHEN outcome_5m  IS NULL AND (outcome_15m IS NOT NULL OR outcome_1h IS NOT NULL OR outcome_4h IS NOT NULL)
                             THEN 1 ELSE 0 END),
                    SUM(CASE WHEN outcome_15m IS NULL AND (outcome_1h IS NOT NULL OR outcome_4h IS NOT NULL)
                             THEN 1 ELSE 0 END),
                    SUM(CASE WHEN outcome_1h  IS NULL AND outcome_4h IS NOT NULL
                             THEN 1 ELSE 0 END),
                    COUNT(*)
                FROM signal_outcomes"""
            ).fetchone()
        return {
            "wiped_5m":  row[0] or 0,
            "wiped_15m": row[1] or 0,
            "wiped_1h":  row[2] or 0,
            "total":     row[3] or 0,
        }

    def get_candles(self, tf: str, limit: int = 500) -> list[dict]:
        """Get candles for a timeframe. Aggregates from 1m if tf != '1m'.

        Gap warning: if >5% of expected 1m bars are missing (server downtime),
        the aggregated OHLCV and re-enriched indicators may be wrong. This is
        only triggered at startup before the first higher-TF bar close; live
        engine data takes over after that.
        """
        import logging as _log
        if tf == "1m":
            return self._get_candles_raw("1m", limit)

        # Aggregate from 1m — fetch (limit × tf_minutes) 1m bars plus warmup
        period = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600}.get(tf, 300)
        tf_minutes = period // 60
        _WARMUP = 200  # extra 1m bars for indicator warm-up
        fetch_n = limit * tf_minutes + _WARMUP
        df_1m = self._get_candles_df("1m", fetch_n)
        if df_1m is None or df_1m.empty:
            return []

        # Gap detection: compare actual row count to expected based on time span
        if len(df_1m) >= 2:
            ts_span_minutes = (df_1m["ts"].max() - df_1m["ts"].min()) // 60
            expected = min(ts_span_minutes + 1, fetch_n)
            actual = len(df_1m)
            gap_pct = (expected - actual) / expected * 100 if expected > 0 else 0
            if gap_pct > 5:
                _log.getLogger(__name__).warning(
                    f"db.get_candles({tf}): {gap_pct:.1f}% of expected 1m bars missing "
                    f"({actual}/{expected}) — aggregated indicators may be inaccurate"
                )

        # Group and aggregate
        df_1m["bar_start"] = (df_1m["ts"] // period * period).astype(int)
        agg = df_1m.groupby("bar_start").agg(
            {
                "open": "first",
                "high": "max",
                "low": "min",
                "close": "last",
                "volume": "sum",
            }
        )
        agg = agg.reset_index()
        agg.columns = ["timestamp", "open", "high", "low", "close", "volume"]

        # Re-enrich
        enriched = enrich(agg)
        if enriched is None or enriched.empty:
            return []

        return enriched.tail(limit).to_dict("records")

    def get_signals(self, dragon_id: Optional[str] = None, limit: int = 200) -> list[dict]:
        """Get signals with optional filter by dragon_id."""
        if dragon_id:
            cursor = self._conn.execute(
                "SELECT * FROM signals WHERE dragon_id = ? ORDER BY ts DESC LIMIT ?",
                (dragon_id, limit),
            )
        else:
            cursor = self._conn.execute("SELECT * FROM signals ORDER BY ts DESC LIMIT ?", (limit,))
        return [dict(row) for row in cursor.fetchall()]

    def get_signals_with_outcomes(self, limit: int = 500) -> list[dict]:
        """Get all signals with their outcome data joined (for signal timeline)."""
        cursor = self._conn.execute(
            """
            SELECT
                s.id, s.ts, s.dragon_id, s.name, s.tf, s.direction,
                s.price, s.strength, s.wr, s.kelly_bet,
                s.streak, s.rsi14, s.vratio, s.vwapd, s.atr, s.session, s.dow,
                so.outcome_5m,  so.price_5m,
                so.outcome_15m, so.price_15m,
                so.outcome_1h,  so.price_1h,
                so.outcome_4h,  so.price_4h
            FROM signals s
            LEFT JOIN signal_outcomes so ON s.id = so.signal_id
            ORDER BY s.ts DESC
            LIMIT ?
            """,
            (limit,)
        )
        rows = cursor.fetchall()
        # Merge color from Dragons or Snipers dict
        result = []
        for row in rows:
            sig_dict = dict(row)
            did = sig_dict.get("dragon_id")
            entity = DRAGONS.get(did) or SNIPERS.get(did)
            if entity:
                sig_dict["color"] = entity.color
            result.append(sig_dict)
        return result

    def get_performance(self) -> list[dict]:
        """Get performance stats per signal, broken down by all four prediction horizons."""
        cursor = self._conn.execute(
            """
            SELECT
                s.dragon_id, s.tf, s.direction,
                COUNT(*) as n_signals,
                AVG(s.strength) as avg_strength,
                SUM(CASE WHEN so.outcome_5m  = 'WIN' THEN 1 ELSE 0 END) as wins_5m,
                SUM(CASE WHEN so.outcome_5m  IN ('WIN','LOSS') THEN 1 ELSE 0 END) as closed_5m,
                SUM(CASE WHEN so.outcome_15m = 'WIN' THEN 1 ELSE 0 END) as wins_15m,
                SUM(CASE WHEN so.outcome_15m IN ('WIN','LOSS') THEN 1 ELSE 0 END) as closed_15m,
                SUM(CASE WHEN so.outcome_1h  = 'WIN' THEN 1 ELSE 0 END) as wins_1h,
                SUM(CASE WHEN so.outcome_1h  IN ('WIN','LOSS') THEN 1 ELSE 0 END) as closed_1h,
                SUM(CASE WHEN so.outcome_4h  = 'WIN' THEN 1 ELSE 0 END) as wins_4h,
                SUM(CASE WHEN so.outcome_4h  IN ('WIN','LOSS') THEN 1 ELSE 0 END) as closed_4h
            FROM signals s
            LEFT JOIN signal_outcomes so ON s.id = so.signal_id
            GROUP BY s.dragon_id
            ORDER BY n_signals DESC
            """
        )
        rows = cursor.fetchall()

        def _wr(wins, closed):
            return round(wins / closed * 100, 1) if closed else None

        return [
            {
                "dragon_id":    row["dragon_id"],
                "tf":           row["tf"],
                "direction":    row["direction"],
                "n_signals":    row["n_signals"],
                "avg_strength": round(row["avg_strength"] or 0, 1),
                "live_wr_5m":   _wr(row["wins_5m"],  row["closed_5m"]),
                "live_wr_15m":  _wr(row["wins_15m"], row["closed_15m"]),
                "live_wr_1h":   _wr(row["wins_1h"],  row["closed_1h"]),
                "live_wr_4h":   _wr(row["wins_4h"],  row["closed_4h"]),
            }
            for row in rows
        ]

    def get_live_kelly_sizing(self) -> dict[str, dict]:
        """
        Compute live Kelly bet sizing for all Dragons.
        Returns {dragon_id: {live_kelly, n_signals, live_wr_1h}}, keyed by Dragon.
        Only includes Dragons with 30+ signals.
        """
        from signal_scanner import live_kelly

        perf = self.get_performance()
        result = {}
        for row in perf:
            dragon_id = row["dragon_id"]
            n_signals = row["n_signals"]
            live_wr = row["live_wr_1h"]

            kelly = live_kelly(dragon_id, n_signals, live_wr)

            result[dragon_id] = {
                "live_kelly": kelly,
                "n_signals": n_signals,
                "live_wr_1h": live_wr,
            }

        return result

    def get_performance_by_session(self) -> dict[str, dict[str, dict]]:
        """Get performance stats grouped by (dragon_id, session). Returns {dragon_id: {session: {wr, n_signals}}}."""
        cursor = self._conn.execute(
            """
            SELECT
                s.dragon_id,
                s.session,
                COUNT(*) as n_signals,
                SUM(CASE WHEN (s.tf='5m'  AND so.outcome_5m ='WIN')
                           OR (s.tf='15m' AND so.outcome_15m='WIN')
                           OR (s.tf='1h'  AND so.outcome_1h ='WIN')
                         THEN 1 ELSE 0 END) as wins_own,
                SUM(CASE WHEN (s.tf='5m'  AND so.outcome_5m  IN ('WIN','LOSS'))
                           OR (s.tf='15m' AND so.outcome_15m IN ('WIN','LOSS'))
                           OR (s.tf='1h'  AND so.outcome_1h  IN ('WIN','LOSS'))
                         THEN 1 ELSE 0 END) as closed_own
            FROM signals s
            LEFT JOIN signal_outcomes so ON s.id = so.signal_id
            WHERE s.session IS NOT NULL AND s.session != ''
            GROUP BY s.dragon_id, s.session
            ORDER BY s.dragon_id, s.session
            """
        )
        rows = cursor.fetchall()
        result = {}
        for row in rows:
            dragon_id = row["dragon_id"]
            session = row["session"]
            closed = row["closed_own"] or 0
            wins = row["wins_own"] or 0
            wr = (wins / closed * 100) if closed > 0 else None

            if dragon_id not in result:
                result[dragon_id] = {}
            result[dragon_id][session] = {
                "wr": round(wr, 1) if wr is not None else None,
                "n_signals": row["n_signals"],
            }
        return result

    def get_outcomes_pending(self) -> list[dict]:
        """Get signals whose own-TF outcome hasn't been recorded yet.

        Returns s.tf so the startup code knows which checkpoint to schedule.
        Returns the outcome column matching the signal's TF so the startup code
        can skip signals already evaluated (write-once guard in restart path).
        """
        cursor = self._conn.execute(
            """
            SELECT s.id, s.ts, s.tf, s.direction, s.price,
                   so.outcome_5m, so.outcome_15m, so.outcome_1h
            FROM signals s
            LEFT JOIN signal_outcomes so ON s.id = so.signal_id
            WHERE (s.tf = '5m'  AND (so.signal_id IS NULL OR so.outcome_5m  IS NULL))
               OR (s.tf = '15m' AND (so.signal_id IS NULL OR so.outcome_15m IS NULL))
               OR (s.tf = '1h'  AND (so.signal_id IS NULL OR so.outcome_1h  IS NULL))
            ORDER BY s.ts DESC
            LIMIT 1000
            """
        )
        return [dict(row) for row in cursor.fetchall()]

    # ── Polymarket paper-trading logger ────────────────────────────────────────

    def write_polymarket_trade(self, data: dict) -> int:
        """Insert one polymarket_trades row, return its id. Mirrors write_signal style."""
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                INSERT INTO polymarket_trades
                (signal_id, dragon_id, signal_type, direction, tf,
                 market_asset, slug, window_start, window_end, window_index,
                 up_token_id, dn_token_id, entry_token_id, entry_price,
                 seconds_into_window,
                 signal_wr, signal_strength, prob_edge, ev_per_dollar,
                 kelly_fraction, kelly_stake, flat_stake,
                 btc_price_entry, up_price_entry, dn_price_entry,
                 fetch_latency_ms, api_error, logged_at)
                VALUES (?,?,?,?,?, ?,?,?,?,?, ?,?,?,?, ?, ?,?,?,?, ?,?,?, ?,?,?, ?,?,?)
                """,
                (
                    int(data["signal_id"]),
                    str(data["dragon_id"]),
                    str(data["signal_type"]),
                    str(data["direction"]),
                    str(data["tf"]),
                    str(data.get("market_asset", "BTC")),
                    str(data["slug"]),
                    int(data["window_start"]),
                    int(data["window_end"]),
                    int(data.get("window_index", 0)),
                    data.get("up_token_id"),
                    data.get("dn_token_id"),
                    data.get("entry_token_id"),
                    safe_float(data.get("entry_price")),
                    data.get("seconds_into_window"),
                    float(data["signal_wr"]),
                    safe_float(data.get("signal_strength")),
                    safe_float(data.get("prob_edge")),
                    safe_float(data.get("ev_per_dollar")),
                    safe_float(data.get("kelly_fraction")),
                    safe_float(data.get("kelly_stake")),
                    safe_float(data.get("flat_stake")),
                    safe_float(data.get("btc_price_entry")),
                    safe_float(data.get("up_price_entry")),
                    safe_float(data.get("dn_price_entry")),
                    data.get("fetch_latency_ms"),
                    data.get("api_error"),
                    int(data["logged_at"]),
                ),
            )
            self._conn.commit()
            return cursor.lastrowid

    def get_unresolved_polymarket_trades(self, limit: int = 200) -> list[dict]:
        """Rows where resolution IS NULL AND entry_price IS NOT NULL, oldest window_end first.
        Rows that never got a price (api_error set) are excluded — they can't produce P&L."""
        cursor = self._conn.execute(
            """
            SELECT * FROM polymarket_trades
            WHERE resolution IS NULL AND entry_price IS NOT NULL
              AND (resolve_attempts IS NULL OR resolve_attempts < 20)
            ORDER BY window_end ASC
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def update_polymarket_outcome(
        self, trade_id: int, resolution: str, outcome: str,
        pnl_per_dollar: float, pnl_flat: float, pnl_kelly: float, resolved_at: int,
    ) -> None:
        """Write outcome columns once. Write-once guard (WHERE resolution IS NULL)
        prevents a restart from overwriting a settled trade."""
        with self._lock:
            self._conn.execute(
                """
                UPDATE polymarket_trades
                SET resolution=?, outcome=?, pnl_per_dollar=?,
                    pnl_flat=?, pnl_kelly=?, resolved_at=?
                WHERE id=? AND resolution IS NULL
                """,
                (resolution, outcome, pnl_per_dollar,
                 pnl_flat, pnl_kelly, resolved_at, trade_id),
            )
            self._conn.commit()

    def increment_polymarket_resolve_attempts(self, trade_id: int) -> None:
        """Bump the retry counter; called each time resolution returns no result."""
        with self._lock:
            self._conn.execute(
                "UPDATE polymarket_trades SET resolve_attempts = COALESCE(resolve_attempts, 0) + 1 WHERE id = ?",
                (trade_id,),
            )
            self._conn.commit()

    def get_polymarket_trades(
        self, dragon_id: Optional[str] = None,
        limit: int = 500, resolved_only: bool = False,
    ) -> list[dict]:
        """For the analytics table. Optional dragon_id filter; resolved_only drops pending."""
        clauses = []
        params: list = []
        if dragon_id:
            clauses.append("dragon_id = ?")
            params.append(dragon_id)
        if resolved_only:
            clauses.append("resolution IS NOT NULL")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        cursor = self._conn.execute(
            f"SELECT * FROM polymarket_trades {where} ORDER BY logged_at DESC LIMIT ?",
            params,
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_polymarket_performance(self) -> list[dict]:
        """Per-strategy aggregates over resolved trades.
        Returns null (not 0) for WR/ROI where n_resolved=0 to distinguish 'no data' from 'zero'."""
        cursor = self._conn.execute(
            """
            SELECT
                dragon_id,
                signal_type,
                tf,
                direction,
                COUNT(*)                                        AS n_trades,
                SUM(CASE WHEN resolution IS NOT NULL THEN 1 ELSE 0 END) AS n_resolved,
                AVG(CASE WHEN resolution IS NOT NULL THEN
                    CASE WHEN outcome='WIN' THEN 1.0 ELSE 0.0 END
                END)                                            AS paper_wr,
                AVG(entry_price)                               AS avg_entry_price,
                AVG(prob_edge)                                 AS avg_prob_edge,
                AVG(ev_per_dollar)                             AS avg_ev_per_dollar,
                SUM(CASE WHEN pnl_flat IS NOT NULL THEN pnl_flat ELSE 0 END) AS total_pnl_flat,
                SUM(CASE WHEN flat_stake IS NOT NULL AND resolution IS NOT NULL
                    THEN flat_stake ELSE 0 END)                AS total_flat_staked,
                SUM(CASE WHEN pnl_kelly IS NOT NULL THEN pnl_kelly ELSE 0 END) AS total_pnl_kelly,
                SUM(CASE WHEN kelly_stake IS NOT NULL AND resolution IS NOT NULL
                    THEN kelly_stake ELSE 0 END)              AS total_kelly_staked,
                AVG(signal_strength)                           AS avg_strength
            FROM polymarket_trades
            GROUP BY dragon_id
            ORDER BY n_trades DESC
            """
        )
        rows = cursor.fetchall()
        result = []
        for row in rows:
            n_res = row["n_resolved"] or 0
            kelly_staked = row["total_kelly_staked"] or 0
            roi_kelly = (row["total_pnl_kelly"] / kelly_staked * 100) if (n_res > 0 and kelly_staked > 0) else None
            result.append({
                "dragon_id":         row["dragon_id"],
                "signal_type":       row["signal_type"],
                "tf":                row["tf"],
                "direction":         row["direction"],
                "n_trades":          row["n_trades"],
                "n_resolved":        n_res,
                "paper_wr":          round(row["paper_wr"] * 100, 1) if n_res > 0 and row["paper_wr"] is not None else None,
                "avg_entry_price":   round(row["avg_entry_price"], 4) if row["avg_entry_price"] is not None else None,
                "avg_prob_edge":     round(row["avg_prob_edge"], 4) if row["avg_prob_edge"] is not None else None,
                "avg_ev_per_dollar": round(row["avg_ev_per_dollar"], 4) if row["avg_ev_per_dollar"] is not None else None,
                "total_pnl_kelly":   round(row["total_pnl_kelly"] or 0, 2),
                "roi_kelly_pct":     round(roi_kelly, 1) if roi_kelly is not None else None,
                "avg_strength":      round(row["avg_strength"] or 0, 1),
            })
        return result

    # ── Momentum paper-trading logger ─────────────────────────────────────────

    def write_momentum_trade(self, data: dict) -> int:
        """Insert one momentum_trades row and return its id."""
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                INSERT INTO momentum_trades
                (ts, state_before, state_after, candle_color, streak, direction,
                 btc_price, slot_start, slug,
                 up_token_id, dn_token_id, entry_token_id, entry_price,
                 up_price, dn_price, seconds_into_window,
                 fetch_latency_ms, api_error, flat_stake,
                 phase, market_up_price, market_dn_price, p_green_source, p_green,
                 predicted_direction)
                VALUES (?,?,?,?,?,?, ?,?,?, ?,?,?,?, ?,?,?, ?,?,?, ?,?,?,?,?, ?)
                """,
                (
                    int(data["ts"]),
                    str(data["state_before"]),
                    str(data["state_after"]),
                    str(data["candle_color"]),
                    data.get("streak"),
                    data.get("direction"),
                    safe_float(data.get("btc_price")),
                    data.get("slot_start"),
                    data.get("slug"),
                    data.get("up_token_id"),
                    data.get("dn_token_id"),
                    data.get("entry_token_id"),
                    safe_float(data.get("entry_price")),
                    safe_float(data.get("up_price")),
                    safe_float(data.get("dn_price")),
                    data.get("seconds_into_window"),
                    data.get("fetch_latency_ms"),
                    data.get("api_error"),
                    safe_float(data.get("flat_stake", 10.0)),
                    data.get("phase"),
                    safe_float(data.get("market_up_price")),
                    safe_float(data.get("market_dn_price")),
                    data.get("p_green_source"),
                    safe_float(data.get("p_green")),
                    data.get("predicted_direction"),
                ),
            )
            self._conn.commit()
            return cursor.lastrowid

    def patch_momentum_bar_close(self, trade_id: int, actual_color: str, confirmed: int) -> None:
        """Patch the real closed-candle color + prediction accuracy onto an
        EARLY-phase row, once the bar actually closes. Does not touch
        direction/entry_price — the early bet (if any) already stands."""
        with self._lock:
            self._conn.execute(
                "UPDATE momentum_trades SET candle_color=?, actual_color=?, confirmed=? WHERE id=?",
                (actual_color, actual_color, confirmed, trade_id),
            )
            self._conn.commit()

    def update_momentum_prices(
        self, trade_id: int,
        up_token_id: str | None = None,
        dn_token_id: str | None = None,
        entry_token_id: str | None = None,
        entry_price: float | None = None,
        up_price: float | None = None,
        dn_price: float | None = None,
        seconds_into_window: int | None = None,
        fetch_latency_ms: int | None = None,
        api_error: str | None = None,
    ) -> None:
        """Patch Polymarket price data onto an already-written momentum_trades row."""
        with self._lock:
            self._conn.execute(
                """
                UPDATE momentum_trades SET
                    up_token_id=?, dn_token_id=?, entry_token_id=?,
                    entry_price=?, up_price=?, dn_price=?,
                    seconds_into_window=?, fetch_latency_ms=?, api_error=?
                WHERE id=?
                """,
                (up_token_id, dn_token_id, entry_token_id,
                 safe_float(entry_price), safe_float(up_price), safe_float(dn_price),
                 seconds_into_window, fetch_latency_ms, api_error,
                 trade_id),
            )
            self._conn.commit()

    def get_momentum_trades(self, limit: int = 200) -> list[dict]:
        """All momentum_trades rows, most recent first."""
        cursor = self._conn.execute(
            "SELECT * FROM momentum_trades ORDER BY ts DESC LIMIT ?", (limit,)
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_momentum_stats(self) -> dict:
        """Live aggregate stats for the momentum strategy."""
        row = self._conn.execute(
            """
            SELECT
                COUNT(*)                                                    AS total_bars,
                SUM(CASE WHEN direction IS NOT NULL THEN 1 ELSE 0 END)     AS total_bets,
                SUM(CASE WHEN direction IS NULL THEN 1 ELSE 0 END)         AS skipped,
                SUM(CASE WHEN outcome='WIN'  THEN 1 ELSE 0 END)            AS wins,
                SUM(CASE WHEN outcome='LOSS' THEN 1 ELSE 0 END)            AS losses,
                SUM(CASE WHEN outcome IS NULL AND direction IS NOT NULL
                              AND resolution IS NULL THEN 1 ELSE 0 END)    AS pending,
                SUM(CASE WHEN pnl_flat IS NOT NULL THEN pnl_flat ELSE 0 END) AS total_pnl
            FROM momentum_trades
            """
        ).fetchone()
        total_bets  = row["total_bets"] or 0
        wins        = row["wins"] or 0
        losses      = row["losses"] or 0
        closed      = wins + losses
        live_wr     = round(wins / closed * 100, 1) if closed > 0 else None
        return {
            "total_bars": row["total_bars"] or 0,
            "total_bets": total_bets,
            "skipped":    row["skipped"] or 0,
            "wins":       wins,
            "losses":     losses,
            "pending":    row["pending"] or 0,
            "closed":     closed,
            "live_wr":    live_wr,
            "total_pnl":  round(row["total_pnl"] or 0, 2),
        }

    def get_unresolved_momentum_trades(self, limit: int = 100) -> list[dict]:
        """Rows where direction IS NOT NULL, resolution IS NULL, entry_price IS NOT NULL."""
        cursor = self._conn.execute(
            """
            SELECT * FROM momentum_trades
            WHERE direction IS NOT NULL
              AND resolution IS NULL
              AND entry_price IS NOT NULL
              AND (resolve_attempts IS NULL OR resolve_attempts < 20)
            ORDER BY slot_start ASC
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def update_momentum_outcome(
        self, trade_id: int, resolution: str, outcome: str,
        pnl_flat: float, resolved_at: int,
    ) -> None:
        """Write-once outcome guard — won't overwrite an already-resolved row."""
        with self._lock:
            self._conn.execute(
                """
                UPDATE momentum_trades
                SET resolution=?, outcome=?, pnl_flat=?, resolved_at=?
                WHERE id=? AND resolution IS NULL
                """,
                (resolution, outcome, pnl_flat, resolved_at, trade_id),
            )
            self._conn.commit()

    def increment_momentum_resolve_attempts(self, trade_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE momentum_trades SET resolve_attempts = COALESCE(resolve_attempts,0)+1 WHERE id=?",
                (trade_id,),
            )
            self._conn.commit()

    # ── Momentum paper-trading logger — MF1-15m / MF1-4h ────────────────────────
    # Same logic as the MF1 (5m) methods above, parameterized by table name so the
    # SQL isn't duplicated 3x. momentum_trades_15m / momentum_trades_4h are
    # independent tables (see schema in _create_tables).

    def _mt_table(self, tf: str) -> str:
        if tf not in ("15m", "4h"):
            raise ValueError(f"no momentum_trades table for tf={tf!r}")
        return f"momentum_trades_{tf}"

    def write_momentum_trade_tf(self, tf: str, data: dict) -> int:
        """Insert one row into momentum_trades_{tf} and return its id."""
        table = self._mt_table(tf)
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                f"""
                INSERT INTO {table}
                (ts, state_before, state_after, candle_color, streak, direction,
                 btc_price, slot_start, slug,
                 up_token_id, dn_token_id, entry_token_id, entry_price,
                 up_price, dn_price, seconds_into_window,
                 fetch_latency_ms, api_error, flat_stake,
                 phase, market_up_price, market_dn_price, p_green_source, p_green,
                 predicted_direction)
                VALUES (?,?,?,?,?,?, ?,?,?, ?,?,?,?, ?,?,?, ?,?,?, ?,?,?,?,?, ?)
                """,
                (
                    int(data["ts"]),
                    str(data["state_before"]),
                    str(data["state_after"]),
                    str(data["candle_color"]),
                    data.get("streak"),
                    data.get("direction"),
                    safe_float(data.get("btc_price")),
                    data.get("slot_start"),
                    data.get("slug"),
                    data.get("up_token_id"),
                    data.get("dn_token_id"),
                    data.get("entry_token_id"),
                    safe_float(data.get("entry_price")),
                    safe_float(data.get("up_price")),
                    safe_float(data.get("dn_price")),
                    data.get("seconds_into_window"),
                    data.get("fetch_latency_ms"),
                    data.get("api_error"),
                    safe_float(data.get("flat_stake", 10.0)),
                    data.get("phase"),
                    safe_float(data.get("market_up_price")),
                    safe_float(data.get("market_dn_price")),
                    data.get("p_green_source"),
                    safe_float(data.get("p_green")),
                    data.get("predicted_direction"),
                ),
            )
            self._conn.commit()
            return cursor.lastrowid

    def patch_momentum_bar_close_tf(self, tf: str, trade_id: int, actual_color: str, confirmed: int) -> None:
        """Same as patch_momentum_bar_close, for the {tf} table."""
        table = self._mt_table(tf)
        with self._lock:
            self._conn.execute(
                f"UPDATE {table} SET candle_color=?, actual_color=?, confirmed=? WHERE id=?",
                (actual_color, actual_color, confirmed, trade_id),
            )
            self._conn.commit()

    def update_momentum_prices_tf(
        self, tf: str, trade_id: int,
        up_token_id: str | None = None,
        dn_token_id: str | None = None,
        entry_token_id: str | None = None,
        entry_price: float | None = None,
        up_price: float | None = None,
        dn_price: float | None = None,
        seconds_into_window: int | None = None,
        fetch_latency_ms: int | None = None,
        api_error: str | None = None,
    ) -> None:
        """Patch Polymarket price data onto an already-written momentum_trades_{tf} row."""
        table = self._mt_table(tf)
        with self._lock:
            self._conn.execute(
                f"""
                UPDATE {table} SET
                    up_token_id=?, dn_token_id=?, entry_token_id=?,
                    entry_price=?, up_price=?, dn_price=?,
                    seconds_into_window=?, fetch_latency_ms=?, api_error=?
                WHERE id=?
                """,
                (up_token_id, dn_token_id, entry_token_id,
                 safe_float(entry_price), safe_float(up_price), safe_float(dn_price),
                 seconds_into_window, fetch_latency_ms, api_error,
                 trade_id),
            )
            self._conn.commit()

    def get_momentum_trades_tf(self, tf: str, limit: int = 200) -> list[dict]:
        """All momentum_trades_{tf} rows, most recent first."""
        table  = self._mt_table(tf)
        cursor = self._conn.execute(
            f"SELECT * FROM {table} ORDER BY ts DESC LIMIT ?", (limit,)
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_momentum_stats_tf(self, tf: str) -> dict:
        """Live aggregate stats for the momentum_trades_{tf} strategy."""
        table = self._mt_table(tf)
        row = self._conn.execute(
            f"""
            SELECT
                COUNT(*)                                                    AS total_bars,
                SUM(CASE WHEN direction IS NOT NULL THEN 1 ELSE 0 END)     AS total_bets,
                SUM(CASE WHEN direction IS NULL THEN 1 ELSE 0 END)         AS skipped,
                SUM(CASE WHEN outcome='WIN'  THEN 1 ELSE 0 END)            AS wins,
                SUM(CASE WHEN outcome='LOSS' THEN 1 ELSE 0 END)            AS losses,
                SUM(CASE WHEN outcome IS NULL AND direction IS NOT NULL
                              AND resolution IS NULL THEN 1 ELSE 0 END)    AS pending,
                SUM(CASE WHEN pnl_flat IS NOT NULL THEN pnl_flat ELSE 0 END) AS total_pnl
            FROM {table}
            """
        ).fetchone()
        total_bets = row["total_bets"] or 0
        wins       = row["wins"] or 0
        losses     = row["losses"] or 0
        closed     = wins + losses
        live_wr    = round(wins / closed * 100, 1) if closed > 0 else None
        return {
            "total_bars": row["total_bars"] or 0,
            "total_bets": total_bets,
            "skipped":    row["skipped"] or 0,
            "wins":       wins,
            "losses":     losses,
            "pending":    row["pending"] or 0,
            "closed":     closed,
            "live_wr":    live_wr,
            "total_pnl":  round(row["total_pnl"] or 0, 2),
        }

    def get_unresolved_momentum_trades_tf(self, tf: str, limit: int = 100) -> list[dict]:
        """Rows where direction IS NOT NULL, resolution IS NULL, entry_price IS NOT NULL."""
        table  = self._mt_table(tf)
        cursor = self._conn.execute(
            f"""
            SELECT * FROM {table}
            WHERE direction IS NOT NULL
              AND resolution IS NULL
              AND entry_price IS NOT NULL
              AND (resolve_attempts IS NULL OR resolve_attempts < 20)
            ORDER BY slot_start ASC
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def update_momentum_outcome_tf(
        self, tf: str, trade_id: int, resolution: str, outcome: str,
        pnl_flat: float, resolved_at: int,
    ) -> None:
        """Write-once outcome guard — won't overwrite an already-resolved row."""
        table = self._mt_table(tf)
        with self._lock:
            self._conn.execute(
                f"""
                UPDATE {table}
                SET resolution=?, outcome=?, pnl_flat=?, resolved_at=?
                WHERE id=? AND resolution IS NULL
                """,
                (resolution, outcome, pnl_flat, resolved_at, trade_id),
            )
            self._conn.commit()

    def increment_momentum_resolve_attempts_tf(self, tf: str, trade_id: int) -> None:
        table = self._mt_table(tf)
        with self._lock:
            self._conn.execute(
                f"UPDATE {table} SET resolve_attempts = COALESCE(resolve_attempts,0)+1 WHERE id=?",
                (trade_id,),
            )
            self._conn.commit()

    # ── Momentum paper-trading logger — MF2 (predictive early entry) ────────────

    def write_mf2_trade(self, data: dict) -> int:
        """Insert one momentum_trades_mf2 row and return its id."""
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                """
                INSERT INTO momentum_trades_mf2
                (ts, phase, candle_open_price, price_at_check, displacement_pct,
                 local_p_green, market_up_price, market_dn_price, p_green_source, p_green,
                 predicted_direction, actual_color, confirmed,
                 state_before, state_after, direction, btc_price, slot_start, slug,
                 up_token_id, dn_token_id, entry_token_id, entry_price,
                 up_price, dn_price, seconds_into_window,
                 fetch_latency_ms, api_error, flat_stake)
                VALUES (?,?,?,?,?, ?,?,?,?,?, ?,?,?, ?,?,?,?,?,?, ?,?,?,?, ?,?,?, ?,?,?)
                """,
                (
                    int(data["ts"]),
                    str(data["phase"]),
                    safe_float(data.get("candle_open_price")),
                    safe_float(data.get("price_at_check")),
                    safe_float(data.get("displacement_pct")),
                    safe_float(data.get("local_p_green")),
                    safe_float(data.get("market_up_price")),
                    safe_float(data.get("market_dn_price")),
                    data.get("p_green_source"),
                    safe_float(data.get("p_green")),
                    data.get("predicted_direction"),
                    data.get("actual_color"),
                    data.get("confirmed"),
                    str(data["state_before"]),
                    str(data["state_after"]),
                    data.get("direction"),
                    safe_float(data.get("btc_price")),
                    data.get("slot_start"),
                    data.get("slug"),
                    data.get("up_token_id"),
                    data.get("dn_token_id"),
                    data.get("entry_token_id"),
                    safe_float(data.get("entry_price")),
                    safe_float(data.get("up_price")),
                    safe_float(data.get("dn_price")),
                    data.get("seconds_into_window"),
                    data.get("fetch_latency_ms"),
                    data.get("api_error"),
                    safe_float(data.get("flat_stake", 10.0)),
                ),
            )
            self._conn.commit()
            return cursor.lastrowid

    def update_mf2_prices(
        self, trade_id: int,
        up_token_id: str | None = None,
        dn_token_id: str | None = None,
        entry_token_id: str | None = None,
        entry_price: float | None = None,
        up_price: float | None = None,
        dn_price: float | None = None,
        seconds_into_window: int | None = None,
        fetch_latency_ms: int | None = None,
        api_error: str | None = None,
    ) -> None:
        """Patch Polymarket price data onto an already-written momentum_trades_mf2 row."""
        with self._lock:
            self._conn.execute(
                """
                UPDATE momentum_trades_mf2 SET
                    up_token_id=?, dn_token_id=?, entry_token_id=?,
                    entry_price=?, up_price=?, dn_price=?,
                    seconds_into_window=?, fetch_latency_ms=?, api_error=?
                WHERE id=?
                """,
                (up_token_id, dn_token_id, entry_token_id,
                 safe_float(entry_price), safe_float(up_price), safe_float(dn_price),
                 seconds_into_window, fetch_latency_ms, api_error,
                 trade_id),
            )
            self._conn.commit()

    def patch_mf2_bar_close(self, trade_id: int, actual_color: str, confirmed: int) -> None:
        """
        Patch the actual closed-candle color + prediction accuracy onto an
        EARLY row once the bar actually closes. No second row, no second bet —
        this is the "confirmation only" path (see momentum_MF2.md §3).
        """
        with self._lock:
            self._conn.execute(
                "UPDATE momentum_trades_mf2 SET actual_color=?, confirmed=? WHERE id=?",
                (actual_color, confirmed, trade_id),
            )
            self._conn.commit()

    def get_mf2_trades(self, limit: int = 200) -> list[dict]:
        """All momentum_trades_mf2 rows, most recent first."""
        cursor = self._conn.execute(
            "SELECT * FROM momentum_trades_mf2 ORDER BY ts DESC LIMIT ?", (limit,)
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_mf2_stats(self) -> dict:
        """Live aggregate stats for MF2, including prediction-accuracy metrics."""
        row = self._conn.execute(
            """
            SELECT
                COUNT(DISTINCT slot_start)                                  AS total_bars,
                SUM(CASE WHEN direction IS NOT NULL THEN 1 ELSE 0 END)     AS total_bets,
                SUM(CASE WHEN phase='EARLY' AND direction IS NOT NULL THEN 1 ELSE 0 END) AS early_bets,
                SUM(CASE WHEN phase='FALLBACK' THEN 1 ELSE 0 END)          AS fallback_bets,
                SUM(CASE WHEN phase='SKIP_LOW_CONFIDENCE' THEN 1 ELSE 0 END) AS low_confidence_skips,
                SUM(CASE WHEN confirmed=1 THEN 1 ELSE 0 END)               AS confirmed_correct,
                SUM(CASE WHEN confirmed=0 THEN 1 ELSE 0 END)               AS confirmed_wrong,
                SUM(CASE WHEN outcome='WIN'  THEN 1 ELSE 0 END)            AS wins,
                SUM(CASE WHEN outcome='LOSS' THEN 1 ELSE 0 END)            AS losses,
                SUM(CASE WHEN outcome IS NULL AND direction IS NOT NULL
                              AND resolution IS NULL THEN 1 ELSE 0 END)    AS pending,
                SUM(CASE WHEN pnl_flat IS NOT NULL THEN pnl_flat ELSE 0 END) AS total_pnl,
                AVG(CASE WHEN direction IS NOT NULL THEN seconds_into_window END) AS avg_seconds_into_window
            FROM momentum_trades_mf2
            """
        ).fetchone()

        wins   = row["wins"] or 0
        losses = row["losses"] or 0
        closed = wins + losses
        live_wr = round(wins / closed * 100, 1) if closed > 0 else None

        correct  = row["confirmed_correct"] or 0
        wrong    = row["confirmed_wrong"] or 0
        confirmed_total = correct + wrong
        prediction_accuracy = round(correct / confirmed_total * 100, 1) if confirmed_total > 0 else None

        avg_secs = row["avg_seconds_into_window"]
        return {
            "total_bars":            row["total_bars"] or 0,
            "total_bets":            row["total_bets"] or 0,
            "early_bets":            row["early_bets"] or 0,
            "fallback_bets":         row["fallback_bets"] or 0,
            "low_confidence_skips":  row["low_confidence_skips"] or 0,
            "prediction_accuracy":   prediction_accuracy,
            "wins":                  wins,
            "losses":                losses,
            "pending":               row["pending"] or 0,
            "closed":                closed,
            "live_wr":               live_wr,
            "total_pnl":             round(row["total_pnl"] or 0, 2),
            "avg_seconds_into_window": round(avg_secs, 1) if avg_secs is not None else None,
        }

    def get_unresolved_mf2_trades(self, limit: int = 100) -> list[dict]:
        """
        Rows where direction IS NOT NULL, resolution IS NULL.
        entry_price is NOT required here — a trade whose entry-price fetch failed
        must still get a chance to resolve (settlement/confirmation don't need
        entry_price; only PnL does), otherwise it stays "pending" forever.
        Attempt cap is generous (~24h at the 60s poll interval) since some
        markets are slow to flip Gamma's `closed` flag; see MF2_RESOLVE_ATTEMPT_CAP.
        """
        cursor = self._conn.execute(
            """
            SELECT * FROM momentum_trades_mf2
            WHERE direction IS NOT NULL
              AND resolution IS NULL
              AND (resolve_attempts IS NULL OR resolve_attempts < 1440)
            ORDER BY slot_start ASC
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def update_mf2_outcome(
        self, trade_id: int, resolution: str, outcome: str,
        pnl_flat: float, resolved_at: int,
    ) -> None:
        """Write-once outcome guard — won't overwrite an already-resolved row."""
        with self._lock:
            self._conn.execute(
                """
                UPDATE momentum_trades_mf2
                SET resolution=?, outcome=?, pnl_flat=?, resolved_at=?
                WHERE id=? AND resolution IS NULL
                """,
                (resolution, outcome, pnl_flat, resolved_at, trade_id),
            )
            self._conn.commit()

    def increment_mf2_resolve_attempts(self, trade_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE momentum_trades_mf2 SET resolve_attempts = COALESCE(resolve_attempts,0)+1 WHERE id=?",
                (trade_id,),
            )
            self._conn.commit()

    # ── Momentum paper-trading logger — MF2-15m / MF2-4h ────────────────────────
    # Same logic as the MF2 (5m) methods above, parameterized by table name so the
    # SQL isn't duplicated 3x. momentum_trades_mf2_15m / momentum_trades_mf2_4h are
    # independent tables (see schema in __init__).

    def _mf2_table(self, tf: str) -> str:
        if tf not in ("15m", "4h"):
            raise ValueError(f"no momentum_trades_mf2 table for tf={tf!r}")
        return f"momentum_trades_mf2_{tf}"

    def write_mf2_trade_tf(self, tf: str, data: dict) -> int:
        """Insert one momentum_trades_mf2_{tf} row and return its id."""
        table = self._mf2_table(tf)
        with self._lock:
            cursor = self._conn.cursor()
            cursor.execute(
                f"""
                INSERT INTO {table}
                (ts, phase, candle_open_price, price_at_check, displacement_pct,
                 local_p_green, market_up_price, market_dn_price, p_green_source, p_green,
                 predicted_direction, actual_color, confirmed,
                 state_before, state_after, direction, btc_price, slot_start, slug,
                 up_token_id, dn_token_id, entry_token_id, entry_price,
                 up_price, dn_price, seconds_into_window,
                 fetch_latency_ms, api_error, flat_stake)
                VALUES (?,?,?,?,?, ?,?,?,?,?, ?,?,?, ?,?,?,?,?,?, ?,?,?,?, ?,?,?, ?,?,?)
                """,
                (
                    int(data["ts"]),
                    str(data["phase"]),
                    safe_float(data.get("candle_open_price")),
                    safe_float(data.get("price_at_check")),
                    safe_float(data.get("displacement_pct")),
                    safe_float(data.get("local_p_green")),
                    safe_float(data.get("market_up_price")),
                    safe_float(data.get("market_dn_price")),
                    data.get("p_green_source"),
                    safe_float(data.get("p_green")),
                    data.get("predicted_direction"),
                    data.get("actual_color"),
                    data.get("confirmed"),
                    str(data["state_before"]),
                    str(data["state_after"]),
                    data.get("direction"),
                    safe_float(data.get("btc_price")),
                    data.get("slot_start"),
                    data.get("slug"),
                    data.get("up_token_id"),
                    data.get("dn_token_id"),
                    data.get("entry_token_id"),
                    safe_float(data.get("entry_price")),
                    safe_float(data.get("up_price")),
                    safe_float(data.get("dn_price")),
                    data.get("seconds_into_window"),
                    data.get("fetch_latency_ms"),
                    data.get("api_error"),
                    safe_float(data.get("flat_stake", 10.0)),
                ),
            )
            self._conn.commit()
            return cursor.lastrowid

    def update_mf2_prices_tf(
        self, tf: str, trade_id: int,
        up_token_id: str | None = None,
        dn_token_id: str | None = None,
        entry_token_id: str | None = None,
        entry_price: float | None = None,
        up_price: float | None = None,
        dn_price: float | None = None,
        seconds_into_window: int | None = None,
        fetch_latency_ms: int | None = None,
        api_error: str | None = None,
    ) -> None:
        """Patch Polymarket price data onto an already-written momentum_trades_mf2_{tf} row."""
        table = self._mf2_table(tf)
        with self._lock:
            self._conn.execute(
                f"""
                UPDATE {table} SET
                    up_token_id=?, dn_token_id=?, entry_token_id=?,
                    entry_price=?, up_price=?, dn_price=?,
                    seconds_into_window=?, fetch_latency_ms=?, api_error=?
                WHERE id=?
                """,
                (up_token_id, dn_token_id, entry_token_id,
                 safe_float(entry_price), safe_float(up_price), safe_float(dn_price),
                 seconds_into_window, fetch_latency_ms, api_error,
                 trade_id),
            )
            self._conn.commit()

    def patch_mf2_bar_close_tf(self, tf: str, trade_id: int, actual_color: str, confirmed: int) -> None:
        """Patch the actual closed-candle color + prediction accuracy onto an EARLY row."""
        table = self._mf2_table(tf)
        with self._lock:
            self._conn.execute(
                f"UPDATE {table} SET actual_color=?, confirmed=? WHERE id=?",
                (actual_color, confirmed, trade_id),
            )
            self._conn.commit()

    def get_mf2_trades_tf(self, tf: str, limit: int = 200) -> list[dict]:
        """All momentum_trades_mf2_{tf} rows, most recent first."""
        table  = self._mf2_table(tf)
        cursor = self._conn.execute(
            f"SELECT * FROM {table} ORDER BY ts DESC LIMIT ?", (limit,)
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_mf2_stats_tf(self, tf: str) -> dict:
        """Live aggregate stats for momentum_trades_mf2_{tf}, including prediction-accuracy metrics."""
        table = self._mf2_table(tf)
        row = self._conn.execute(
            f"""
            SELECT
                COUNT(DISTINCT slot_start)                                  AS total_bars,
                SUM(CASE WHEN direction IS NOT NULL THEN 1 ELSE 0 END)     AS total_bets,
                SUM(CASE WHEN phase='EARLY' AND direction IS NOT NULL THEN 1 ELSE 0 END) AS early_bets,
                SUM(CASE WHEN phase='FALLBACK' THEN 1 ELSE 0 END)          AS fallback_bets,
                SUM(CASE WHEN phase='SKIP_LOW_CONFIDENCE' THEN 1 ELSE 0 END) AS low_confidence_skips,
                SUM(CASE WHEN confirmed=1 THEN 1 ELSE 0 END)               AS confirmed_correct,
                SUM(CASE WHEN confirmed=0 THEN 1 ELSE 0 END)               AS confirmed_wrong,
                SUM(CASE WHEN outcome='WIN'  THEN 1 ELSE 0 END)            AS wins,
                SUM(CASE WHEN outcome='LOSS' THEN 1 ELSE 0 END)            AS losses,
                SUM(CASE WHEN outcome IS NULL AND direction IS NOT NULL
                              AND resolution IS NULL THEN 1 ELSE 0 END)    AS pending,
                SUM(CASE WHEN pnl_flat IS NOT NULL THEN pnl_flat ELSE 0 END) AS total_pnl,
                AVG(CASE WHEN direction IS NOT NULL THEN seconds_into_window END) AS avg_seconds_into_window
            FROM {table}
            """
        ).fetchone()

        wins   = row["wins"] or 0
        losses = row["losses"] or 0
        closed = wins + losses
        live_wr = round(wins / closed * 100, 1) if closed > 0 else None

        correct  = row["confirmed_correct"] or 0
        wrong    = row["confirmed_wrong"] or 0
        confirmed_total = correct + wrong
        prediction_accuracy = round(correct / confirmed_total * 100, 1) if confirmed_total > 0 else None

        avg_secs = row["avg_seconds_into_window"]
        return {
            "total_bars":            row["total_bars"] or 0,
            "total_bets":            row["total_bets"] or 0,
            "early_bets":            row["early_bets"] or 0,
            "fallback_bets":         row["fallback_bets"] or 0,
            "low_confidence_skips":  row["low_confidence_skips"] or 0,
            "prediction_accuracy":   prediction_accuracy,
            "wins":                  wins,
            "losses":                losses,
            "pending":               row["pending"] or 0,
            "closed":                closed,
            "live_wr":               live_wr,
            "total_pnl":             round(row["total_pnl"] or 0, 2),
            "avg_seconds_into_window": round(avg_secs, 1) if avg_secs is not None else None,
        }

    def get_unresolved_mf2_trades_tf(self, tf: str, limit: int = 100) -> list[dict]:
        """Same relaxed filter as get_unresolved_mf2_trades, for the {tf} table."""
        table  = self._mf2_table(tf)
        cursor = self._conn.execute(
            f"""
            SELECT * FROM {table}
            WHERE direction IS NOT NULL
              AND resolution IS NULL
              AND (resolve_attempts IS NULL OR resolve_attempts < 1440)
            ORDER BY slot_start ASC
            LIMIT ?
            """,
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def update_mf2_outcome_tf(
        self, tf: str, trade_id: int, resolution: str, outcome: str,
        pnl_flat: float, resolved_at: int,
    ) -> None:
        """Write-once outcome guard — won't overwrite an already-resolved row."""
        table = self._mf2_table(tf)
        with self._lock:
            self._conn.execute(
                f"""
                UPDATE {table}
                SET resolution=?, outcome=?, pnl_flat=?, resolved_at=?
                WHERE id=? AND resolution IS NULL
                """,
                (resolution, outcome, pnl_flat, resolved_at, trade_id),
            )
            self._conn.commit()

    def increment_mf2_resolve_attempts_tf(self, tf: str, trade_id: int) -> None:
        table = self._mf2_table(tf)
        with self._lock:
            self._conn.execute(
                f"UPDATE {table} SET resolve_attempts = COALESCE(resolve_attempts,0)+1 WHERE id=?",
                (trade_id,),
            )
            self._conn.commit()

    # ── Helpers ────────────────────────────────────────────────────────────────

    _VALID_TF = frozenset({"1m", "5m", "15m", "1h", "4h"})

    def _get_candles_raw(self, tf: str, limit: int) -> list[dict]:
        """Get raw candles as list of dicts."""
        if tf not in self._VALID_TF:
            raise ValueError(f"Invalid timeframe: {tf!r}")
        cursor = self._conn.execute(
            f"SELECT * FROM candles_{tf} ORDER BY ts DESC LIMIT ?", (limit,)
        )
        rows = cursor.fetchall()
        return [dict(row) for row in reversed(rows)]  # chronological order

    def _get_candles_df(self, tf: str, limit: int) -> Optional[pd.DataFrame]:
        """Get candles as DataFrame."""
        if tf not in self._VALID_TF:
            raise ValueError(f"Invalid timeframe: {tf!r}")
        try:
            df = pd.read_sql_query(
                f"SELECT * FROM candles_{tf} ORDER BY ts DESC LIMIT ?",
                self._conn,
                params=(limit,),
            )
            if df.empty:
                return None
            return df.iloc[::-1].reset_index(drop=True)  # chronological
        except Exception:
            return None
