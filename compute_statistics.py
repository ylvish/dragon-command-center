"""
compute_statistics.py
CP8: BH-FDR correction across 71 strategies, walk-forward stability,
co-fire correlation matrix, redundancy cluster assignment.
Outputs:
  data/backtest_stats.csv       (per-strategy statistical results)
  data/cofire_matrix.csv        (71x71 co-fire correlation)
  data/walk_forward.csv         (per-strategy walk-forward windows)
"""
from __future__ import annotations
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from utils import wilson_ci

DATA_DIR = Path(__file__).parent / "data"
BREAKEVEN = 0.52  # 50% + 2% cost


# ── BH-FDR correction ─────────────────────────────────────────────────────────
def bh_fdr(pvals: np.ndarray, q: float = 0.10) -> np.ndarray:
    """Benjamini-Hochberg FDR correction. Returns adjusted p-values."""
    n = len(pvals)
    order = np.argsort(pvals)
    pvals_sorted = pvals[order]
    adjusted = np.minimum(1.0, pvals_sorted * n / (np.arange(1, n+1)))
    # Enforce monotonicity (take cumulative minimum from end)
    adjusted = np.minimum.accumulate(adjusted[::-1])[::-1]
    result = np.empty(n)
    result[order] = adjusted
    return result


# ── One-sided binomial p-value: WR > breakeven ───────────────────────────────
def one_sided_p(wins: int, n: int, p0: float = BREAKEVEN) -> float:
    """P(WR >= observed | p=p0), one-sided (upper tail)."""
    if n == 0:
        return 1.0
    # binom_test deprecated in newer scipy; use exact binomial
    result = stats.binomtest(wins, n, p0, alternative="greater")
    return float(result.pvalue)


# ── Walk-forward: rolling 12m train / 3m test ─────────────────────────────────
def walk_forward(df_fires: pd.DataFrame, horizon: str = "1h") -> pd.DataFrame:
    """
    Rolling walk-forward across full history.
    Train window: 12 months, Test window: 3 months.
    Returns DataFrame with columns: sid, window_start, window_end, n_test, wr_test, positive_edge
    """
    outcome_col = f"outcome_{horizon}"
    breakeven   = BREAKEVEN

    # Get date range
    df_fires = df_fires.copy()
    df_fires["dt"] = pd.to_datetime(df_fires["ts"], unit="s", utc=True)
    min_dt = df_fires["dt"].min()
    max_dt = df_fires["dt"].max()

    # Generate window start dates (step: 3 months)
    results = []
    cur = min_dt + pd.DateOffset(months=12)  # first test window starts after 12m train
    while cur + pd.DateOffset(months=3) <= max_dt:
        test_end = cur + pd.DateOffset(months=3)
        test_mask = (df_fires["dt"] >= cur) & (df_fires["dt"] < test_end)
        for sid, sub in df_fires[test_mask].groupby("id"):
            valid = sub[outcome_col].dropna()
            n = len(valid)
            wins = (valid == "WIN").sum()
            wr = wins / n if n > 0 else 0.0
            results.append({
                "id": sid,
                "window_start": cur.strftime("%Y-%m"),
                "window_end": test_end.strftime("%Y-%m"),
                "n_test": n,
                "wr_test": round(wr * 100, 2),
                "positive_edge": wr > breakeven,
            })
        cur += pd.DateOffset(months=3)

    return pd.DataFrame(results)


# ── Co-fire correlation matrix ─────────────────────────────────────────────────
def cofire_matrix(df_fires: pd.DataFrame) -> pd.DataFrame:
    """
    Build a co-fire correlation matrix across all strategies.
    Two strategies co-fire if they fire on the same TF bar (same timestamp within ±period).
    Since different TFs have different timestamps, we bucket by TF bar.
    """
    # For each fire, create a bucket: tf + bar_timestamp
    df = df_fires.copy()
    period_map = {"5m": 300, "15m": 900, "1h": 3600}
    df["bar_bucket"] = df.apply(
        lambda r: f"{r['tf']}_{(int(r['ts']) // period_map.get(r['tf'], 60)) * period_map.get(r['tf'], 60)}",
        axis=1
    )

    # Pivot: rows=buckets, cols=strategy, values=fired (0/1)
    df["fired"] = 1
    pivot = (df.groupby(["bar_bucket", "id"])["fired"]
               .max()
               .unstack(fill_value=0))

    # Keep only strategies with at least 10 fires
    pivot = pivot.loc[:, pivot.sum() >= 10]

    # Correlation matrix
    corr = pivot.corr()
    return corr


