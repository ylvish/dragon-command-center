# Dragon Backtest — Checkpoint Log

---

## CP1: Data Audit ✅ PASSED
**Date:** 2026-06-06  
**Source:** `btcusd_1-min_data.csv` (Bitstamp BTC/USD 1m)

### Summary
| Metric | Value |
|--------|-------|
| Total rows (raw) | 7,587,060 |
| Duplicates | 0 |
| Date range | 2012-01-01 → 2026-06-06 |
| Span | 14.4 years |
| Gaps > 2 min | 1 (max gap = 19.4 hours) |
| **2018+ rows** | **4,431,181** |
| 2018+ zero-volume % | 2.45% |
| **2024+ rows** | **1,276,141** |

### Year-by-year stats
| Year | Rows | ZeroVol% | Min Close | Max Close |
|------|------|----------|-----------|-----------|
| 2012 | 526,439 | 94.9% | $4 | $16 |
| 2013 | 525,600 | 39.2% | $13 | $1,163 |
| 2014 | 525,600 | 24.2% | $278 | $995 |
| 2015 | 525,600 | 29.1% | $153 | $502 |
| 2016 | 527,040 | 33.2% | $352 | $981 |
| 2017 | 525,600 | 8.1% | $752 | $19,666 |
| 2018 | 525,600 | 3.8% | $3,124 | $17,235 |
| 2019 | 525,600 | 3.3% | $3,334 | $13,851 |
| 2020 | 527,040 | 1.5% | $3,865 | $29,300 |
| 2021 | 525,600 | 0.7% | $28,094 | $69,000 |
| 2022 | 525,600 | 2.7% | $15,500 | $48,214 |
| 2023 | 525,600 | 3.9% | $16,471 | $44,728 |
| 2024 | 527,040 | 3.3% | $38,508 | $108,276 |
| 2025 | 524,440 | 1.1% | $74,515 | $126,202 |
| 2026 | 224,661 | 0.7% | $59,110 | $97,843 |

### Decision
- **Analysis window: 2018-01-01 → present** (4.43M rows, clean)
- Pre-2018 data excluded: degenerate (up to 95% zero-volume)
- 2024+ subset used for "is it still working now" analysis
- Zero-volume rows kept in data but `vrank`/`vratio` NaN on those bars → conditions return False (safe)

---

## CP2: WARMUP Fix + Indicator Verification ✅ PASSED
**Fix applied:** `backtest.py` `WARMUP = 50` → `WARMUP_BARS = 260`

### Indicator NaN test results (real 2018 data slice)
| Bars | ma200 | vrank | rv_pct | rsi14 | atr | Result |
|------|-------|-------|--------|-------|-----|--------|
| 200 | OK | OK | **NaN** ← bug confirmed | OK | OK | FAIL |
| 260 | OK | OK | OK | OK | OK | **PASS** |
| 500 | OK | OK | OK | OK | OK | PASS |

**Conclusion:** 260-bar warmup is the correct floor. rv_pct (200-bar rolling rank of 20-bar rv) needs ~220 bars minimum.

---

## CP3: Strategy Inventory ✅ PASSED

### Counts
| Family | Count | IDs |
|--------|-------|-----|
| Dragons | 18 | D1–D18 |
| Snipers | 32 | S1–S32 |
| SC Combos | 21 | SC1–SC21 |
| **Total** | **71** | |

All 71 `check_*` calls executed without errors on a real 2018 data row. ✅

### TF Breakdown
| TF | Count | Strategies |
|----|-------|------------|
| 5m | 14 | D1, D2, D11, D15, D16, D17, SC1, SC2, SC3, SC6, SC8, SC9, SC15, SC17 |
| 15m | 35 | D3, D5, D7, D10, D12, D14, D18, S1, S2, S3, S9-S13, S15-S18, S22-S24, S28-S29, SC4-SC5, SC10-SC14, SC16, SC18-SC20 |
| 1h | 22 | D4, D6, D8, D9, D13, S4-S8, S14, S19-S21, S25-S27, S30-S32, SC7, SC21 |

---

## CP4: Smoke Test ✅ PASSED
- D7 (15m UP): 2 fires on 50-day window, 0 NaN-at-fire
- SC1 (5m UP): 8 fires on 50-day window, 0 NaN-at-fire
- No look-ahead violations
- Outcomes at 5m/15m/1h/4h all computed correctly

---

## CP5: Full Scan ✅ PASSED
**Run time:** 133 seconds | **WARMUP_BARS:** 260 | **Window:** 2018-01-01 to 2026-06-06

| TF | Strategies | Bars Scanned | Fires |
|----|-----------|-------------|-------|
| 5m | 14 | 885,978 | 51,106 |
| 15m | 35 | 295,154 | 19,655 |
| 1h | 22 | 73,595 | 6,457 |
| **Total** | **71** | | **77,218** |

Saved: `data/backtest_results.csv` (77,218 rows, 13.3 MB)

---

## CP6: All-Time Metrics ✅ PASSED
Saved: `data/backtest_summary_alltime.csv` (71 strategy rows)

