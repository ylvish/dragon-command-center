"""
tools/vol_low_comparison.py

CRIT-6 investigation: compare D1–D10 win rates under two vol_low definitions:
  A) vrank < 30   (current live code — 200-bar empirical percentile rank)
  B) vratio < 0.7 (candidate original — ratio to 20-bar rolling mean)

If the design WRs (D1=85.4%, D2=83%) came from vratio<0.7, we'd expect
WR under definition B to be noticeably higher than under definition A.

Usage:
  py tools/vol_low_comparison.py
"""
from __future__ import annotations

import sys
import math
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from indicators import enrich
from ohlcv_utils import aggregate_to_tf

CSV_PATH    = ROOT / "btcusd_1-min_data.csv"
WARMUP_BARS = 260
START_2024  = 1704067200  # 2024-01-01 00:00 UTC
HORIZON_1H  = 60          # 1m bars



def safe(val):
    if val is None:
        return None
    try:
        return None if math.isnan(float(val)) else float(val)
    except (TypeError, ValueError):
        return None


# ── Dragon condition sets (no vol_low — we inject it externally) ──────────────
# Returns True if all non-vol conditions are met.

def _d1_base(row) -> bool:
    streak   = safe(row.get("streak"))
    vwapd    = safe(row.get("vwapd"))
    atr      = safe(row.get("atr"))
    atr_p5   = safe(row.get("atr_prev5"))
    rv_pct   = safe(row.get("rv_pct"))
    vwap_v   = safe(row.get("vwap_valid"))
    return (streak is not None and streak >= 4 and
            vwapd is not None and vwapd > 0.001 and
            atr is not None and atr_p5 is not None and atr < atr_p5 and
            (rv_pct is None or rv_pct <= 85) and
            vwap_v is not None and vwap_v == 1)

def _d2_base(row) -> bool:
    streak  = safe(row.get("streak"))
    above50 = safe(row.get("above50"))
    atr     = safe(row.get("atr"))
    atr_p5  = safe(row.get("atr_prev5"))
    rv_pct  = safe(row.get("rv_pct"))
    return (streak is not None and streak >= 4 and
            above50 is not None and above50 == 1 and
            atr is not None and atr_p5 is not None and atr < atr_p5 and
            (rv_pct is None or rv_pct <= 85))

def _d3_base(row) -> bool:
    streak  = safe(row.get("streak"))
    above50 = safe(row.get("above50"))
    vwapd   = safe(row.get("vwapd"))
    return (streak is not None and streak >= 4 and
            above50 is not None and above50 == 1 and
            vwapd is not None and vwapd < -0.001)

def _d4_base(row) -> bool:
    streak = safe(row.get("streak"))
    above50 = safe(row.get("above50"))
    bw     = safe(row.get("bw"))
    bwmin  = safe(row.get("bwmin"))
    return (streak is not None and streak >= 4 and
            above50 is not None and above50 == 1 and
            bw is not None and bwmin is not None and bw <= bwmin)

def _d5_base(row) -> bool:
    streak = safe(row.get("streak"))
    bull   = safe(row.get("bull"))
    atr    = safe(row.get("atr"))
    atrm   = safe(row.get("atr_mean14"))
    return (streak is not None and streak <= -3 and
            bull is not None and bull == 0 and
            atr is not None and atrm is not None and atr > atrm * 1.1)

def _d6_base(row) -> bool:
    streak = safe(row.get("streak"))
    bull   = safe(row.get("bull"))
    dow    = safe(row.get("dow"))
    return (streak is not None and streak <= -4 and
            bull is not None and bull == 1 and
            dow is not None and int(dow) == 3)

def _d7_base(row) -> bool:
    streak = safe(row.get("streak"))
    bull   = safe(row.get("bull"))
    rsi    = safe(row.get("rsi14"))
    return (streak is not None and streak <= -4 and
            bull is not None and bull == 1 and
            rsi is not None and 30 <= rsi < 40)

def _d8_base(row) -> bool:
    streak = safe(row.get("streak"))
    bull   = safe(row.get("bull"))
    vwapd  = safe(row.get("vwapd"))
    dow    = safe(row.get("dow"))
    return (streak is not None and streak <= -3 and
            bull is not None and bull == 1 and
            vwapd is not None and vwapd < -0.001 and
            dow is not None and int(dow) == 0)

def _d9_base(row) -> bool:
    streak  = safe(row.get("streak"))
    bull    = safe(row.get("bull"))
    above50 = safe(row.get("above50"))
    rsi     = safe(row.get("rsi14"))
    return (streak is not None and streak >= 3 and
            bull is not None and bull == 0 and
            above50 is not None and above50 == 1 and
            rsi is not None and 60 <= rsi < 70)

