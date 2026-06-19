"""
compute_metrics.py
CP6 + CP7: Compute all-time and 2024-only per-strategy metrics from backtest_results.csv.
Outputs:
  data/backtest_summary_alltime.csv
  data/backtest_summary_2024.csv
  data/recent_fires.csv
"""
from __future__ import annotations
import json
from pathlib import Path
import numpy as np
import pandas as pd
from scipy import stats
from signal_scanner import DRAGONS
from sniper_scanner import SNIPERS
from utils import wilson_ci

DATA_DIR = Path(__file__).parent / "data"
HORIZONS = ["5m", "15m", "1h", "4h"]
BREAKEVEN_COST = 0.02  # 2% cost assumption for binary/Polymarket framing


def strategy_metrics(sub: pd.DataFrame, tag: str) -> dict:
    """Compute per-strategy metrics for a given window and horizon tag."""
    col = f"outcome_{tag}"
    valid = sub[col].dropna()
    n = len(valid)
    wins = (valid == "WIN").sum()
    wr = wins / n if n > 0 else 0.0
    ci_lo, ci_hi = wilson_ci(wins, n)
    breakeven = 0.5 + BREAKEVEN_COST
    edge = wr - breakeven
    edge_ci_lo = ci_lo - breakeven

    mfe_col = f"mfe_{tag}"
    mae_col = f"mae_{tag}"
    mfe_vals = pd.to_numeric(sub[mfe_col], errors="coerce").dropna()
    mae_vals = pd.to_numeric(sub[mae_col], errors="coerce").dropna()

    return {
        f"n_{tag}": n,
        f"wr_{tag}": round(wr * 100, 2),
        f"wr_{tag}_ci_lo": round(ci_lo * 100, 2),
        f"wr_{tag}_ci_hi": round(ci_hi * 100, 2),
        f"edge_{tag}": round(edge * 100, 2),
        f"edge_{tag}_ci_lo": round(edge_ci_lo * 100, 2),
        f"mfe_{tag}_mean": round(float(mfe_vals.mean()), 3) if len(mfe_vals) > 0 else None,
        f"mae_{tag}_mean": round(float(mae_vals.mean()), 3) if len(mae_vals) > 0 else None,
    }


def compute_summary(df: pd.DataFrame, label: str) -> pd.DataFrame:
    """Compute full metrics table from a fire DataFrame."""
    all_meta = {**{k: v for k, v in DRAGONS.items()}, **{k: v for k, v in SNIPERS.items()}}

    rows = []
    for sid, sub in df.groupby("id"):
        meta = all_meta.get(sid)
        if meta is None:
            continue

        # Date range of fires
        ts_sorted = sub["ts"].sort_values()
        first_fire = pd.to_datetime(ts_sorted.iloc[0], unit="s", utc=True).strftime("%Y-%m-%d")
        last_fire  = pd.to_datetime(ts_sorted.iloc[-1], unit="s", utc=True).strftime("%Y-%m-%d")

        # Fires per week
        span_days = (ts_sorted.iloc[-1] - ts_sorted.iloc[0]) / 86400
        fires_pw  = round(len(sub) / (span_days / 7), 2) if span_days > 7 else None

        # Max adverse streak (longest consecutive LOSS run)
        outcomes_1h = sub.sort_values("ts")["outcome_1h"].dropna().tolist()
        max_loss_streak = 0
        cur = 0
        for o in outcomes_1h:
            if o == "LOSS":
                cur += 1
                max_loss_streak = max(max_loss_streak, cur)
            else:
                cur = 0

        row = {
            "id":         sid,
            "name":       meta.name,
            "type":       "dragon" if sid.startswith("D") else "sniper",
            "tf":         meta.tf,
            "direction":  meta.direction,
            "design_wr":  meta.wr * 100,
            "design_n":   meta.n,
            "kelly_bet":  meta.kelly_bet,
            "n_fired":    len(sub),
            "first_fire": first_fire,
            "last_fire":  last_fire,
            "fires_pw":   fires_pw,
            "max_loss_streak": max_loss_streak,
            "window":     label,
        }
        for tag in HORIZONS:
            row.update(strategy_metrics(sub, tag))
        rows.append(row)

    return pd.DataFrame(rows).sort_values("n_fired", ascending=False).reset_index(drop=True)


def get_recent_fires(df: pd.DataFrame, n: int = 10) -> pd.DataFrame:
    """Last N fires per strategy with full outcome columns."""
    cols = ["id", "name", "tf", "direction", "date", "entry",
            "outcome_5m", "outcome_15m", "outcome_1h", "outcome_4h"]
    parts = []
    for sid, sub in df.groupby("id"):
        recent = sub.sort_values("ts", ascending=False).head(n)[cols]
        parts.append(recent)
    return pd.concat(parts, ignore_index=True)


def main():
    src = DATA_DIR / "backtest_results.csv"
    print(f"Loading {src}...")
    df = pd.read_csv(src)
    print(f"  {len(df):,} fire rows loaded")

    # ── All-time ─────────────────────────────────────────────────────────────
    print("Computing all-time metrics...")
    df_all = compute_summary(df, "all_time")
    out_all = DATA_DIR / "backtest_summary_alltime.csv"
    df_all.to_csv(out_all, index=False)
    print(f"  Saved {len(df_all)} strategy rows -> {out_all}")

    # ── 2024+ only ───────────────────────────────────────────────────────────
    CUT_2024 = 1704067200  # 2024-01-01 00:00 UTC
    df_2024  = df[df["ts"] >= CUT_2024]
    print(f"2024+ fires: {len(df_2024):,}")
    df_24 = compute_summary(df_2024, "2024_plus")
    out_24 = DATA_DIR / "backtest_summary_2024.csv"
    df_24.to_csv(out_24, index=False)
    print(f"  Saved {len(df_24)} strategy rows -> {out_24}")

    # ── Recent fires ─────────────────────────────────────────────────────────
    print("Extracting last 10 fires per strategy...")
    df_recent = get_recent_fires(df, n=10)
    out_rec = DATA_DIR / "recent_fires.csv"
    df_recent.to_csv(out_rec, index=False)
    print(f"  Saved {len(df_recent)} recent fire rows -> {out_rec}")

    # ── Quick summary ─────────────────────────────────────────────────────────
    print()
    print(f"{'ID':<6} {'TF':<5} {'Dir':<5} {'N(all)':>7} {'WR_1h%':>8} {'WR_1h_2024%':>12} {'Edge_1h%':>9}")
    print("-" * 60)
    merged = df_all[["id","tf","direction","n_fired","wr_1h","edge_1h"]].merge(
        df_24[["id","wr_1h"]].rename(columns={"wr_1h":"wr_1h_2024"}),
        on="id", how="left"
    ).sort_values("wr_1h_2024", ascending=False)
    for _, r in merged.iterrows():
        print(f"{r['id']:<6} {r['tf']:<5} {r['direction']:<5} {r['n_fired']:>7,}"
              f" {r['wr_1h']:>7.1f}%"
              f" {r['wr_1h_2024'] if pd.notna(r['wr_1h_2024']) else '—':>11}"
              f" {r['edge_1h']:>8.1f}%")
    print()
    print("METRICS DONE.")


if __name__ == "__main__":
    main()