### Top 10 all-time by 1h WR
| ID | TF | Dir | N | WR_1h | CI_lo | Edge_1h |
|----|----|----|---|-------|-------|---------|
| D9 | 1h | DOWN | 91 | 71.4% | 61.4% | 19.4% |
| SC4 | 15m | UP | 50 | 68.0% | 54.2% | 16.0% |
| S7 | 1h | UP | 34 | 67.7% | 50.8% | 15.7% |
| S6 | 1h | DOWN | 99 | 66.7% | 56.9% | 14.7% |
| D4 | 1h | DOWN | 81 | 66.7% | 55.9% | 14.7% |
| SC11 | 15m | UP | 354 | 62.7% | 57.6% | 10.7% |

## CP7: 2024+ Metrics + Recent Fires ✅ PASSED
Saved: `data/backtest_summary_2024.csv`, `data/recent_fires.csv`

### 2024+ OOS sample sizes
| Threshold | Count |
|-----------|-------|
| ≥200 fires | 23 strategies |
| ≥100 fires | 40 strategies |
| ≥50 fires | 56 strategies |
| <50 fires | 15 strategies (WATCH at best) |

### Best 2024+ performers (1h WR)
S6: 74.3% | SC4: 72.2% | D4: 71.0% | D9: 66.7% | SC11: 62.8%

### Worst 2024+ performers (1h WR)
S1: 35.4% (REJECT) | S13: 45.3% | D5: 47.6% | S12: 47.9%

---

## CP9: FUND/WATCH/REJECT Verdicts ✅ PASSED
Saved: `data/backtest_verdicts.csv`

| Verdict | Count | Notes |
|---------|-------|-------|
| **FUND** | **1** | SC17 — passes all 7 gates |
| WATCH | 62 | Mostly insufficient OOS sample or FDR failure |
| REJECT | 8 | WR below breakeven: S1, S13, D5, S12, SC5, S28, D15, S18 |

**FUND: SC17** (5m UP, BB RSI Vol Spike Confluence)
- OOS n=5,745 | OOS WR=55.8% | All-time WR=57.6%
- FDR: PASS | Walk-forward positive: 97% of windows
- IS/OOS gap: +1.8% (tiny, no overfitting)
- Half-Kelly: 5.8% of bankroll per trade

**Why SC2 is WATCH not FUND:** n=4,171 OOS, FDR pass, but is a duplicate of SC17 in the same cluster. SC17 has higher WR so it's the cluster representative.

**Reject list:** S1 (35.4%), S13 (45.3%), D5 (47.6%), S12 (47.9%), SC5/S28 (50.6%), D15 (51.8%), S18 (52.0% — at breakeven with 1,452 fires)

---

## CP8: Statistical Analysis ✅ PASSED
Saved: `data/backtest_stats.csv`, `data/cofire_matrix.csv`, `data/walk_forward.csv`

### BH-FDR Results (q=0.10, 1h horizon, 2024+ OOS)
**5 of 71 strategies survive** — expected false discoveries: 0.5

| ID | TF | Dir | N_OOS | WR_OOS | Why passes |
|----|----|----|-------|--------|------------|
| SC17 | 5m | UP | 5,745 | 55.8% | Massive sample size |
| SC2 | 5m | UP | 4,171 | 55.3% | Massive sample size |
| SC20 | 15m | DOWN | 134 | 63.4% | High WR |
| S23 | 15m | DOWN | 122 | 63.9% | High WR |
| S6 | 1h | DOWN | 35 | 74.3% | Extremely high WR |

### Walk-Forward (12m train / 3m test, >60% positive windows)
39/71 strategies stable — 32 strategies concentrated in specific regimes

### Redundancy Clusters
55 distinct clusters at corr ≥ 0.5 (many singletons; true twins confirmed: D16=D17, S14=SC7, S20=S32)

---

### Known Code-Level Duplicates (identical conditions)
| Group | IDs | What differs |
|-------|-----|-------------|
| Capitulation triple fire | D13, D14, D15 | TF only (1h / 15m / 5m) |
| Bull vol-spike reversal | D16, D17 | None — identical |
| Asian + swing sweep | S14, SC7 | Both 1h — identical |
| Dead-zone fade | S20, S32 | Both 1h — identical |

---

## CP10: Interactive HTML Report ✅ PASSED
**Date:** 2026-06-06
**Output:** `data/backtest_report.html` (198 KB, fully standalone)

### Features
| Feature | Status |
|---------|--------|
| FUND / WATCH / REJECT tier cards | ✅ All 71 strategies, clickable, shows recent fires on expand |
| WR ranking bar charts (all-time vs 2024+) | ✅ Chart.js horizontal bars, color-coded by verdict |
| IS/OOS comparison chart | ✅ IS/OOS gap per strategy |
| Walk-forward stability chart | ✅ % positive windows per strategy |
| Wilson 95% CI visualization | ✅ Bar chart with CI lo/hi bands |
| OOS Win Rate by horizon (5m/15m/1h/4h) | ✅ Multi-dataset horizontal bars |
| Co-fire correlation heatmap | ✅ 71x71 CSS-rendered heatmap |
| Last 10 fires per strategy | ✅ Date, entry price, WIN/LOSS per horizon |
| Full strategy table with filters | ✅ Filter by verdict/TF/direction, sort by WR/N/edge/WF% |
| Methodology tab | ✅ All assumptions documented |

### Verification
- 71 strategies embedded in JS JSON
- 710 recent fire records (10 × 71)
- 71x71 co-fire matrix embedded
- FUND=1, WATCH=62, REJECT=8 (matches CP9)
- No server required — open directly in browser

---
