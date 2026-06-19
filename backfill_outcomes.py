"""
backfill_outcomes.py
Fetch historical Binance prices and write WIN/LOSS outcomes for every historical
signal that currently has no outcome recorded for its own TF.

A 5m signal fired at T → fetch close of 1m bar at T+300
A 15m signal fired at T → fetch close of 1m bar at T+900
A 1h signal fired at T  → fetch close of 1m bar at T+3600

Safe to run while server.py is live (SQLite WAL mode, write-once guard).
Safe to run multiple times (skips already-filled rows).

Usage:
    python backfill_outcomes.py
"""
import sqlite3
import time
from pathlib import Path

import requests

DB_PATH     = Path(__file__).parent / "data" / "dragon.db"
BINANCE_URL = "https://api.binance.com/api/v3/klines"
TF_SECONDS  = {"5m": 300, "15m": 900, "1h": 3600}


def fetch_close(target_ts: int) -> float | None:
    """Return the 1m close price at target_ts from Binance history. None on failure."""
    bar_start_ms = (target_ts // 60) * 60 * 1000
    try:
        r = requests.get(
            BINANCE_URL,
            params={"symbol": "BTCUSDT", "interval": "1m", "startTime": bar_start_ms, "limit": 1},
            timeout=10,
        )
        data = r.json()
        if data and len(data[0]) >= 5:
            return float(data[0][4])  # index 4 = 1m close
    except Exception as exc:
        print(f"    fetch error for ts={target_ts}: {exc}")
    return None


def main() -> None:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")

    # Add outcome_5m / price_5m columns if this DB predates them
    existing_cols = {r[1] for r in conn.execute("PRAGMA table_info(signal_outcomes)")}
    for col, decl in (("price_5m", "REAL"), ("outcome_5m", "TEXT")):
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE signal_outcomes ADD COLUMN {col} {decl}")
            print(f"Migrated: added {col} column")
    conn.commit()

    pending = conn.execute("""
        SELECT s.id, s.ts, s.tf, s.direction, s.price
        FROM signals s
        LEFT JOIN signal_outcomes so ON s.id = so.signal_id
        WHERE (s.tf = '5m'  AND (so.signal_id IS NULL OR so.outcome_5m  IS NULL))
           OR (s.tf = '15m' AND (so.signal_id IS NULL OR so.outcome_15m IS NULL))
           OR (s.tf = '1h'  AND (so.signal_id IS NULL OR so.outcome_1h  IS NULL))
        ORDER BY s.ts ASC
    """).fetchall()

    total = len(pending)
    print(f"Signals needing backfill: {total}\n")

    wins = losses = skipped = 0
    now_ts = int(time.time())

    for i, row in enumerate(pending, 1):
        sig_id      = row["id"]
        fired_ts    = row["ts"]
        tf          = row["tf"]
        direction   = row["direction"]
        entry_price = row["price"]

        offset = TF_SECONDS.get(tf)
        if offset is None:
            print(f"[{i}/{total}] id={sig_id} tf={tf} — unknown TF, skipped")
            skipped += 1
            continue

        check_ts = fired_ts + offset
        if check_ts > now_ts - 60:
            print(f"[{i}/{total}] id={sig_id} {tf} — checkpoint not yet due, skipped")
            skipped += 1
            continue

        close_price = fetch_close(check_ts)
        if close_price is None:
            print(f"[{i}/{total}] id={sig_id} {tf} fired={fired_ts} — Binance fetch failed, skipped")
            skipped += 1
            continue

        pnl     = close_price - entry_price
        outcome = "WIN" if (direction == "UP" and pnl > 0) or (direction == "DOWN" and pnl < 0) else "LOSS"
        pnl_pct = pnl / entry_price * 100

        price_col   = f"price_{tf}"
        outcome_col = f"outcome_{tf}"

        conn.execute("INSERT OR IGNORE INTO signal_outcomes (signal_id) VALUES (?)", (sig_id,))
        conn.execute(
            f"UPDATE signal_outcomes SET {price_col}=?, {outcome_col}=? "
            f"WHERE signal_id=? AND {outcome_col} IS NULL",
            (close_price, outcome, sig_id),
        )
        conn.commit()

        if outcome == "WIN":
            wins += 1
        else:
            losses += 1

        marker = "W" if outcome == "WIN" else "L"
        print(
            f"[{i}/{total}] {marker} id={sig_id:>4}  {tf:>3}  {direction:>4}  "
            f"entry=${entry_price:>9,.2f}  exit=${close_price:>9,.2f}  "
            f"{pnl_pct:+.2f}%  {outcome}"
        )

        time.sleep(0.25)  # ~4 req/s — well within Binance 1200 req/min limit

    conn.close()

    closed = wins + losses
    wr = wins / closed * 100 if closed else 0
    print(f"\n{'='*60}")
    print(f"Done.  {wins} WIN  {losses} LOSS  {skipped} skipped")
    print(f"Win rate: {wr:.1f}%  ({closed} evaluated)")


if __name__ == "__main__":
    main()
