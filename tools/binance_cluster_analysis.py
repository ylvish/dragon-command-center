"""
binance_cluster_analysis.py
Steps 2 & 3: validate the SC17 "5m vol-spike capitulation" cluster on
Binance-NATIVE BTCUSDT 1m data (the exchange we actually trade on), and run a
transaction-cost stress test.

What it does
------------
1. Fetch (and cache) Binance BTCUSDT 1m klines for the analysis window.
2. Aggregate to 5m, enrich (look-ahead-fixed indicators), scan the cluster.
3. For every fire compute the directional outcome at 15m / 1h / 4h from the
   real forward 1m path (same logic as backtest.py — no look-ahead).
4. Per strategy: N, WR, Wilson 95% CI, edge vs breakeven, and a COST SWEEP
   (0–5%) with the break-even cost where edge_ci_low crosses zero.
5. Compare Binance-native WR against the Bitstamp-CSV baseline.

Usage
-----
  py tools/binance_cluster_analysis.py --start 2024-01-01
  py tools/binance_cluster_analysis.py --start 2024-01-01 --horizon 1h
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
DATA = ROOT / "data"

from indicators import enrich
from data_engine import aggregate_to_tf
from signal_scanner import DRAGONS, check_dragon
from sniper_scanner import SNIPERS, check_sniper
from backtest import compute_outcome

# The 5m vol-spike capitulation family (all share vol_spike_big_dn, 5m UP).
CLUSTER = ["SC17", "SC2", "SC8", "D11", "D16", "D17"]

# Bitstamp-CSV OOS (2024+) baseline from data/backtest_verdicts.csv, for comparison.
BITSTAMP_OOS = {  # id: (n_oos, wr_oos_1h%)
    "SC17": (5745, 55.79), "SC2": (4171, 55.31), "SC8": (2068, 54.35),
    "D11": (707, 54.46),  "D16": (822, 55.72),  "D17": (822, 55.72),
}

URL = "https://api.binance.com/api/v3/klines"
SYMBOL = "BTCUSDT"


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a binomial proportion (small-N safe)."""
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (centre - half, centre + half)


def fetch_binance_1m(start_ts: int, end_ts: int, cache: Path) -> pd.DataFrame:
    """Fetch BTCUSDT 1m from Binance, forward-paginated, with a CSV cache."""
    if cache.exists():
        df = pd.read_csv(cache)
        if not df.empty and df["timestamp"].min() <= start_ts + 60 and df["timestamp"].max() >= end_ts - 120:
            print(f"  cache hit: {cache.name} ({len(df):,} rows)")
            return df[(df["timestamp"] >= start_ts) & (df["timestamp"] <= end_ts)].reset_index(drop=True)

    rows: list[dict] = []
    cur = start_ts * 1000
    end_ms = end_ts * 1000
    total_expected = (end_ts - start_ts) // 60
    print(f"  downloading Binance 1m {datetime.utcfromtimestamp(start_ts):%Y-%m-%d} -> "
          f"{datetime.utcfromtimestamp(end_ts):%Y-%m-%d}  (~{total_expected:,} bars)")
    while cur < end_ms:
        params = {"symbol": SYMBOL, "interval": "1m", "limit": 1000, "startTime": cur}
        try:
            data = requests.get(URL, params=params, timeout=20).json()
        except Exception as exc:
            print(f"  fetch error: {exc} — retrying in 2s")
            time.sleep(2)
            continue
        if not data or isinstance(data, dict):
            break
        for b in data:
            rows.append({"timestamp": int(b[0]) // 1000, "open": float(b[1]), "high": float(b[2]),
                         "low": float(b[3]), "close": float(b[4]), "volume": float(b[5])})
        cur = int(data[-1][0]) + 60_000  # next minute after last bar
        if len(rows) % 50000 < 1000:
            print(f"    {len(rows):,}/{total_expected:,} bars...", flush=True)
        if len(data) < 1000:
            break
        time.sleep(0.12)  # be polite to the weight budget

    df = (pd.DataFrame(rows).drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True))
    df = df[(df["timestamp"] >= start_ts) & (df["timestamp"] <= end_ts)].reset_index(drop=True)
    df.to_csv(cache, index=False)
    print(f"  saved {len(df):,} rows -> {cache.name}")
    return df


