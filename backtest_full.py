"""
backtest_full.py
Full backtest: all 71 strategies × 2018+ Bitstamp data × 5m/15m/1h/4h horizons.
Saves data/backtest_results.csv (one row per fire).
"""
from __future__ import annotations
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from ohlcv_utils import aggregate_to_tf

DATA_DIR     = Path(__file__).parent / "data"
CSV_PATH     = Path(__file__).parent / "btcusd_1-min_data.csv"
WARMUP_BARS  = 260
START_TS     = 1514764800  # 2018-01-01 00:00 UTC
HORIZONS     = {"5m": 5, "15m": 15, "1h": 60, "4h": 240}

TF_SECONDS   = {"5m": 300, "15m": 900, "1h": 3600}


# ── Data loading ──────────────────────────────────────────────────────────────

def load_2018_plus() -> pd.DataFrame:
    print("Loading btcusd_1-min_data.csv (2018+ only)...")
    t0 = time.time()
    chunks = []
    for chunk in pd.read_csv(CSV_PATH, chunksize=500_000, low_memory=False):
        chunk.columns = [c.lower() for c in chunk.columns]
        for col in ["timestamp", "open", "high", "low", "close", "volume"]:
            chunk[col] = pd.to_numeric(chunk[col], errors="coerce")
        chunk = chunk.dropna(subset=["timestamp", "close"])
        chunk["timestamp"] = chunk["timestamp"].astype("int64")
        chunk = chunk[chunk["timestamp"] >= START_TS]
        if not chunk.empty:
            chunks.append(chunk[["timestamp", "open", "high", "low", "close", "volume"]])
    df = pd.concat(chunks, ignore_index=True)
    df = df.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    print(f"  {len(df):,} rows | {(time.time()-t0):.1f}s")
    return df



# ── Outcome computation ───────────────────────────────────────────────────────

def compute_outcomes(
    direction: str,
    entry_px: float,
    start_1m: int,
    n_1m: int,
    close_arr: np.ndarray,
    high_arr:  np.ndarray,
    low_arr:   np.ndarray,
) -> dict:
    results = {}
    for tag, n_bars in HORIZONS.items():
        end_1m = start_1m + n_bars
        if start_1m >= n_1m or end_1m > n_1m:
            results[f"outcome_{tag}"] = None
            results[f"mfe_{tag}"]     = None
            results[f"mae_{tag}"]     = None
        else:
            exit_p = close_arr[end_1m - 1]
            hi     = high_arr[start_1m:end_1m].max()
            lo     = low_arr[start_1m:end_1m].min()
            if direction == "UP":
                mfe = (hi    - entry_px) / entry_px * 100
                mae = (lo    - entry_px) / entry_px * 100
                win = exit_p > entry_px
            else:
                mfe = (entry_px - lo)    / entry_px * 100
                mae = (entry_px - hi)    / entry_px * 100
                win = exit_p < entry_px
            results[f"outcome_{tag}"] = "WIN" if win else "LOSS"
            results[f"mfe_{tag}"]     = round(float(mfe), 3)
            results[f"mae_{tag}"]     = round(float(mae), 3)
    return results


# ── Main scan ─────────────────────────────────────────────────────────────────

def scan_all(df_1m: pd.DataFrame) -> pd.DataFrame:
    from signal_scanner import DRAGONS, check_dragon
    from sniper_scanner import SNIPERS, check_sniper
    from indicators import enrich

    ts_arr    = df_1m["timestamp"].to_numpy(dtype="int64")
    close_arr = df_1m["close"].to_numpy(dtype="float64")
    high_arr  = df_1m["high"].to_numpy(dtype="float64")
    low_arr   = df_1m["low"].to_numpy(dtype="float64")
    n_1m      = len(df_1m)

    all_strats = (
        [(did, d, check_dragon) for did, d in DRAGONS.items()] +
        [(sid, s, check_sniper) for sid, s in SNIPERS.items()]
    )

    signals: list[dict] = []
    total_t0 = time.time()

    for tf, period in TF_SECONDS.items():
        tf_t0 = time.time()
        df_tf = aggregate_to_tf(df_1m, period)
        if len(df_tf) <= WARMUP_BARS:
            print(f"  {tf}: only {len(df_tf)} bars — skip")
            continue

        df_enr = enrich(df_tf)

        strats = [(sid, meta, fn) for sid, meta, fn in all_strats if meta.tf == tf]
        print(f"  {tf}: {len(df_enr):,} bars | {len(strats)} strategies | scanning...")

        # Convert enriched df to list of dicts ONCE — 10x faster than .iloc[i] per row
        rows_list = df_enr.iloc[WARMUP_BARS:].to_dict("records")

        n_fired_tf = 0
        for bar_i, row in enumerate(rows_list):
            if bar_i % 100_000 == 0 and bar_i > 0:
                print(f"    ... {bar_i:,}/{len(rows_list):,} bars ({bar_i*100//len(rows_list)}%)", flush=True)
            entry_ts = int(row["timestamp"])
            entry_px = float(row["close"])
            post_ts  = entry_ts + period
            start_1m = int(np.searchsorted(ts_arr, post_ts, side="left"))

            for sid, meta, check_fn in strats:
                fired, conds = check_fn(sid, row)
                if not fired:
                    continue

                rec = {
                    "id":        sid,
                    "name":      meta.name,
                    "type":      "dragon" if sid.startswith("D") else "sniper",
                    "tf":        tf,
                    "direction": meta.direction,
                    "ts":        entry_ts,
                    "date":      datetime.fromtimestamp(entry_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
                    "year":      datetime.fromtimestamp(entry_ts, tz=timezone.utc).year,
                    "entry":     round(entry_px, 2),
                    "design_wr": meta.wr,
                    "design_n":  meta.n,
                    "kelly":     meta.kelly_bet,
                }
                rec.update(compute_outcomes(meta.direction, entry_px, start_1m, n_1m, close_arr, high_arr, low_arr))
                signals.append(rec)
                n_fired_tf += 1

        elapsed = time.time() - tf_t0
        print(f"    -> {n_fired_tf:,} fires in {elapsed:.1f}s")

    print(f"\nTotal: {len(signals):,} fires | {(time.time()-total_t0):.1f}s elapsed")
    return pd.DataFrame(signals) if signals else pd.DataFrame()


# ── Entry point ───────────────────────────────────────────────────────────────

if __name__ == "__main__":
    df_1m = load_2018_plus()
    df_sig = scan_all(df_1m)

    if df_sig.empty:
        print("No signals fired.")
        sys.exit(1)

    out = DATA_DIR / "backtest_results.csv"
    df_sig.to_csv(out, index=False)
    print(f"\nSaved {len(df_sig):,} rows -> {out}")

    # Quick summary
    print("\n--- Fire counts per strategy ---")
    counts = df_sig.groupby("id").size().sort_values(ascending=False)
    for sid, n in counts.items():
        meta_type = "D" if sid.startswith("D") else "S"
        print(f"  {sid:>5}: {n:>6,} fires")
