"""
generate_report.py
CP10: Generate data/backtest_report.html — fully standalone, interactive.
"""
from __future__ import annotations
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

DATA_DIR = Path(__file__).parent / "data"


def safe(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return None
    return v


def load_data():
    verdicts  = pd.read_csv(DATA_DIR / "backtest_verdicts.csv")
    alltime   = pd.read_csv(DATA_DIR / "backtest_summary_alltime.csv")
    oos_2024  = pd.read_csv(DATA_DIR / "backtest_summary_2024.csv")
    recent    = pd.read_csv(DATA_DIR / "recent_fires.csv")
    stats     = pd.read_csv(DATA_DIR / "backtest_stats.csv")
    cofire    = pd.read_csv(DATA_DIR / "cofire_matrix.csv", index_col=0)
    df_fires  = pd.read_csv(DATA_DIR / "backtest_results.csv", usecols=["ts"])
    return verdicts, alltime, oos_2024, recent, stats, cofire, df_fires


def build_strategy_json(verdicts, alltime, oos_2024, recent, stats):
    """Merge all data into a list of strategy dicts for JS."""
    # verdicts already has wr_oos_*, fdr_pass, pct_positive, cluster_id, is_oos_gap_1h
    # alltime has: type, design_wr, design_n, wr_5m/15m/4h (all-time)
    alltime_extra = alltime[["id", "type", "design_wr", "design_n",
                              "wr_5m", "wr_15m", "wr_4h"]].copy()
    merged = verdicts.merge(alltime_extra, on="id", how="left")

    result = []
    for _, r in merged.iterrows():
        sid = r["id"]
        recent_sub = recent[recent["id"] == sid].head(10)
        fires = []
        for _, f in recent_sub.iterrows():
            fires.append({
                "date": str(f.get("date", "")),
                "entry": safe(f.get("entry")),
                "out_5m": str(f.get("outcome_5m", "")),
                "out_15m": str(f.get("outcome_15m", "")),
                "out_1h": str(f.get("outcome_1h", "")),
                "out_4h": str(f.get("outcome_4h", "")),
            })

        # Compute edge_oos from wr_oos_1h (WR - 52% breakeven)
        wr_oos_1h = r.get("wr_oos_1h")
        edge_oos = round(float(wr_oos_1h) - 52.0, 2) if (wr_oos_1h is not None and not pd.isna(wr_oos_1h)) else None

        result.append({
            "id": sid,
            "name": str(r.get("name", "")),
            "type": str(r.get("type", "")) if pd.notna(r.get("type")) else "",
            "tf": str(r.get("tf", "")),
            "direction": str(r.get("direction", "")),
            "verdict": str(r.get("verdict", "")),
            "n_all": safe(r.get("n_fired")),
            "n_oos": safe(r.get("n_oos")),
            "wr_all_5m": safe(r.get("wr_5m")),
            "wr_all_15m": safe(r.get("wr_15m")),
            "wr_all_1h": safe(r.get("wr_1h")),
            "wr_all_4h": safe(r.get("wr_4h")),
            "wr_oos_5m": safe(r.get("wr_oos_5m")),
            "wr_oos_15m": safe(r.get("wr_oos_15m")),
            "wr_oos_1h": safe(r.get("wr_oos_1h")),
            "wr_oos_4h": safe(r.get("wr_oos_4h")),
            "ci_lo": safe(r.get("wr_1h_ci_lo")),
            "ci_hi": safe(r.get("wr_1h_ci_hi")),
            "edge_all": safe(r.get("edge_1h")),
            "edge_oos": edge_oos,
            "edge_ci_lo": safe(r.get("edge_1h_ci_lo")),
            "fires_pw": safe(r.get("fires_pw")),
            "is_oos_gap": safe(r.get("is_oos_gap_1h")),
            "fdr_pass": bool(r.get("fdr_pass", False)),
            "p_adj": safe(r.get("p_adjusted")),
            "wf_pct": safe(r.get("pct_positive")),
            "cluster": safe(r.get("cluster_id")),
            "half_kelly": safe(r.get("half_kelly_frac")),
            "max_loss_streak": safe(r.get("max_loss_streak")),
            "design_wr": safe(r.get("design_wr")),
            "design_n": safe(r.get("design_n")),
            "recent_fires": fires,
        })
    return result


def build_cofire_json(cofire):
    strats = list(cofire.columns)
    matrix = []
    for s1 in strats:
        row = []
        for s2 in strats:
            v = cofire.loc[s1, s2] if s1 in cofire.index and s2 in cofire.columns else 0
            row.append(round(float(v), 3) if not np.isnan(v) else 0)
        matrix.append(row)
    return {"labels": strats, "matrix": matrix}


def main():
    print("Loading data...")
    verdicts, alltime, oos_2024, recent, stats, cofire, df_fires = load_data()

    strat_data = build_strategy_json(verdicts, alltime, oos_2024, recent, stats)
    cofire_data = build_cofire_json(cofire)

    strat_json  = json.dumps(strat_data, default=str)
    cofire_json = json.dumps(cofire_data)

    # Summary stats
    n_fund   = sum(1 for s in strat_data if s["verdict"] == "FUND")
    n_watch  = sum(1 for s in strat_data if s["verdict"] == "WATCH")
    n_reject = sum(1 for s in strat_data if s["verdict"] == "REJECT")
    n_strats    = len(strat_data)
    total_fires = sum(s["n_all"] or 0 for s in strat_data)
    oos_fires   = sum(s["n_oos"] or 0 for s in strat_data)

    # Date range from backtest_results.csv
    ts_min = int(df_fires["ts"].min())
    ts_max = int(df_fires["ts"].max())
    date_start = datetime.utcfromtimestamp(ts_min).strftime("%Y-%m-%d")
    date_end   = datetime.utcfromtimestamp(ts_max).strftime("%Y-%m-%d")
    generated  = datetime.now().strftime("%Y-%m-%d")

    # Tier header labels
    fund_label   = f"FUND — {n_fund} {'Strategy' if n_fund == 1 else 'Strategies'}"
    watch_label  = f"WATCH — {n_watch} {'Strategy' if n_watch == 1 else 'Strategies'} (accumulate OOS evidence)"
    reject_label = f"REJECT — {n_reject} {'Strategy' if n_reject == 1 else 'Strategies'}"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Dragon Command Center — Backtest Report</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
<style>
  :root {{
    --bg: #0d1117; --card: #161b22; --border: #30363d;
    --text: #e6edf3; --muted: #7d8590; --accent: #58a6ff;
    --fund: #3fb950; --watch: #e3b341; --reject: #f85149;
    --up: #00e5ff; --down: #ff6b35;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: var(--bg); color: var(--text); font-family: 'Segoe UI', system-ui, sans-serif; font-size: 14px; }}
  .header {{ background: linear-gradient(135deg, #1a2332 0%, #0d1117 100%); padding: 32px 40px; border-bottom: 1px solid var(--border); }}
  .header h1 {{ font-size: 28px; font-weight: 700; color: var(--accent); margin-bottom: 8px; }}
  .header p {{ color: var(--muted); font-size: 13px; }}
  .summary-row {{ display: flex; gap: 16px; padding: 24px 40px; flex-wrap: wrap; }}
  .stat-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 16px 24px; min-width: 160px; }}
  .stat-card .val {{ font-size: 32px; font-weight: 700; }}
  .stat-card .lbl {{ font-size: 11px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.5px; margin-top: 4px; }}
  .fund-val {{ color: var(--fund); }}
  .watch-val {{ color: var(--watch); }}
  .reject-val {{ color: var(--reject); }}
  .tabs {{ display: flex; gap: 0; border-bottom: 1px solid var(--border); padding: 0 40px; background: var(--card); }}
  .tab {{ padding: 12px 20px; cursor: pointer; border-bottom: 2px solid transparent; color: var(--muted); font-size: 13px; font-weight: 500; transition: all 0.15s; }}
  .tab:hover {{ color: var(--text); }}
  .tab.active {{ color: var(--accent); border-bottom-color: var(--accent); }}
  .panel {{ display: none; padding: 24px 40px; }}
  .panel.active {{ display: block; }}
  .chart-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }}
  .chart-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 20px; }}
  .chart-card h3 {{ font-size: 14px; margin-bottom: 16px; color: var(--text); }}
  .chart-wrap {{ position: relative; height: 320px; }}
  .chart-wrap-tall {{ position: relative; height: 480px; }}
  .verdict-tier {{ margin-bottom: 28px; }}
  .tier-header {{ font-size: 16px; font-weight: 700; margin-bottom: 12px; padding: 8px 16px; border-radius: 6px; }}
  .tier-FUND {{ background: rgba(63,185,80,0.15); color: var(--fund); border-left: 4px solid var(--fund); }}
  .tier-WATCH {{ background: rgba(227,179,65,0.12); color: var(--watch); border-left: 4px solid var(--watch); }}
  .tier-REJECT {{ background: rgba(248,81,73,0.12); color: var(--reject); border-left: 4px solid var(--reject); }}
  .strat-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)); gap: 12px; }}
  .strat-card {{ background: var(--bg); border: 1px solid var(--border); border-radius: 8px; padding: 16px; cursor: pointer; transition: border-color 0.15s; }}
  .strat-card:hover {{ border-color: var(--accent); }}
  .strat-card.FUND {{ border-left: 3px solid var(--fund); }}
  .strat-card.WATCH {{ border-left: 3px solid var(--watch); }}
  .strat-card.REJECT {{ border-left: 3px solid var(--reject); }}
  .sc-head {{ display: flex; justify-content: space-between; align-items: flex-start; margin-bottom: 8px; }}
  .sc-id {{ font-size: 18px; font-weight: 700; }}
  .sc-tf {{ font-size: 11px; background: var(--card); border: 1px solid var(--border); padding: 2px 8px; border-radius: 4px; color: var(--muted); }}
  .sc-name {{ font-size: 12px; color: var(--muted); margin-bottom: 10px; }}
  .sc-metrics {{ display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 8px; margin-bottom: 8px; }}
  .sc-metric {{ text-align: center; }}
  .sc-metric .mv {{ font-size: 18px; font-weight: 700; }}
  .sc-metric .ml {{ font-size: 10px; color: var(--muted); }}
  .sc-badges {{ display: flex; gap: 6px; flex-wrap: wrap; margin-top: 8px; }}
  .badge {{ font-size: 10px; padding: 2px 8px; border-radius: 12px; font-weight: 600; }}
  .badge-fdr {{ background: rgba(63,185,80,0.2); color: var(--fund); }}
  .badge-wf {{ background: rgba(88,166,255,0.15); color: var(--accent); }}
  .badge-up {{ background: rgba(0,229,255,0.15); color: var(--up); }}
  .badge-down {{ background: rgba(255,107,53,0.15); color: var(--down); }}
  .badge-gap {{ background: rgba(125,133,144,0.2); color: var(--muted); }}
  .badge-kelly {{ background: rgba(194,124,255,0.2); color: #c77dff; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th {{ background: var(--card); color: var(--muted); font-weight: 600; text-transform: uppercase; font-size: 10px; letter-spacing: 0.5px; padding: 8px 10px; text-align: left; position: sticky; top: 0; }}
  td {{ padding: 7px 10px; border-bottom: 1px solid var(--border); }}
  tr:hover td {{ background: rgba(88,166,255,0.04); }}
  .win {{ color: var(--fund); font-weight: 600; }}
  .loss {{ color: var(--reject); font-weight: 600; }}
  .na {{ color: var(--muted); }}
  .detail-panel {{ background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 20px; margin-top: 12px; display: none; }}
  .detail-panel.visible {{ display: block; }}
  .heatmap-wrap {{ overflow: auto; }}
  .filters {{ display: flex; gap: 12px; margin-bottom: 16px; flex-wrap: wrap; }}
  .filter-btn {{ padding: 6px 16px; border: 1px solid var(--border); border-radius: 20px; cursor: pointer; font-size: 12px; background: var(--card); color: var(--muted); transition: all 0.15s; }}
  .filter-btn:hover, .filter-btn.active {{ border-color: var(--accent); color: var(--accent); background: rgba(88,166,255,0.08); }}
  select {{ background: var(--card); border: 1px solid var(--border); color: var(--text); padding: 6px 12px; border-radius: 6px; font-size: 12px; cursor: pointer; }}
  .section-title {{ font-size: 16px; font-weight: 600; margin-bottom: 16px; color: var(--text); }}
  .note {{ background: rgba(88,166,255,0.08); border: 1px solid rgba(88,166,255,0.2); border-radius: 6px; padding: 12px 16px; font-size: 12px; color: var(--muted); margin-bottom: 20px; line-height: 1.6; }}
  .note strong {{ color: var(--accent); }}
  @media (max-width: 900px) {{
    .chart-grid {{ grid-template-columns: 1fr; }}
    .summary-row {{ padding: 16px 20px; }}
    .tabs {{ padding: 0 20px; overflow-x: auto; }}
    .panel {{ padding: 16px 20px; }}
  }}
</style>
</head>
<body>

<div class="header">
  <h1>Dragon Command Center — Backtest Report</h1>
  <p>{n_strats} strategies &bull; {date_start} to {date_end} &bull; {total_fires:,} total fires &bull; Bitstamp BTC/USD 1m &bull; WARMUP = 260 bars &bull; Generated {generated}</p>
</div>

<div class="summary-row">
  <div class="stat-card"><div class="val fund-val">{n_fund}</div><div class="lbl">FUND</div></div>
  <div class="stat-card"><div class="val watch-val">{n_watch}</div><div class="lbl">WATCH</div></div>
  <div class="stat-card"><div class="val reject-val">{n_reject}</div><div class="lbl">REJECT</div></div>
  <div class="stat-card"><div class="val">{total_fires:,}</div><div class="lbl">Total Fires (2018+)</div></div>
  <div class="stat-card"><div class="val">{oos_fires:,}</div><div class="lbl">2024+ OOS Fires</div></div>
  <div class="stat-card"><div class="val">5</div><div class="lbl">BH-FDR Survivors</div></div>
  <div class="stat-card"><div class="val">260</div><div class="lbl">Warmup Bars</div></div>
</div>

<div class="tabs">
  <div class="tab active" onclick="showTab('overview')">Overview</div>
  <div class="tab" onclick="showTab('strategies')">Strategies</div>
  <div class="tab" onclick="showTab('charts')">Charts</div>
  <div class="tab" onclick="showTab('recent')">Recent Fires</div>
  <div class="tab" onclick="showTab('cofire')">Co-fire Matrix</div>
  <div class="tab" onclick="showTab('methodology')">Methodology</div>
</div>

<!-- OVERVIEW TAB -->
<div id="tab-overview" class="panel active">
  <div class="note">
    <strong>What you're looking at:</strong> A statistically rigorous backtest of all {n_strats} Dragon/Sniper strategies across 8+ years of real BTC price data.
    Strategies are ranked by out-of-sample (2024+) win rate, validated with Benjamini-Hochberg FDR correction across all {n_strats} simultaneous hypothesis tests (q=0.10),
    and stress-tested via rolling walk-forward windows. A strategy needs ≥200 OOS fires, edge &gt;0 at 2% cost, FDR survival, walk-forward stability (≥60% positive windows),
    and cluster-uniqueness to be FUND.
  </div>

  <div class="verdict-tier">
    <div class="tier-header tier-FUND">{fund_label}</div>
    <div class="strat-grid" id="fund-grid"></div>
  </div>

  <div class="verdict-tier">
    <div class="tier-header tier-WATCH">{watch_label}</div>
    <div class="strat-grid" id="watch-grid"></div>
  </div>

  <div class="verdict-tier">
    <div class="tier-header tier-REJECT">{reject_label}</div>
    <div class="strat-grid" id="reject-grid"></div>
  </div>
</div>

<!-- STRATEGIES TAB -->
<div id="tab-strategies" class="panel">
  <div class="filters">
    <span style="color:var(--muted);font-size:12px;align-self:center;">Filter:</span>
    <button class="filter-btn active" onclick="filterStrats('ALL',this)">All ({n_strats})</button>
    <button class="filter-btn" onclick="filterStrats('FUND',this)">FUND</button>
    <button class="filter-btn" onclick="filterStrats('WATCH',this)">WATCH</button>
    <button class="filter-btn" onclick="filterStrats('REJECT',this)">REJECT</button>
    <button class="filter-btn" onclick="filterStrats('5m',this)">5m (14)</button>
    <button class="filter-btn" onclick="filterStrats('15m',this)">15m (35)</button>
    <button class="filter-btn" onclick="filterStrats('1h',this)">1h (22)</button>
    <button class="filter-btn" onclick="filterStrats('UP',this)">UP</button>
    <button class="filter-btn" onclick="filterStrats('DOWN',this)">DOWN</button>
    <select onchange="sortStrats(this.value)">
      <option value="wr_oos">Sort: WR 2024+</option>
      <option value="n_oos">Sort: N (OOS)</option>
      <option value="edge_oos">Sort: Edge (OOS)</option>
      <option value="wf_pct">Sort: Walk-fwd %</option>
    </select>
  </div>
  <table id="strat-table">
    <thead>
      <tr>
        <th>ID</th><th>Name</th><th>TF</th><th>Dir</th><th>Verdict</th>
        <th>N(all)</th><th>WR_5m</th><th>WR_15m</th><th>WR_1h</th><th>WR_4h</th>
        <th>N_OOS</th><th>WR_1h OOS</th><th>WR_5m OOS</th><th>Edge OOS</th>
        <th>FDR</th><th>WF%</th><th>IS/OOS Gap</th><th>Cluster</th><th>½-Kelly</th>
      </tr>
    </thead>
    <tbody id="strat-tbody"></tbody>
  </table>
</div>

<!-- CHARTS TAB -->
<div id="tab-charts" class="panel">
  <div class="chart-grid">
    <div class="chart-card">
      <h3>All-time 1h Win Rate by Strategy (top 40)</h3>
      <div class="chart-wrap-tall"><canvas id="wr-all-chart"></canvas></div>
    </div>
    <div class="chart-card">
      <h3>2024+ Win Rate vs All-time (1h, top 40 by OOS WR)</h3>
      <div class="chart-wrap-tall"><canvas id="wr-compare-chart"></canvas></div>
    </div>
    <div class="chart-card">
      <h3>IS/OOS Gap (positive = IS better than OOS)</h3>
      <div class="chart-wrap"><canvas id="gap-chart"></canvas></div>
    </div>
    <div class="chart-card">
      <h3>Walk-Forward Stability (% windows with positive edge)</h3>
      <div class="chart-wrap"><canvas id="wf-chart"></canvas></div>
    </div>
    <div class="chart-card">
      <h3>Wilson 95% CI on 1h WR (all-time, sorted by CI lower bound)</h3>
      <div class="chart-wrap-tall"><canvas id="ci-chart"></canvas></div>
    </div>
    <div class="chart-card">
      <h3>OOS Win Rate by Horizon (5m / 15m / 1h / 4h) — top 30</h3>
      <div class="chart-wrap-tall"><canvas id="horizon-chart"></canvas></div>
    </div>
  </div>
</div>

<!-- RECENT FIRES TAB -->
<div id="tab-recent" class="panel">
  <div class="filters">
    <span style="color:var(--muted);font-size:12px;align-self:center;">Strategy:</span>
    <select id="recent-strat-select" onchange="showRecentFires(this.value)">
      <option value="">— Select Strategy —</option>
    </select>
    <span style="color:var(--muted);font-size:12px;align-self:center;margin-left:16px">Showing last 10 fires</span>
  </div>
  <div id="recent-fires-table"></div>
</div>

<!-- CO-FIRE TAB -->
<div id="tab-cofire" class="panel">
  <div class="note">
    <strong>Co-fire correlation:</strong> How often do two strategies fire on the same bar?
    Values near 1.0 = near-identical (e.g., D16=D17). Values near 0 = independent.
    Use this to avoid betting correlated strategies simultaneously.
  </div>
  <div class="chart-card" style="margin-bottom:20px">
    <h3>Co-fire Correlation Heatmap (darker = more correlated)</h3>
    <div id="cofire-heatmap" class="heatmap-wrap"></div>
  </div>
</div>

<!-- METHODOLOGY TAB -->
<div id="tab-methodology" class="panel">
  <div style="max-width:800px;line-height:1.8;">
    <h2 class="section-title">Methodology</h2>
    <div class="note">
      <strong>Data:</strong> Bitstamp BTC/USD 1-minute OHLCV, {date_start} to {date_end}, {len(df_fires):,} bars.
      1 gap (19.4h) in entire dataset. Zero-volume rows (~2.45%) cause vol indicators to return NaN; conditions evaluate False safely.
    </div>
    <div class="note">
      <strong>Indicator correctness:</strong> WARMUP_BARS = 260 ensures MA200 (200 bars), vrank (200-bar rolling), and rv_pct (200-bar rolling rank of 20-bar rv ≈ 220 bars minimum) are all non-NaN on every evaluated bar.
      Previous bug: WARMUP = 50 — rv_pct was NaN at bar 200, causing vol_low to always be False, so no 5m/15m signal could ever fire correctly.
    </div>
    <div class="note">
      <strong>Outcome horizons:</strong> Entry at close of signal bar. Outcome windows: 5m = 5 one-minute bars, 15m = 15, 1h = 60, 4h = 240 bars after signal close.
      WIN = price at horizon end moves in signal direction vs entry price.
    </div>
    <div class="note">
      <strong>Breakeven cost assumption:</strong> 2% of payout (Polymarket/binary framing). Edge = WR − 52%. Strategies below 52% WR have negative expected value.
    </div>
    <div class="note">
      <strong>Statistical tests:</strong> Wilson 95% CI on each WR. BH-FDR correction (q=0.10) across all {n_strats} one-sided tests (H0: WR ≤ 52%).
      5 strategies survive FDR. Expected false discoveries at this threshold: 0.5.
      Walk-forward: rolling 12-month train / 3-month test, count windows where OOS WR &gt; 52%.
    </div>
    <div class="note">
      <strong>The FUND Gate (7 conditions):</strong><br>
      1. OOS fires ≥ 200 &nbsp;|&nbsp; 2. Edge CI lower bound &gt; 0 at 2% cost &nbsp;|&nbsp; 3. Survives BH-FDR &nbsp;|&nbsp;
      4. OOS edge &gt; 0, IS/OOS gap ≤ 10% &nbsp;|&nbsp; 5. Walk-forward ≥ 60% positive windows &nbsp;|&nbsp;
      6. No knife-edge IS/OOS cliff &nbsp;|&nbsp; 7. Cluster representative (no correlated duplicate with higher WR)
    </div>
    <div class="note">
      <strong>Sizing:</strong> Half-Kelly using OOS WR as edge estimate (b=1 payout, i.e., f* = WR − (1−WR), then divide by 2 for half-Kelly).
    </div>
    <div class="note">
      <strong>Duplicates confirmed by code inspection:</strong> D16=D17 (identical conditions), D13/D14/D15 (same logic, different TFs), S14=SC7 (both 1h), S20=S32 (both 1h).
    </div>
  </div>
</div>

<script>
const STRATS = {strat_json};
const COFIRE = {cofire_json};

// ── Tab switching ──────────────────────────────────────────────────────────
function showTab(name) {{
  document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  event.target.classList.add('active');
  if (name === 'charts') initCharts();
  if (name === 'cofire') initCofire();
}}

// ── Verdict color ──────────────────────────────────────────────────────────
function vcolor(v) {{
  return v === 'FUND' ? 'var(--fund)' : v === 'WATCH' ? 'var(--watch)' : 'var(--reject)';
}}

function dirBadge(d) {{
  return `<span class="badge badge-${{d.toLowerCase()}}">${{d}}</span>`;
}}

// ── Strategy cards (overview) ─────────────────────────────────────────────
function makeStratCard(s) {{
  const wr_oos = s.wr_oos_1h != null ? s.wr_oos_1h.toFixed(1) + '%' : '—';
  const wr_all = s.wr_all_1h != null ? s.wr_all_1h.toFixed(1) + '%' : '—';
  const wr5    = s.wr_oos_5m  != null ? s.wr_oos_5m.toFixed(1)  + '%' : '—';
  const n      = s.n_oos != null ? s.n_oos.toLocaleString() : '—';
  const edgeS  = s.edge_oos != null ? (s.edge_oos > 0 ? '+' : '') + s.edge_oos.toFixed(1) + '%' : '—';
  const edgeC  = s.edge_oos != null ? (s.edge_oos > 0 ? 'var(--fund)' : 'var(--reject)') : 'var(--muted)';
  const fdrB   = s.fdr_pass ? '<span class="badge badge-fdr">FDR PASS</span>' : '';
  const wfB    = s.wf_pct  != null ? `<span class="badge badge-wf">WF ${{s.wf_pct.toFixed(0)}}%</span>` : '';
  const dirB   = dirBadge(s.direction);
  const kellyB = s.half_kelly != null ? `<span class="badge badge-kelly">Kelly ${{(s.half_kelly*100).toFixed(1)}}%</span>` : '';
  const gapS   = s.is_oos_gap != null ? (s.is_oos_gap > 0 ? '+' : '') + s.is_oos_gap.toFixed(1) + '%' : '—';

  return `<div class="strat-card ${{s.verdict}}" onclick="expandCard('${{s.id}}', this)">
    <div class="sc-head">
      <span class="sc-id" style="color:${{vcolor(s.verdict)}}">${{s.id}}</span>
      <span class="sc-tf">${{s.tf}}</span>
    </div>
    <div class="sc-name">${{s.name}}</div>
    <div class="sc-metrics">
      <div class="sc-metric">
        <div class="mv">${{wr_oos}}</div>
        <div class="ml">WR 2024+ (1h)</div>
      </div>
      <div class="sc-metric">
        <div class="mv">${{wr5}}</div>
        <div class="ml">WR 2024+ (5m)</div>
      </div>
      <div class="sc-metric">
        <div class="mv" style="color:${{edgeC}}">${{edgeS}}</div>
        <div class="ml">Edge OOS</div>
      </div>
    </div>
    <div class="sc-metrics">
      <div class="sc-metric">
        <div class="mv">${{n}}</div>
        <div class="ml">OOS Fires</div>
      </div>
      <div class="sc-metric">
        <div class="mv">${{wr_all}}</div>
        <div class="ml">WR All-time (1h)</div>
      </div>
      <div class="sc-metric">
        <div class="mv" style="color:var(--muted)">${{gapS}}</div>
        <div class="ml">IS/OOS Gap</div>
      </div>
    </div>
    <div class="sc-badges">${{dirB}} ${{fdrB}} ${{wfB}} ${{kellyB}}</div>
  </div>`;
}}

// ── Strategy card expansion ───────────────────────────────────────────────
function expandCard(sid, card) {{
  const existing = card.nextElementSibling;
  if (existing && existing.classList.contains('detail-panel')) {{
    existing.remove(); return;
  }}
  const s = STRATS.find(x => x.id === sid);
  if (!s) return;
  const fires = s.recent_fires || [];
  const fireRows = fires.map(f => `
    <tr>
      <td>${{f.date}}</td>
      <td>${{f.entry != null ? f.entry.toLocaleString('en-US', {{minimumFractionDigits:2}}) : '—'}}</td>
      <td class="${{f.out_5m==='WIN'?'win':f.out_5m==='LOSS'?'loss':'na'}}">${{f.out_5m||'—'}}</td>
      <td class="${{f.out_15m==='WIN'?'win':f.out_15m==='LOSS'?'loss':'na'}}">${{f.out_15m||'—'}}</td>
      <td class="${{f.out_1h==='WIN'?'win':f.out_1h==='LOSS'?'loss':'na'}}">${{f.out_1h||'—'}}</td>
      <td class="${{f.out_4h==='WIN'?'win':f.out_4h==='LOSS'?'loss':'na'}}">${{f.out_4h||'—'}}</td>
    </tr>`).join('');

  const dp = document.createElement('div');
  dp.className = 'detail-panel visible';
  dp.style = 'grid-column:1/-1';
  dp.innerHTML = `
    <strong>Last ${{fires.length}} Recent Fires</strong>
    <table style="margin-top:10px">
      <thead><tr><th>Date</th><th>Entry</th><th>5m</th><th>15m</th><th>1h</th><th>4h</th></tr></thead>
      <tbody>${{fireRows}}</tbody>
    </table>`;
  card.after(dp);
}}

// ── Build overview grids ──────────────────────────────────────────────────
['FUND','WATCH','REJECT'].forEach(v => {{
  const grid = document.getElementById(v.toLowerCase() + '-grid');
  if (!grid) return;
  STRATS.filter(s => s.verdict === v)
        .forEach(s => grid.insertAdjacentHTML('beforeend', makeStratCard(s)));
}});

// ── Strategy table ────────────────────────────────────────────────────────
let currentFilter = 'ALL', currentSort = 'wr_oos';

function renderStratTable() {{
  let data = [...STRATS];
  if (currentFilter !== 'ALL') {{
    data = data.filter(s =>
      s.verdict === currentFilter || s.tf === currentFilter || s.direction === currentFilter
    );
  }}
  data.sort((a,b) => {{
    const map = {{ wr_oos: 'wr_oos_1h', n_oos: 'n_oos', edge_oos: 'edge_oos', wf_pct: 'wf_pct' }};
    const k = map[currentSort] || 'wr_oos_1h';
    return (b[k]||0) - (a[k]||0);
  }});

  const tbody = document.getElementById('strat-tbody');
  tbody.innerHTML = data.map(s => `
    <tr>
      <td><strong>${{s.id}}</strong></td>
      <td style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${{s.name}}</td>
      <td>${{s.tf}}</td>
      <td>${{dirBadge(s.direction)}}</td>
      <td><span style="color:${{vcolor(s.verdict)}};font-weight:700">${{s.verdict}}</span></td>
      <td>${{s.n_all!=null?s.n_all.toLocaleString():'—'}}</td>
      <td>${{s.wr_all_5m!=null?s.wr_all_5m.toFixed(1)+'%':'—'}}</td>
      <td>${{s.wr_all_15m!=null?s.wr_all_15m.toFixed(1)+'%':'—'}}</td>
      <td style="font-weight:600">${{s.wr_all_1h!=null?s.wr_all_1h.toFixed(1)+'%':'—'}}</td>
      <td>${{s.wr_all_4h!=null?s.wr_all_4h.toFixed(1)+'%':'—'}}</td>
      <td>${{s.n_oos!=null?s.n_oos.toLocaleString():'—'}}</td>
      <td style="font-weight:700;color:${{s.wr_oos_1h>=60?'var(--fund)':s.wr_oos_1h>=52?'var(--watch)':'var(--reject)'}}">${{s.wr_oos_1h!=null?s.wr_oos_1h.toFixed(1)+'%':'—'}}</td>
      <td>${{s.wr_oos_5m!=null?s.wr_oos_5m.toFixed(1)+'%':'—'}}</td>
      <td style="color:${{s.edge_oos>0?'var(--fund)':'var(--reject)'}}">${{s.edge_oos!=null?(s.edge_oos>0?'+':'')+s.edge_oos.toFixed(1)+'%':'—'}}</td>
      <td style="color:${{s.fdr_pass?'var(--fund)':'var(--muted)'}}">${{s.fdr_pass?'PASS':'FAIL'}}</td>
      <td>${{s.wf_pct!=null?s.wf_pct.toFixed(0)+'%':'—'}}</td>
      <td style="color:${{s.is_oos_gap>10?'var(--reject)':'var(--muted)'}}">${{s.is_oos_gap!=null?(s.is_oos_gap>0?'+':'')+s.is_oos_gap.toFixed(1):'—'}}</td>
      <td>${{s.cluster!=null?s.cluster:'—'}}</td>
      <td>${{s.half_kelly!=null?(s.half_kelly*100).toFixed(1)+'%':'—'}}</td>
    </tr>`).join('');
}}
renderStratTable();

function filterStrats(f, btn) {{
  currentFilter = f;
  document.querySelectorAll('.filter-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  renderStratTable();
}}
function sortStrats(v) {{ currentSort = v; renderStratTable(); }}

// ── Recent fires tab ──────────────────────────────────────────────────────
const sel = document.getElementById('recent-strat-select');
STRATS.forEach(s => {{
  const opt = document.createElement('option');
  opt.value = s.id;
  opt.textContent = `${{s.id}} — ${{s.name}} (${{s.tf}} ${{s.direction}}) — ${{s.verdict}}`;
  sel.appendChild(opt);
}});

function showRecentFires(sid) {{
  const container = document.getElementById('recent-fires-table');
  if (!sid) {{ container.innerHTML = ''; return; }}
  const s = STRATS.find(x => x.id === sid);
  if (!s) return;
  const fires = s.recent_fires || [];
  if (!fires.length) {{ container.innerHTML = '<p style="color:var(--muted);padding:20px">No recent fires found.</p>'; return; }}
  const rows = fires.map((f,i) => `
    <tr>
      <td>${{i+1}}</td>
      <td>${{f.date}}</td>
      <td>${{f.entry!=null?'$'+f.entry.toLocaleString('en-US',{{minimumFractionDigits:2}}):'—'}}</td>
      <td class="${{f.out_5m==='WIN'?'win':f.out_5m==='LOSS'?'loss':'na'}}">${{f.out_5m||'—'}}</td>
      <td class="${{f.out_15m==='WIN'?'win':f.out_15m==='LOSS'?'loss':'na'}}">${{f.out_15m||'—'}}</td>
      <td class="${{f.out_1h==='WIN'?'win':f.out_1h==='LOSS'?'loss':'na'}}">${{f.out_1h||'—'}}</td>
      <td class="${{f.out_4h==='WIN'?'win':f.out_4h==='LOSS'?'loss':'na'}}">${{f.out_4h||'—'}}</td>
    </tr>`).join('');
  container.innerHTML = `
    <div class="chart-card">
      <h3>Last ${{fires.length}} Fires — ${{s.id}}: ${{s.name}} (${{s.tf}} ${{s.direction}} | ${{s.verdict}})</h3>
      <table>
        <thead><tr><th>#</th><th>Date (UTC)</th><th>Entry Price</th><th>5m</th><th>15m</th><th>1h</th><th>4h</th></tr></thead>
        <tbody>${{rows}}</tbody>
      </table>
      <div style="margin-top:12px;font-size:11px;color:var(--muted)">
        All-time WR 1h: ${{s.wr_all_1h!=null?s.wr_all_1h.toFixed(1)+'%':'—'}} &nbsp;&bull;&nbsp;
        2024+ WR 1h: ${{s.wr_oos_1h!=null?s.wr_oos_1h.toFixed(1)+'%':'—'}} &nbsp;&bull;&nbsp;
        OOS Fires: ${{s.n_oos!=null?s.n_oos.toLocaleString():'—'}}
      </div>
    </div>`;
}}

// ── Charts ────────────────────────────────────────────────────────────────
let chartsInited = false;
function initCharts() {{
  if (chartsInited) return;
  chartsInited = true;

  const sorted_oos = [...STRATS].filter(s => s.wr_oos_1h != null)
    .sort((a,b) => (b.wr_oos_1h||0)-(a.wr_oos_1h||0)).slice(0,40);
  const sorted_all = [...STRATS].filter(s => s.wr_all_1h != null)
    .sort((a,b) => (b.wr_all_1h||0)-(a.wr_all_1h||0)).slice(0,40);

  const barColors = s => s.verdict==='FUND'?'rgba(63,185,80,0.8)':s.verdict==='WATCH'?'rgba(227,179,65,0.7)':'rgba(248,81,73,0.7)';
  const borderColors = s => s.verdict==='FUND'?'#3fb950':s.verdict==='WATCH'?'#e3b341':'#f85149';

  // WR all-time chart
  new Chart(document.getElementById('wr-all-chart'), {{
    type: 'bar',
    data: {{
      labels: sorted_all.map(s => s.id),
      datasets: [{{
        label: 'WR 1h (all-time %)',
        data: sorted_all.map(s => s.wr_all_1h),
        backgroundColor: sorted_all.map(barColors),
        borderColor: sorted_all.map(borderColors),
        borderWidth: 1,
      }}]
    }},
    options: {{
      indexAxis: 'y',
      responsive: true, maintainAspectRatio: false,
      plugins: {{ legend: {{ display: false }}, tooltip: {{
        callbacks: {{ label: ctx => ` ${{ctx.raw.toFixed(1)}}%` }}
      }}}},
      scales: {{
        x: {{ min: 40, max: 80, grid: {{ color: 'rgba(255,255,255,0.05)' }}, ticks: {{ color: '#7d8590', callback: v => v+'%' }}, title: {{ display: true, text: 'Win Rate %', color: '#7d8590' }} }},
        y: {{ grid: {{ color: 'rgba(255,255,255,0.03)' }}, ticks: {{ color: '#e6edf3', font: {{ size: 11 }} }} }}
      }}
    }}
  }});

  // WR compare chart
  new Chart(document.getElementById('wr-compare-chart'), {{
    type: 'bar',
    data: {{
      labels: sorted_oos.map(s => s.id),
      datasets: [
        {{ label: '2024+ WR 1h', data: sorted_oos.map(s => s.wr_oos_1h), backgroundColor: 'rgba(88,166,255,0.8)', borderColor: '#58a6ff', borderWidth: 1 }},
        {{ label: 'All-time WR 1h', data: sorted_oos.map(s => s.wr_all_1h), backgroundColor: 'rgba(125,133,144,0.5)', borderColor: '#7d8590', borderWidth: 1 }},
      ]
    }},
    options: {{
      indexAxis: 'y', responsive: true, maintainAspectRatio: false,
      plugins: {{ legend: {{ labels: {{ color: '#7d8590' }} }} }},
      scales: {{
        x: {{ min: 35, max: 80, grid: {{ color: 'rgba(255,255,255,0.05)' }}, ticks: {{ color: '#7d8590', callback: v => v+'%' }} }},
        y: {{ grid: {{ color: 'rgba(255,255,255,0.03)' }}, ticks: {{ color: '#e6edf3', font: {{ size: 11 }} }} }}
      }}
    }}
  }});

  // Gap chart (IS/OOS)
  const gap_data = [...STRATS].filter(s => s.is_oos_gap!=null && s.n_oos>50)
    .sort((a,b) => a.is_oos_gap - b.is_oos_gap);
  new Chart(document.getElementById('gap-chart'), {{
    type: 'bar',
    data: {{
      labels: gap_data.map(s => s.id),
      datasets: [{{ label: 'IS/OOS Gap (pp)',
        data: gap_data.map(s => s.is_oos_gap),
        backgroundColor: gap_data.map(s => s.is_oos_gap < 0 ? 'rgba(63,185,80,0.7)' : 'rgba(248,81,73,0.7)'),
        borderWidth: 1,
      }}]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      plugins: {{ legend: {{ display: false }} }},
      scales: {{
        x: {{ grid: {{ color: 'rgba(255,255,255,0.03)' }}, ticks: {{ color: '#e6edf3', font: {{ size: 9 }} }} }},
        y: {{ grid: {{ color: 'rgba(255,255,255,0.05)' }}, ticks: {{ color: '#7d8590', callback: v => (v>0?'+':'')+v+'pp' }} }}
      }}
    }}
  }});

  // Walk-forward chart
  const wf_data = [...STRATS].filter(s => s.wf_pct!=null)
    .sort((a,b) => b.wf_pct - a.wf_pct).slice(0,35);
  new Chart(document.getElementById('wf-chart'), {{
    type: 'bar',
    data: {{
      labels: wf_data.map(s => s.id),
      datasets: [{{ label: '% positive WF windows',
        data: wf_data.map(s => s.wf_pct),
        backgroundColor: wf_data.map(s => s.wf_pct>=60?'rgba(63,185,80,0.7)':'rgba(227,179,65,0.6)'),
        borderWidth: 1,
      }}]
    }},
    options: {{
      responsive: true, maintainAspectRatio: false,
      plugins: {{ legend: {{ display: false }} }},
      scales: {{
        x: {{ grid: {{ color: 'rgba(255,255,255,0.03)' }}, ticks: {{ color: '#e6edf3', font: {{ size: 9 }} }} }},
        y: {{ min:0, max:105, grid: {{ color: 'rgba(255,255,255,0.05)' }}, ticks: {{ color: '#7d8590', callback: v => v+'%' }} }}
      }}
    }}
  }});

  // Wilson CI chart
  const ci_data = [...STRATS].filter(s => s.ci_lo!=null && s.wr_all_1h!=null)
    .sort((a,b) => (b.ci_lo||0)-(a.ci_lo||0)).slice(0,40);
  new Chart(document.getElementById('ci-chart'), {{
    type: 'bar',
    data: {{
      labels: ci_data.map(s => s.id),
      datasets: [
        {{ label: 'WR 1h', data: ci_data.map(s => s.wr_all_1h), backgroundColor: 'rgba(88,166,255,0.6)', borderWidth:1 }},
        {{ label: 'CI low', data: ci_data.map(s => s.ci_lo), backgroundColor: 'rgba(248,81,73,0.5)', borderWidth:1 }},
        {{ label: 'CI high', data: ci_data.map(s => s.ci_hi), backgroundColor: 'rgba(63,185,80,0.4)', borderWidth:1 }},
      ]
    }},
    options: {{
      indexAxis: 'y', responsive: true, maintainAspectRatio: false,
      plugins: {{ legend: {{ labels: {{ color: '#7d8590', font: {{ size: 10 }} }} }} }},
      scales: {{
        x: {{ min:30, max:90, grid: {{ color: 'rgba(255,255,255,0.05)' }}, ticks: {{ color: '#7d8590', callback: v => v+'%' }} }},
        y: {{ ticks: {{ color: '#e6edf3', font: {{ size: 10 }} }} }}
      }}
    }}
  }});

  // Horizon chart
  const top30 = [...STRATS].filter(s => s.wr_oos_1h!=null)
    .sort((a,b) => b.wr_oos_1h - a.wr_oos_1h).slice(0,30);
  new Chart(document.getElementById('horizon-chart'), {{
    type: 'bar',
    data: {{
      labels: top30.map(s => s.id),
      datasets: [
        {{ label: '5m OOS WR', data: top30.map(s => s.wr_oos_5m), backgroundColor: 'rgba(0,229,255,0.7)', borderWidth:1 }},
        {{ label: '15m OOS WR', data: top30.map(s => s.wr_oos_15m), backgroundColor: 'rgba(88,166,255,0.7)', borderWidth:1 }},
        {{ label: '1h OOS WR', data: top30.map(s => s.wr_oos_1h), backgroundColor: 'rgba(194,124,255,0.7)', borderWidth:1 }},
        {{ label: '4h OOS WR', data: top30.map(s => s.wr_oos_4h), backgroundColor: 'rgba(255,107,53,0.6)', borderWidth:1 }},
      ]
    }},
    options: {{
      indexAxis: 'y', responsive: true, maintainAspectRatio: false,
      plugins: {{ legend: {{ labels: {{ color: '#7d8590', font: {{ size: 10 }} }} }} }},
      scales: {{
        x: {{ min:35, max:85, grid: {{ color: 'rgba(255,255,255,0.05)' }}, ticks: {{ color: '#7d8590', callback: v => v+'%' }} }},
        y: {{ ticks: {{ color: '#e6edf3', font: {{ size: 10 }} }} }}
      }}
    }}
  }});
}}

// ── Co-fire heatmap ───────────────────────────────────────────────────────
function initCofire() {{
  const labels = COFIRE.labels;
  const matrix = COFIRE.matrix;
  const n = labels.length;
  const size = Math.max(10, Math.min(20, Math.floor(1100 / n)));

  let html = '<table style="border-collapse:collapse;font-size:9px;">';
  html += '<tr><td></td>' + labels.map(l => `<td style="writing-mode:vertical-lr;transform:rotate(180deg);padding:2px;color:#7d8590">${{l}}</td>`).join('') + '</tr>';
  for (let i=0; i<n; i++) {{
    html += `<tr><td style="color:#7d8590;padding-right:4px;white-space:nowrap">${{labels[i]}}</td>`;
    for (let j=0; j<n; j++) {{
      const v = matrix[i][j];
      const alpha = Math.abs(v);
      const bg = v > 0.8 ? `rgba(248,81,73,${{alpha}})` : v > 0.3 ? `rgba(227,179,65,${{alpha}})` : `rgba(88,166,255,${{alpha*0.5}})`;
      const title = `${{labels[i]}} vs ${{labels[j]}}: ${{v.toFixed(2)}}`;
      html += `<td style="background:${{bg}};width:${{size}}px;height:${{size}}px;title='${{title}}'" title="${{title}}"></td>`;
    }}
    html += '</tr>';
  }}
  html += '</table>';
  document.getElementById('cofire-heatmap').innerHTML = html;
}}
</script>
</body>
</html>"""

    out = DATA_DIR / "backtest_report.html"
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"Saved -> {out} ({out.stat().st_size/1024:.0f} KB)")


if __name__ == "__main__":
    main()
