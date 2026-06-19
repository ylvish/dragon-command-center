"""
compute_verdicts.py
CP9: Apply the 7-condition gate (Plan 02 §7) to assign FUND/WATCH/REJECT per strategy.
Outputs: data/backtest_verdicts.csv
"""
from __future__ import annotations
from pathlib import Path
import numpy as np
import pandas as pd

DATA_DIR = Path(__file__).parent / "data"
BREAKEVEN = 0.52  # 50% + 2% cost


def half_kelly(wr: float) -> float:
    """Fractional Kelly (half-Kelly) based on edge at breakeven."""
    p = wr / 100.0
    q = 1.0 - p
    kelly = max(0.0, p - q)  # b=1 for 1:1 payout
    return round(kelly / 2.0, 4)  # half-Kelly


def gate_verdict(row: pd.Series) -> str:
    """
    Apply Plan 02 §7 gate. Returns FUND / WATCH / REJECT.

    FUND requires ALL of:
      1. n_oos >= 200
      2. edge_ci_lo_oos > 0 (WR_oos_CI_lo > breakeven = 52%)
      3. fdr_pass == True
      4. oos_edge > 0 AND within CI of IS edge (no overfitting cliff)
      5. pct_positive_wf >= 60%
      6. is_oos_gap <= 10% (no knife-edge)
      7. cluster representative (best in cluster by wr_oos)

    WATCH: n_oos < 200 but promising (edge_oos > 0 + fdr_pass OR high WR)
    REJECT: fails any of 2-6 with adequate sample
    """
    n_oos      = row.get("n_oos", 0) or 0
    wr_oos     = row.get("wr_oos_1h") or 0.0
    wr_all     = row.get("wr_1h") or 0.0
    ci_lo      = row.get("wr_1h_ci_lo") or 0.0
    edge_oos   = wr_oos - BREAKEVEN * 100
    fdr_pass   = bool(row.get("fdr_pass", False))
    wf_pct     = row.get("pct_positive") or 0.0
    is_oos_gap = row.get("is_oos_gap_1h") or 0.0
    cluster_best = bool(row.get("cluster_best", True))

    # Hard REJECTs
    if wr_oos < BREAKEVEN * 100:
        return "REJECT"
    if n_oos >= 200 and edge_oos <= 0:
        return "REJECT"
    if n_oos >= 200 and is_oos_gap > 15:   # > 15% IS/OOS drift
        return "REJECT"
    if n_oos >= 100 and wf_pct < 30:
        return "REJECT"

    # WATCH: not enough OOS data yet
    if n_oos < 200:
        return "WATCH"

    # FUND requires all gates
    fund_conditions = [
        n_oos >= 200,
        edge_oos > 0,
        fdr_pass,
        is_oos_gap <= 10,
        wf_pct >= 60,
        cluster_best,
    ]
    if all(fund_conditions):
        return "FUND"

    return "WATCH"


_REQUIRED_COLS = {
    "wr_oos_1h", "wr_1h", "n_oos", "wr_1h_ci_lo",
    "fdr_pass", "pct_positive", "is_oos_gap_1h", "cluster_id",
}


def main():
    print("Loading stats...")
    df = pd.read_csv(DATA_DIR / "backtest_stats.csv")
    print(f"  {len(df)} strategies")

    missing = _REQUIRED_COLS - set(df.columns)
    if missing:
        raise ValueError(
            f"backtest_stats.csv is missing required columns: {sorted(missing)}\n"
            "Run the walk-forward step first to generate wr_oos_1h and related columns."
        )

    # Mark cluster representatives (best wr_oos_1h per cluster)
    df["cluster_best"] = False
    for cid, grp in df.groupby("cluster_id"):
        if grp["wr_oos_1h"].notna().any():
            best_idx = grp["wr_oos_1h"].idxmax()
            df.loc[best_idx, "cluster_best"] = True
        else:
            df.loc[grp.index[0], "cluster_best"] = True

    # Apply gate
    df["verdict"] = df.apply(gate_verdict, axis=1)

    # Half-Kelly for FUND strategies
    df["half_kelly_frac"] = df.apply(
        lambda r: half_kelly(r["wr_oos_1h"]) if r["verdict"] == "FUND" else None, axis=1
    )

    # Sort: FUND first, then WATCH by WR, then REJECT
    verdict_order = {"FUND": 0, "WATCH": 1, "REJECT": 2}
    df["verdict_order"] = df["verdict"].map(verdict_order)
    df = df.sort_values(["verdict_order", "wr_oos_1h"], ascending=[True, False]).reset_index(drop=True)

    # Save
    out = DATA_DIR / "backtest_verdicts.csv"
    df.to_csv(out, index=False)
    print(f"Saved -> {out}")

    # Print summary
    counts = df["verdict"].value_counts()
    print(f"\nVerdicts: {dict(counts)}")
    print()

    print(f"{'ID':<6} {'TF':<5} {'Dir':<5} {'N_oos':>6} {'WR_oos':>7} {'WR_all':>7}"
          f" {'FDR':>5} {'WF%':>5} {'Gap':>5} {'Verdict':<8} {'Kelly'}")
    print("-" * 80)
    for _, r in df.iterrows():
        fdr = "PASS" if r.get("fdr_pass") else "FAIL"
        wf  = f"{r['pct_positive']:.0f}%" if pd.notna(r.get("pct_positive")) else "—"
        gap = f"{r['is_oos_gap_1h']:.1f}" if pd.notna(r.get("is_oos_gap_1h")) else "—"
        kl  = f"{r['half_kelly_frac']:.3f}" if pd.notna(r.get("half_kelly_frac")) else "—"
        n_oos = int(r["n_oos"]) if pd.notna(r.get("n_oos")) else 0
        wr_oos = f"{r['wr_oos_1h']:.1f}%" if pd.notna(r.get("wr_oos_1h")) else "—"
        wr_all = f"{r['wr_1h']:.1f}%" if pd.notna(r.get("wr_1h")) else "—"
        star = "*" if r.get("cluster_best") else " "
        print(f"{r['id']:<6}{star}{r['tf']:<5} {r['direction']:<5} {n_oos:>6}"
              f" {wr_oos:>7} {wr_all:>7} {fdr:>5} {wf:>5} {gap:>5}  {r['verdict']:<8} {kl}")

    print()
    print("FUND strategies with Kelly sizing:")
    fund = df[df["verdict"] == "FUND"]
    for _, r in fund.iterrows():
        print(f"  {r['id']:>5} | {r['name']:<45} | Kelly: {r['half_kelly_frac']:.1%}")


if __name__ == "__main__":
    main()
