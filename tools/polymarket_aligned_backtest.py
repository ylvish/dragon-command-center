"""
polymarket_aligned_backtest.py
Score the SC17 cluster on the ACTUAL Polymarket contract clock.

Difference from the earlier backtest: instead of "price N minutes after the
signal", we model the real trade —
  * signal known at the 5m bar close (entry_ts + 300s)
  * you buy the NEXT market that opens >= signal_known + BUFFER (so you can get
    in 2-3 min before start at ~50/50)
  * the contract resolves UP if price(market_end) > price(market_start)
for each market cadence the user trades: 5m, 15m, 1h.

At a genuine 50/50 entry with ~0 fee, breakeven = 50%, so edge = WR - 50%.

Uses the cached Binance 1m (data/binance_btcusdt_1m.csv) and the cluster fires
(data/sc17_cluster_binance_fires.csv) produced by binance_cluster_analysis.py.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

CLUSTER = ["SC17", "SC2", "SC8", "D11", "D16", "D17"]
CADENCES = {"5m_mkt": 300, "15m_mkt": 900, "1h_mkt": 3600}
BUFFER = 120  # seconds: signal must be known >= 2 min before the market opens


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h, c + h)


def main():
    m1 = pd.read_csv(DATA / "binance_btcusdt_1m.csv")
    # Price AS OF an instant t = close of the most recent 1m bar that has closed by t.
    close_time = (m1["timestamp"].to_numpy(dtype="int64") + 60)
    close_px = m1["close"].to_numpy(dtype="float64")

    def price_at(t: int):
        idx = int(np.searchsorted(close_time, t, side="right")) - 1
        return None if idx < 0 or idx >= len(close_px) else float(close_px[idx])

    fires = pd.read_csv(DATA / "sc17_cluster_binance_fires.csv")
    print("=" * 78)
    print("  SC17 CLUSTER — Polymarket contract-aligned win rate")
    print("  entry: next market opening >= signal+2min, bought 2-3m prior at 50/50")
    print("  win: price(market_end) > price(market_start)   |  breakeven = 50%")
    print("=" * 78)

    for label, P in CADENCES.items():
        print(f"\n### {label}  (period {P//60} min) ###")
        print(f"{'id':<6}{'n_bets':>8}{'WR_%':>8}{'ci_lo':>8}{'ci_hi':>8}{'edge_%':>8}{'edge_cilo':>10}")
        rows = []
        for sid in CLUSTER:
            sub = fires[fires["id"] == sid]
            seen = set()  # dedupe: one bet per (market_start) per strategy
            wins = n = 0
            for entry_ts in sub["ts"].to_numpy(dtype="int64"):
                signal_known = int(entry_ts) + 300
                T = ((signal_known + BUFFER) // P + 1) * P  # next boundary strictly after known+buffer
                if T in seen:
                    continue
                op = price_at(T)
                cl = price_at(T + P)
                if op is None or cl is None:
                    continue
                seen.add(T)
                n += 1
                wins += 1 if cl > op else 0
            wr = wins / n if n else 0.0
            lo, hi = wilson(wins, n)
            rows.append((sid, n, wr, lo, hi))
            print(f"{sid:<6}{n:>8}{wr*100:>8.2f}{lo*100:>8.2f}{hi*100:>8.2f}"
                  f"{(wr-0.5)*100:>8.2f}{(lo-0.5)*100:>10.2f}")
        # Pooled cluster representative view (SC17 only, the cluster rep)
    print("\n(edge = WR - 50%.  edge_cilo > 0 means profitable even on the pessimistic CI bound,")
    print(" at a true 50/50 entry with ~0 fee.)")


if __name__ == "__main__":
    main()
