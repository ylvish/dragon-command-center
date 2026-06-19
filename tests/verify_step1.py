"""
verify_step1.py — offline verification of the live-engine warmup fix.

Three checks, all deterministic and network-free (uses a CSV 1m slice):

  A. BUG REPRODUCTION    — old buffer-aggregation path produces NaN criticals.
  B. GOLDEN-MASTER       — a trailing CANDLE_LIMIT window enriches to the SAME
                           values as a full-history enrich for the last closed
                           bar (no NaN, value-stable). Proves truncated live
                           windows are correct.
  C. ENGINE == BACKTEST  — drive the REAL patched _check_bar_closes() over the
                           slice (fetch_candles_rest monkeypatched to serve the
                           slice) and assert the set of fired signals is byte-for-
                           byte identical to backtest.scan_all() on the same data,
                           and that every bar_close has finite criticals.

Run:  py tests/verify_step1.py
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

# The engine deliberately logs "indicator_warmup_incomplete" for the first ~260
# bars of each TF during replay — that's correct behaviour, not an error. Silence
# WARNING-level noise so the PASS/FAIL summary is readable.
logging.disable(logging.WARNING)
try:
    sys.stdout.reconfigure(line_buffering=True)  # flush progress as it happens
except Exception:
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import data_engine
from data_engine import (
    BinanceDataEngine, aggregate_to_tf, enrich,
    CANDLE_LIMIT, WARMUP_BARS, SCAN_TFS, CRITICAL_COLS, TF_SECONDS,
)
from signal_scanner import scan_dragons
from sniper_scanner import scan_snipers
import backtest

SLICE = Path(__file__).resolve().parent / "_slice_30d.csv"
if not SLICE.exists():
    sys.exit(
        f"\nMISSING: {SLICE}\n"
        "Generate it with:\n"
        "  head -43201 /path/to/btcusd_1-min_data.csv > tests/_slice_30d.csv\n"
        "(43200 rows = 30 days of 1-minute candles, plus 1 header row)\n"
    )

CRIT = list(CRITICAL_COLS)
# Columns whose value-equivalence we assert in the golden-master test.
COMPARE = CRIT + ["streak", "vwapd", "pctb", "bw", "bwmin", "vratio", "ma20"]

_fail = 0
def check(cond, msg):
    global _fail
    print(("  PASS " if cond else "  FAIL ") + msg)
    if not cond:
        _fail += 1


def load_slice() -> pd.DataFrame:
    df = pd.read_csv(SLICE)
    df.columns = ["timestamp", "open", "high", "low", "close", "volume"]
    for c in df.columns:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df = df.dropna().drop_duplicates("timestamp").sort_values("timestamp").reset_index(drop=True)
    df["timestamp"] = df["timestamp"].astype("int64")
    return df


def nan_crit(row) -> list[str]:
    bad = []
    for c in CRIT:
        v = row.get(c)
        if v is None or (isinstance(v, float) and np.isnan(v)):
            bad.append(c)
    return bad


# ── A. Bug reproduction ──────────────────────────────────────────────────────
def test_bug(df1m):
    print("\n[A] BUG REPRODUCTION (old 500-cap buffer aggregation)")
    buf = df1m.tail(500).to_dict("records")
    for tf, period in [("5m", 300), ("15m", 900)]:
        e = enrich(aggregate_to_tf(buf, period))
        bad = nan_crit(e.iloc[-1])
        check(len(bad) > 0, f"{tf}: old path leaves NaN criticals {bad} (bug present without fix)")


# ── B. Golden-master equivalence ─────────────────────────────────────────────
def test_golden(df1m):
    print("\n[B] GOLDEN-MASTER EQUIVALENCE (trailing window == full history)")
    buf = df1m.to_dict("records")
    for tf in SCAN_TFS:
        period = TF_SECONDS[tf]
        full = enrich(aggregate_to_tf(buf, period)).reset_index(drop=True)
        raw_tf = aggregate_to_tf(buf, period).reset_index(drop=True)
        n = len(full)
        idxs = np.linspace(WARMUP_BARS + 5, n - 2, 40).astype(int)
        idxs = sorted(set(int(i) for i in idxs))
        nan_hits = 0
        max_diff = 0.0
        for i in idxs:
            lo = max(0, i - CANDLE_LIMIT + 1)
            win = enrich(raw_tf.iloc[lo:i + 1].copy()).iloc[-1]   # live-style trailing window
            ref = full.iloc[i]                                    # full-history reference
            if nan_crit(win):
                nan_hits += 1
            for c in COMPARE:
                a, b = win.get(c), ref.get(c)
                if a is None or b is None:
                    continue
                if isinstance(a, float) and (np.isnan(a) or np.isnan(b)):
                    continue
                denom = max(1.0, abs(b))
                max_diff = max(max_diff, abs(float(a) - float(b)) / denom)
        check(nan_hits == 0, f"{tf}: 0/{len(idxs)} sampled windows have NaN criticals")
        check(max_diff < 1e-6, f"{tf}: trailing-window == full-history (max rel diff {max_diff:.2e})")


# ── C. Engine == backtest parity (real _check_bar_closes) ────────────────────
def test_parity(df1m):
    print("\n[C] ENGINE == BACKTEST PARITY (real patched _check_bar_closes)")

    # Pre-aggregate full slice per TF once (closed+forming bars).
    full_tf = {tf: aggregate_to_tf(df1m.to_dict("records"), TF_SECONDS[tf]).reset_index(drop=True)
               for tf in SCAN_TFS}

    state = {"ts": 0}

    def fake_fetch(interval, limit=CANDLE_LIMIT):
        """Serve the slice's CLOSED bars for `interval` as of state['ts']."""
        period = TF_SECONDS[interval]
        forming_floor = (state["ts"] // period) * period
        d = full_tf[interval]
        closed = d[d["timestamp"] < forming_floor]
        return closed.tail(limit).reset_index(drop=True)

    data_engine.fetch_candles_rest = fake_fetch  # monkeypatch the live fetch

    eng = BinanceDataEngine()
    for tf in SCAN_TFS:
        eng._last_scan_ts[tf] = 0

    engine_fires: set[tuple] = set()
    warmup_incomplete = {"n": 0}
    crit_violation = {"n": 0}

    def on_event(etype, data):
        if etype != "bar_close":
            return
        tf, df = data["tf"], data["df"]
        if nan_crit(df.iloc[-1]):
            crit_violation["n"] += 1
        bar_ts = int(df.iloc[-1]["timestamp"])
        for sig in scan_dragons(df, tf):
            engine_fires.add((tf, sig["dragon_id"], bar_ts))
        for sig in scan_snipers(df, tf):
            engine_fires.add((tf, sig["sniper_id"], bar_ts))

    eng.add_callback(on_event)

    # Replay: every 5m boundary is a superset of all TF boundaries.
    ts0, ts1 = int(df1m["timestamp"].iloc[0]), int(df1m["timestamp"].iloc[-1])
    triggers = list(range((ts0 // 300) * 300, ts1 + 1, 300))
    print(f"      replaying {len(triggers):,} 5m boundaries through _check_bar_closes...")
    for n, ts in enumerate(triggers):
        state["ts"] = ts
        eng._check_bar_closes(ts)
        if n and n % 2000 == 0:
            print(f"        ...{n:,}/{len(triggers):,}  (engine fires so far: {len(engine_fires)})")

    # Backtest ground truth on the same slice.
    bt = backtest.scan_all(df1m, include_snipers=True)
    bt_fires = {(r["tf"], r["id"], int(r["ts"])) for _, r in bt.iterrows()}

    # Compare only where backtest is warm (bar index >= WARMUP_BARS per TF) to
    # avoid an off-by-a-few warmup-boundary artifact at the very start.
    warm_cut = {}
    for tf in SCAN_TFS:
        d = full_tf[tf]
        warm_cut[tf] = int(d["timestamp"].iloc[WARMUP_BARS]) if len(d) > WARMUP_BARS else 0
    eng_warm = {f for f in engine_fires if f[2] >= warm_cut[f[0]]}
    bt_warm  = {f for f in bt_fires if f[2] >= warm_cut[f[0]]}

    print(f"      engine fires: {len(eng_warm)} | backtest fires: {len(bt_warm)}")
    check(crit_violation["n"] == 0, f"every bar_close has finite criticals ({crit_violation['n']} violations)")
    only_e = eng_warm - bt_warm
    only_b = bt_warm - eng_warm
    check(not only_e, f"no engine-only fires ({len(only_e)} extra): {sorted(only_e)[:5]}")
    check(not only_b, f"no backtest-only fires ({len(only_b)} missing): {sorted(only_b)[:5]}")
    check(eng_warm == bt_warm, f"engine fire-set == backtest fire-set ({len(eng_warm)} fires)")


def main():
    print("=" * 64)
    print("  STEP 1 VERIFICATION — live-engine warmup fix")
    print(f"  slice={SLICE.name}  CANDLE_LIMIT={CANDLE_LIMIT}  WARMUP_BARS={WARMUP_BARS}")
    print("=" * 64)
    df1m = load_slice()
    print(f"  loaded {len(df1m):,} 1m rows")
    test_bug(df1m)
    test_golden(df1m)
    test_parity(df1m)
    print("\n" + "=" * 64)
    print(f"  RESULT: {'ALL PASS' if _fail == 0 else str(_fail) + ' FAILURE(S)'}")
    print("=" * 64)
    sys.exit(1 if _fail else 0)


if __name__ == "__main__":
    main()
