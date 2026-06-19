"""
backtest.py
Dragon + Sniper backtesting harness.

Usage:
    python backtest.py                # Dragons only
    python backtest.py --snipers      # Include snipers
    python backtest.py --save         # Save detailed results to data/backtest_results.csv
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import numpy as np

DATA_DIR = Path(__file__).parent / "data"
DB_PATH  = DATA_DIR / "dragon.db"
WARMUP_BARS = 260  # MA200 needs 200 bars; vrank/rv_pct need ~220; 260 gives margin
WARMUP      = WARMUP_BARS  # backward-compat alias


# --- Data loading ------------------------------------------------------------

def load_from_db() -> pd.DataFrame:
    """Load clean 1m candles from SQLite (preferred — no duplicates)."""
    import sqlite3
    try:
        conn = sqlite3.connect(str(DB_PATH))
        # ts > 1000000000: filter out corrupted negative/zero timestamps from old runs
        df = pd.read_sql_query(
            "SELECT ts AS timestamp, open, high, low, close, volume "
            "FROM candles_1m WHERE ts > 1000000000 ORDER BY ts", conn
        )
        conn.close()
        return df if not df.empty else pd.DataFrame()
    except Exception as exc:
        print(f"  DB load failed: {exc}")
        return pd.DataFrame()


def load_from_csv() -> pd.DataFrame:
    """Load 1m candles from CSV files (deduplicates on load)."""
    csvs = sorted(DATA_DIR.glob("btc_1m_*.csv"))
    dfs = []
    for p in csvs:
        try:
            df = pd.read_csv(p)
            if not df.empty and "timestamp" in df.columns:
                dfs.append(df)
                print(f"  {p.name}: {len(df):,} rows")
        except Exception as exc:
            print(f"  Warning: skipping {p.name}: {exc}")
    if not dfs:
        return pd.DataFrame()
    df = pd.concat(dfs, ignore_index=True)
    for col in ["timestamp", "open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = (df.dropna(subset=["timestamp", "close"])
            .drop_duplicates("timestamp")
            .sort_values("timestamp")
            .reset_index(drop=True))
    df["timestamp"] = df["timestamp"].astype("int64")
    return df


def load_1m_data() -> pd.DataFrame:
    """Load 1m data: try DB first (clean), fall back to CSV."""
    df = load_from_db()
    if not df.empty:
        print(f"  DB: {len(df):,} candles (clean)")
        return df
    print("  DB empty — falling back to CSV files...")
    df = load_from_csv()
    if df.empty:
        sys.exit("No data found. Run the server to collect 1m candles.")
    print(f"  CSV: {len(df):,} unique candles after dedup")
    return df


# --- Outcome calculation ------------------------------------------------------

def compute_outcome(direction: str, entry: float, highs: pd.Series, lows: pd.Series, closes: pd.Series):
    """Return (outcome, mfe_pct, mae_pct, exit_price) from a 1m price slice."""
    if len(closes) == 0:
        return None, None, None, None
    exit_p = float(closes.iloc[-1])
    hi     = float(highs.max())
    lo     = float(lows.min())
    if direction == "UP":
        mfe = (hi    - entry) / entry * 100
        mae = (lo    - entry) / entry * 100   # negative = adverse
        win = exit_p > entry
    else:
        mfe = (entry - lo)    / entry * 100
        mae = (entry - hi)    / entry * 100   # negative = adverse
        win = exit_p < entry
    return ("WIN" if win else "LOSS"), round(mfe, 3), round(mae, 3), round(exit_p, 2)


# --- Core scan ---------------------------------------------------------------

def scan_all(
    df_1m: pd.DataFrame,
    include_snipers: bool,
    native_tf_data: "dict[str, pd.DataFrame] | None" = None,
) -> pd.DataFrame:
    """Walk forward through each TF and scan all signals. Return signal DataFrame.

    Args:
        df_1m: 1m OHLCV data used for outcome measurement and fallback aggregation.
        include_snipers: Whether to include sniper signals.
        native_tf_data: Optional dict of pre-fetched native Binance TF DataFrames
            (e.g. {"5m": df_5m, "15m": df_15m, "1h": df_1h}). When provided for a
            given TF, the native data is used instead of aggregating from 1m. This
            matches the live engine and eliminates gaps/duplicates from 1m aggregation.
    """
    from data_engine import aggregate_to_tf, TF_SECONDS
    from signal_scanner import DRAGONS, check_dragon
    from indicators import enrich

    if include_snipers:
        from sniper_scanner import SNIPERS, check_sniper
    else:
        SNIPERS, check_sniper = {}, None

    buf_1m = df_1m[["timestamp", "open", "high", "low", "close", "volume"]].to_dict("records")
    ts_arr = df_1m["timestamp"].to_numpy(dtype="int64")  # for searchsorted

    signals: list[dict] = []

    for tf, period in TF_SECONDS.items():
        if tf == "1m":
            continue

        # Use native Binance TF data when available — avoids gap/duplicate errors
        # that occur when aggregating from 1m (HIGH-3 fix).
        if native_tf_data and tf in native_tf_data and not native_tf_data[tf].empty:
            df_tf = native_tf_data[tf].copy()
            source = "native"
        else:
            df_tf = aggregate_to_tf(buf_1m, period)
            source = "aggregated"

        if df_tf is None or len(df_tf) <= WARMUP:
            print(f"  {tf}: only {len(df_tf) if df_tf is not None else 0} bars — skipping (need >{WARMUP})")
            continue

        df_enr = enrich(df_tf)

        # Signals to scan for this TF
        items = [(did, d, check_dragon, "dragon") for did, d in DRAGONS.items() if d.tf == tf]
        if include_snipers:
            items += [(sid, s, check_sniper, "sniper") for sid, s in SNIPERS.items() if s.tf == tf]

        n_fired = 0
        for i in range(WARMUP, len(df_enr)):
            row      = df_enr.iloc[i]
            entry_ts = int(row["timestamp"])
            entry_px = float(row["close"])

            # First 1m candle AFTER this TF bar closes
            post_ts  = entry_ts + period
            start_1m = int(np.searchsorted(ts_arr, post_ts, side="left"))

            for sid, meta, check_fn, sig_type in items:
                fired, _ = check_fn(sid, row)
                if not fired:
                    continue

                rec = {
                    "id":        sid,
                    "name":      meta.name,
                    "type":      sig_type,
                    "tf":        tf,
                    "direction": meta.direction,
                    "ts":        entry_ts,
                    "date":      datetime.fromtimestamp(entry_ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M"),
                    "entry":     entry_px,
                    "design_wr": meta.wr,
                    "design_n":  meta.n,
                    "kelly":     meta.kelly_bet,
                }

                for tag, n_bars in [("15m", 15), ("1h", 60), ("4h", 240)]:
                    end_1m = start_1m + n_bars
                    if start_1m >= len(df_1m) or end_1m > len(df_1m):
                        rec[f"outcome_{tag}"] = rec[f"mfe_{tag}"] = rec[f"mae_{tag}"] = None
                    else:
                        sl = df_1m.iloc[start_1m:end_1m]
                        out, mfe, mae, _ = compute_outcome(meta.direction, entry_px, sl["high"], sl["low"], sl["close"])
                        rec[f"outcome_{tag}"] = out
                        rec[f"mfe_{tag}"]     = mfe
                        rec[f"mae_{tag}"]     = mae

                signals.append(rec)
                n_fired += 1

        print(f"  {tf} ({source}): {len(df_enr) - WARMUP} bars scanned -> {n_fired} signals")

    return pd.DataFrame(signals) if signals else pd.DataFrame()


# --- Output formatting --------------------------------------------------------

def _wr(df: pd.DataFrame, col: str) -> str:
    vals = df[col].dropna()
    if len(vals) == 0:
        return "  —  "
    pct = (vals == "WIN").mean() * 100
    return f"{pct:5.1f}%"

def _avg(df: pd.DataFrame, col: str) -> str:
    vals = pd.to_numeric(df[col], errors="coerce").dropna()
    if len(vals) == 0:
        return "  —  "
    return f"{vals.mean():+.2f}%"

def print_summary(df: pd.DataFrame) -> None:
    if df.empty:
        print("No signals fired in available data.")
        return

    from signal_scanner import DRAGONS
    from sniper_scanner import SNIPERS

    all_meta = {**{k: ("dragon", v) for k, v in DRAGONS.items()},
                **{k: ("sniper", v) for k, v in SNIPERS.items()}}

    print()
    print("-" * 110)
    print(f"{'ID':<6}{'Type':<8}{'TF':<5}{'Dir':<6}{'Design WR':>10}{'Design N':>10}"
          f"{'N_fired':>8}{'WR 15m':>8}{'WR 1h':>8}{'WR 4h':>8}"
          f"{'MFE 1h':>8}{'MAE 1h':>8}{'Kelly':>7}")
    print("-" * 110)

    # Group by signal id, sorted by type then id
    for sid in sorted(df["id"].unique(), key=lambda x: (x[0], x)):
        sub = df[df["id"] == sid]
        _, meta = all_meta.get(sid, ("?", type("_", (), {"name":"?","tf":"?","direction":"?","wr":0,"n":0,"kelly_bet":0})()))
        n = len(sub)
        sig_type = sub["type"].iloc[0]

        print(f"{sid:<6}{sig_type:<8}{meta.tf:<5}{meta.direction:<6}"
              f"{meta.wr*100:>9.1f}%{meta.n:>10,}"
              f"{n:>8}"
              f"{_wr(sub,'outcome_15m'):>9}{_wr(sub,'outcome_1h'):>8}{_wr(sub,'outcome_4h'):>8}"
              f"{_avg(sub,'mfe_1h'):>9}{_avg(sub,'mae_1h'):>8}"
              f"{meta.kelly_bet:>7}")

    print("-" * 110)
    total = len(df)
    wr_all = (df["outcome_1h"].dropna() == "WIN").mean() * 100 if "outcome_1h" in df else 0
    print(f"{'TOTAL':<6}{'':8}{'':5}{'':6}{'':10}{'':10}{total:>8}{'':8}{'':8}{'':8}")
    print(f"Overall 1h WR (signals with outcome): {wr_all:.1f}%")
    print()


# --- Native TF fetch ----------------------------------------------------------

def fetch_native_tf(tf: str, start_ts: int, end_ts: int) -> pd.DataFrame:
    """
    Download OHLCV data for a specific timeframe directly from Binance REST.
    More accurate than aggregating from 1m — matches what the live engine sees.
    Uses forward pagination so the full date range is covered.
    """
    import requests as req
    URL    = "https://api.binance.com/api/v3/klines"
    SYMBOL = "BTCUSDT"
    LIMIT  = 1000

    rows: list[dict] = []
    start_ms = start_ts * 1000
    end_ms   = end_ts   * 1000

    while start_ms <= end_ms:
        params = {
            "symbol":    SYMBOL,
            "interval":  tf,
            "limit":     LIMIT,
            "startTime": start_ms,
            "endTime":   end_ms,
        }
        try:
            r = req.get(URL, params=params, timeout=15)
            data = r.json()
        except Exception as exc:
            print(f"  Fetch error ({tf}): {exc}")
            break
        if not data or isinstance(data, dict):
            break
        for bar in data:
            rows.append({
                "timestamp": int(bar[0]) // 1000,
                "open":   float(bar[1]), "high":  float(bar[2]),
                "low":    float(bar[3]), "close": float(bar[4]),
                "volume": float(bar[5]),
            })
        if len(data) < LIMIT:
            break
        start_ms = int(data[-1][0]) + 1  # advance past last returned bar

    if not rows:
        return pd.DataFrame()
    return (pd.DataFrame(rows)
              .drop_duplicates("timestamp")
              .sort_values("timestamp")
              .reset_index(drop=True))


# --- Historical fetch ---------------------------------------------------------

def fetch_historical(days: int = 30) -> pd.DataFrame:
    """
    Download up to `days` of 1m OHLCV data from Binance REST.
    Binance limits 1m to 1000 bars per call (~16.7h), so we loop backwards.
    """
    import requests as req
    URL    = "https://api.binance.com/api/v3/klines"
    SYMBOL = "BTCUSDT"
    LIMIT  = 1000
    bars_needed = days * 24 * 60
    rows: list[dict] = []
    end_time = None

    print(f"  Downloading {days}d of 1m Binance history ({bars_needed:,} bars)...")
    while len(rows) < bars_needed:
        params: dict = {"symbol": SYMBOL, "interval": "1m", "limit": LIMIT}
        if end_time:
            params["endTime"] = end_time
        try:
            r = req.get(URL, params=params, timeout=15)
            data = r.json()
        except Exception as exc:
            print(f"  Fetch error: {exc}")
            break
        if not data or isinstance(data, dict):
            break
        for bar in data:
            rows.append({
                "timestamp": int(bar[0]) // 1000,
                "open":  float(bar[1]), "high":  float(bar[2]),
                "low":   float(bar[3]), "close": float(bar[4]),
                "volume": float(bar[5]),
            })
        end_time = int(data[0][0]) - 1  # step back before oldest bar
        print(f"  {len(rows):,} bars fetched...", end="\r")
        if len(data) < LIMIT:
            break  # no more history

    if not rows:
        return pd.DataFrame()
    df = (pd.DataFrame(rows)
            .drop_duplicates("timestamp")
            .sort_values("timestamp")
            .reset_index(drop=True))
    print(f"  {len(df):,} candles fetched")
    return df


# --- Main ---------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="Dragon/Sniper backtest harness")
    parser.add_argument("--snipers",    action="store_true", help="Include snipers (slower)")
    parser.add_argument("--save",       action="store_true", help="Save results to data/backtest_results.csv")
    parser.add_argument("--fetch",      type=int, metavar="DAYS", default=0,
                        help="Download N days of 1m history from Binance before backtesting")
    parser.add_argument("--native-tf",  action="store_true",
                        help="Fetch native 5m/15m/1h candles from Binance (more accurate than 1m aggregation)")
    args = parser.parse_args()

    print("=" * 55)
    print("  Dragon Command Center - Backtest Harness")
    print("=" * 55)
    print()

    if args.fetch:
        print(f"Fetching {args.fetch} days of history from Binance...")
        df_1m = fetch_historical(args.fetch)
        if df_1m.empty:
            sys.exit("Fetch failed. Check network connection.")
    else:
        print("Loading 1m data...")
        df_1m = load_1m_data()

    n = len(df_1m)
    ts0 = datetime.fromtimestamp(int(df_1m["timestamp"].iloc[0]),  tz=timezone.utc).strftime("%Y-%m-%d")
    ts1 = datetime.fromtimestamp(int(df_1m["timestamp"].iloc[-1]), tz=timezone.utc).strftime("%Y-%m-%d")
    days_span = (int(df_1m["timestamp"].iloc[-1]) - int(df_1m["timestamp"].iloc[0])) / 86400
    print(f"  {n:,} candles  |  {ts0} to {ts1}  |  {days_span:.1f} days")
    min_5m = n // 5
    if min_5m < WARMUP + 50:
        print(f"  Note: only {min_5m} 5m bars. Need {WARMUP+50}+ for reliable signals.")
        print("  Run: python backtest.py --fetch 30   (downloads 30 days from Binance)")
    print()

    native_tf_data = None
    if args.native_tf:
        print("Fetching native TF candles from Binance (5m, 15m, 1h)...")
        start_ts = int(df_1m["timestamp"].iloc[0])
        end_ts   = int(df_1m["timestamp"].iloc[-1])
        from data_engine import SCAN_TFS
        native_tf_data = {}
        for tf in SCAN_TFS:
            print(f"  Fetching {tf}...", end=" ", flush=True)
            native_tf_data[tf] = fetch_native_tf(tf, start_ts, end_ts)
            print(f"{len(native_tf_data[tf]):,} bars")
        print()

    print("Scanning signals (warmup = 50 bars per TF)...")
    df_sig = scan_all(df_1m, include_snipers=args.snipers, native_tf_data=native_tf_data)
    print()

    if df_sig.empty:
        print("No signals fired. Try: python backtest.py --fetch 30")
        return

    print_summary(df_sig)

    if args.save:
        out = DATA_DIR / "backtest_results.csv"
        df_sig.to_csv(out, index=False)
        print(f"Saved {len(df_sig)} signal rows to {out}")


if __name__ == "__main__":
    main()