def _d10_base(row) -> bool:
    streak = safe(row.get("streak"))
    bull   = safe(row.get("bull"))
    pctb   = safe(row.get("pctb"))
    rsi    = safe(row.get("rsi14"))
    return (streak is not None and streak <= -3 and
            bull is not None and bull == 1 and
            pctb is not None and pctb < 0 and
            rsi is not None and rsi < 40)

BASE_FNS = {
    "D1": (_d1_base, "5m",  "DOWN"),
    "D2": (_d2_base, "5m",  "DOWN"),
    "D3": (_d3_base, "15m", "DOWN"),
    "D4": (_d4_base, "1h",  "DOWN"),
    "D5": (_d5_base, "15m", "UP"),
    "D6": (_d6_base, "1h",  "UP"),
    "D7": (_d7_base, "15m", "UP"),
    "D8": (_d8_base, "1h",  "UP"),
    "D9": (_d9_base, "1h",  "DOWN"),
    "D10":(_d10_base,"15m", "UP"),
}

DESIGN_WR = {
    "D1": 85.4, "D2": 83.0, "D3": 70.6, "D4": 69.8,
    "D5": 70.4, "D6": 70.4, "D7": 67.5, "D8": 73.1,
    "D9": 69.6, "D10": 76.4,
}


# ── Backtest one TF with given vol_low column ─────────────────────────────────

def run_tf(df_enriched: pd.DataFrame, vol_col: str, threshold: float,
           base_fn, direction: str) -> tuple[int, float]:
    """Returns (n_fires, wr_1h) for a dragon evaluated on df_enriched."""
    close_arr = df_enriched["close"].to_numpy()
    n_bars    = len(df_enriched)
    wins = 0
    fires = 0

    for i in range(WARMUP_BARS, n_bars - HORIZON_1H):
        row = df_enriched.iloc[i]
        vol_val = safe(row.get(vol_col))
        if vol_val is None:
            continue
        vol_ok = vol_val < threshold
        if not vol_ok:
            continue
        if not base_fn(row):
            continue
        # Signal fired — check 1h outcome
        entry = close_arr[i]
        exit_ = close_arr[i + HORIZON_1H]
        if direction == "UP":
            wins += (exit_ > entry)
        else:
            wins += (exit_ < entry)
        fires += 1

    wr = (wins / fires * 100) if fires > 0 else 0.0
    return fires, wr


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("Loading Bitstamp 1m CSV (2024+ only)...")
    chunks = []
    for chunk in pd.read_csv(CSV_PATH, chunksize=500_000, low_memory=False):
        chunk.columns = [c.lower() for c in chunk.columns]
        for col in ["timestamp","open","high","low","close","volume"]:
            chunk[col] = pd.to_numeric(chunk[col], errors="coerce")
        chunk = chunk.dropna(subset=["timestamp","close"])
        chunk["timestamp"] = chunk["timestamp"].astype("int64")
        chunk = chunk[chunk["timestamp"] >= START_2024]
        if not chunk.empty:
            chunks.append(chunk[["timestamp","open","high","low","close","volume"]])
    df_1m = pd.concat(chunks, ignore_index=True)
    df_1m = df_1m.drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    print(f"  {len(df_1m):,} 1m bars")

    TF_PERIODS = {"5m": 300, "15m": 900, "1h": 3600}

    # Enrich each TF
    enriched = {}
    for tf, period in TF_PERIODS.items():
        agg = aggregate_to_tf(df_1m, period)
        enriched[tf] = enrich(agg)
        print(f"  {tf}: {len(agg):,} bars enriched")

    print()
    print(f"{'Dragon':6s} {'TF':4s} {'Dir':5s} | "
          f"{'vrank<30':>10s} {'N_vrank':>8s} | "
          f"{'vratio<0.7':>10s} {'N_ratio':>8s} | "
          f"{'Design WR':>10s} | {'Closer to design?':s}")
    print("-" * 90)

    for did, (fn, tf, direction) in BASE_FNS.items():
        df_tf = enriched[tf]
        n_vrank, wr_vrank   = run_tf(df_tf, "vrank",  30,  fn, direction)
        n_vratio, wr_vratio = run_tf(df_tf, "vratio", 0.7, fn, direction)
        design = DESIGN_WR[did]

        diff_vrank  = abs(wr_vrank  - design)
        diff_vratio = abs(wr_vratio - design)
        closer = "vratio<0.7" if diff_vratio < diff_vrank else "vrank<30"

        print(f"{did:6s} {tf:4s} {direction:5s} | "
              f"{wr_vrank:9.2f}% {n_vrank:8d} | "
              f"{wr_vratio:9.2f}% {n_vratio:8d} | "
              f"{design:9.1f}% | {closer}")

    print()
    print("Interpretation:")
    print("  If vratio<0.7 WRs are consistently closer to Design WR => original discovery used vratio.")
    print("  If neither matches Design WR closely => original WRs came from a cherry-picked/different sample.")


if __name__ == "__main__":
    main()