def scan_cluster(df_1m: pd.DataFrame) -> pd.DataFrame:
    """Scan the 5m cluster strategies over the whole series; compute outcomes."""
    WARMUP = 260
    raw5 = aggregate_to_tf(df_1m.to_dict("records"), 300).reset_index(drop=True)
    enr = enrich(raw5).reset_index(drop=True)
    ts_arr = df_1m["timestamp"].to_numpy(dtype="int64")

    checks = {}
    for sid in CLUSTER:
        if sid in DRAGONS:
            checks[sid] = (DRAGONS[sid], check_dragon)
        else:
            checks[sid] = (SNIPERS[sid], check_sniper)

    out: list[dict] = []
    for i in range(WARMUP, len(enr)):
        row = enr.iloc[i]
        entry_ts = int(row["timestamp"])
        entry_px = float(row["close"])
        post = entry_ts + 300
        start_1m = int(np.searchsorted(ts_arr, post, side="left"))
        for sid, (meta, fn) in checks.items():
            fired, _ = fn(sid, row)
            if not fired:
                continue
            rec = {"id": sid, "ts": entry_ts, "entry": entry_px,
                   "date": datetime.utcfromtimestamp(entry_ts).strftime("%Y-%m-%d %H:%M")}
            for tag, nb in [("15m", 15), ("1h", 60), ("4h", 240)]:
                end_1m = start_1m + nb
                if start_1m >= len(df_1m) or end_1m > len(df_1m):
                    rec[f"out_{tag}"] = None
                else:
                    sl = df_1m.iloc[start_1m:end_1m]
                    o, _, _, _ = compute_outcome("UP", entry_px, sl["high"], sl["low"], sl["close"])
                    rec[f"out_{tag}"] = o
            out.append(rec)
    return pd.DataFrame(out)


def summarize(fires: pd.DataFrame, horizon: str) -> pd.DataFrame:
    col = f"out_{horizon}"
    rows = []
    for sid in CLUSTER:
        sub = fires[fires["id"] == sid]
        res = sub[col].dropna()
        n = len(res)
        wins = int((res == "WIN").sum())
        wr = wins / n if n else 0.0
        lo, hi = wilson(wins, n)
        base_n, base_wr = BITSTAMP_OOS.get(sid, (None, None))
        rows.append({
            "id": sid, "n": n, "wins": wins,
            "wr_%": round(wr * 100, 2),
            "ci_lo_%": round(lo * 100, 2), "ci_hi_%": round(hi * 100, 2),
            "edge@2%_%": round((wr - 0.52) * 100, 2),
            "edge_ci_lo@2%_%": round((lo - 0.52) * 100, 2),
            "breakeven_cost_%": round((lo - 0.50) * 100, 2),  # cost where edge_ci_lo hits 0
            "bitstamp_wr_%": base_wr, "bitstamp_n": base_n,
            "delta_vs_bitstamp": round(wr * 100 - base_wr, 2) if base_wr else None,
        })
    return pd.DataFrame(rows)


def cost_sweep(fires: pd.DataFrame, horizon: str) -> pd.DataFrame:
    col = f"out_{horizon}"
    costs = [0.0, 0.01, 0.02, 0.03, 0.04, 0.05]
    rows = []
    for sid in CLUSTER:
        sub = fires[fires["id"] == sid]
        res = sub[col].dropna()
        n = len(res); wins = int((res == "WIN").sum())
        lo, _ = wilson(wins, n)
        wr = wins / n if n else 0.0
        row = {"id": sid, "n": n, "wr_%": round(wr * 100, 2)}
        for c in costs:
            be = 0.50 + c
            row[f"edge_cilo@{int(c*100)}%"] = round((lo - be) * 100, 2)
        rows.append(row)
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2024-01-01", help="UTC start date YYYY-MM-DD")
    ap.add_argument("--end", default=None, help="UTC end date YYYY-MM-DD (default now)")
    ap.add_argument("--horizon", default="1h", choices=["15m", "1h", "4h"])
    args = ap.parse_args()

    start_ts = int(datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    end_ts = (int(datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
              if args.end else int(datetime.now(timezone.utc).timestamp()))
    cache = DATA / "binance_btcusdt_1m.csv"

    print("=" * 70)
    print("  SC17 CLUSTER — Binance-native validation + cost stress test")
    print(f"  window {args.start} -> {args.end or 'now'} | horizon {args.horizon}")
    print("=" * 70)

    df1m = fetch_binance_1m(start_ts, end_ts, cache)
    if df1m.empty or len(df1m) < 300 * 300:
        sys.exit(f"insufficient data ({len(df1m)} 1m rows)")
    d0 = datetime.utcfromtimestamp(int(df1m['timestamp'].iloc[0]))
    d1 = datetime.utcfromtimestamp(int(df1m['timestamp'].iloc[-1]))
    print(f"  {len(df1m):,} 1m rows | {d0:%Y-%m-%d} -> {d1:%Y-%m-%d}\n")

    fires = scan_cluster(df1m)
    fires.to_csv(DATA / "sc17_cluster_binance_fires.csv", index=False)
    print(f"  {len(fires):,} cluster fires -> data/sc17_cluster_binance_fires.csv\n")

    summ = summarize(fires, args.horizon)
    print(f"[STEP 2] Binance-native vs Bitstamp ({args.horizon} horizon)")
    print(summ.to_string(index=False))
    summ.to_csv(DATA / "sc17_cluster_binance_summary.csv", index=False)

    print(f"\n[STEP 3] Cost stress — edge_ci_low (%) at each cost ({args.horizon})")
    sweep = cost_sweep(fires, args.horizon)
    print(sweep.to_string(index=False))
    sweep.to_csv(DATA / "sc17_cluster_cost_sweep.csv", index=False)
    print("\n  (edge_ci_low > 0 = still profitable at that cost, on the pessimistic CI bound)")


if __name__ == "__main__":
    main()