# ── Cluster assignment ─────────────────────────────────────────────────────────
def assign_clusters(corr: pd.DataFrame, threshold: float = 0.5) -> dict:
    """
    Simple greedy clustering: strategies with correlation >= threshold are in the same cluster.
    Returns {strategy_id: cluster_id}
    """
    strats = list(corr.columns)
    clusters = {}
    cluster_id = 0
    assigned = set()

    for s in strats:
        if s in assigned:
            continue
        # Find all strategies highly correlated with s
        if s in corr.columns:
            corr_row = corr[s]
            group = [t for t in strats if t not in assigned and corr_row.get(t, 0) >= threshold]
        else:
            group = [s]
        for t in group:
            clusters[t] = cluster_id
            assigned.add(t)
        cluster_id += 1

    return clusters


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("Loading backtest results...")
    df = pd.read_csv(DATA_DIR / "backtest_results.csv")
    print(f"  {len(df):,} fire rows")

    df_all  = pd.read_csv(DATA_DIR / "backtest_summary_alltime.csv")
    df_2024 = pd.read_csv(DATA_DIR / "backtest_summary_2024.csv")

    # ── BH-FDR across 71 strategies (use 2024 OOS data, 1h horizon) ───────────
    print("\nComputing BH-FDR (q=0.10, 1h horizon, 2024+ window)...")
    fdr_rows = []
    for _, row in df_2024.iterrows():
        n   = int(row["n_1h"])
        wr  = float(row["wr_1h"]) / 100
        wins = round(wr * n)
        pval = one_sided_p(wins, n, BREAKEVEN)
        fdr_rows.append({"id": row["id"], "n_oos": n, "wr_oos": wr*100, "p_value": pval})

    fdr_df = pd.DataFrame(fdr_rows)
    pvals  = fdr_df["p_value"].to_numpy()
    fdr_df["p_adjusted"] = bh_fdr(pvals, q=0.10)
    fdr_df["fdr_pass"]   = fdr_df["p_adjusted"] < 0.10

    print(f"  Strategies passing BH-FDR (q=0.10): {fdr_df['fdr_pass'].sum()}/71")
    print(f"  Expected false discoveries: {0.10 * fdr_df['fdr_pass'].sum():.1f}")

    # ── Walk-forward ──────────────────────────────────────────────────────────
    print("\nRunning walk-forward (12m train / 3m test, 1h horizon)...")
    wf = walk_forward(df, horizon="1h")
    wf.to_csv(DATA_DIR / "walk_forward.csv", index=False)
    print(f"  {len(wf):,} window-strategy rows saved")

    # Walk-forward summary per strategy
    wf_summary = (wf.groupby("id")
                    .agg(
                        n_windows=("positive_edge", "count"),
                        pos_windows=("positive_edge", "sum"),
                    )
                    .assign(pct_positive=lambda x: x["pos_windows"] / x["n_windows"] * 100)
                    .reset_index())
    print(f"  Strategies with >60% positive walk-forward windows: {(wf_summary['pct_positive'] > 60).sum()}")

    # ── Co-fire correlation ───────────────────────────────────────────────────
    print("\nBuilding co-fire correlation matrix...")
    corr = cofire_matrix(df)
    corr.to_csv(DATA_DIR / "cofire_matrix.csv")
    print(f"  Matrix shape: {corr.shape}")

    # ── Clusters ─────────────────────────────────────────────────────────────
    clusters = assign_clusters(corr, threshold=0.5)
    n_clusters = len(set(clusters.values()))
    print(f"  Clusters (corr >= 0.5): {n_clusters}")

    cluster_df = pd.DataFrame(list(clusters.items()), columns=["id", "cluster_id"])

    # ── Merge everything into backtest_stats.csv ──────────────────────────────
    stats_df = (df_all[["id","name","tf","direction","n_fired","wr_1h","wr_1h_ci_lo",
                          "wr_1h_ci_hi","edge_1h","edge_1h_ci_lo","fires_pw","max_loss_streak"]]
                .merge(df_2024[["id","n_fired","wr_1h","edge_1h","wr_5m","wr_15m","wr_4h"]]
                              .rename(columns={"n_fired":"n_oos","wr_1h":"wr_oos_1h",
                                               "edge_1h":"edge_oos_1h",
                                               "wr_5m":"wr_oos_5m",
                                               "wr_15m":"wr_oos_15m",
                                               "wr_4h":"wr_oos_4h"}),
                       on="id", how="left")
                .merge(fdr_df[["id","p_value","p_adjusted","fdr_pass"]], on="id", how="left")
                .merge(wf_summary[["id","n_windows","pos_windows","pct_positive"]], on="id", how="left")
                .merge(cluster_df, on="id", how="left"))

    # IS/OOS gap
    stats_df["is_oos_gap_1h"] = (stats_df["wr_1h"] - stats_df["wr_oos_1h"]).round(2)

    out = DATA_DIR / "backtest_stats.csv"
    stats_df.to_csv(out, index=False)
    print(f"\nSaved {len(stats_df)} rows -> {out}")

    # Print top and bottom
    print()
    print(f"{'ID':<6} {'TF':<5} {'N_oos':>6} {'WR_oos':>7} {'FDR':>5} {'WF%':>5} {'Cluster':>8}")
    print("-" * 50)
    for _, r in stats_df.sort_values("wr_oos_1h", ascending=False).iterrows():
        fdr_str = "PASS" if r.get("fdr_pass") else "FAIL"
        wf_pct  = f"{r['pct_positive']:.0f}%" if pd.notna(r.get("pct_positive")) else "—"
        n_oos   = int(r["n_oos"]) if pd.notna(r.get("n_oos")) else 0
        wr_oos  = f"{r['wr_oos_1h']:.1f}%" if pd.notna(r.get("wr_oos_1h")) else "—"
        print(f"{r['id']:<6} {r['tf']:<5} {n_oos:>6} {wr_oos:>7} {fdr_str:>5} {wf_pct:>5} {int(r['cluster_id']) if pd.notna(r.get('cluster_id')) else '?':>8}")

    print("\nSTATISTICS DONE.")


if __name__ == "__main__":
    main()
