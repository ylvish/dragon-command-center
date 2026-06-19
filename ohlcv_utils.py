"""
ohlcv_utils.py
Shared OHLCV aggregation utility used by data_engine, backtest, and tools.
"""
from __future__ import annotations

import pandas as pd


def aggregate_to_tf(df_1m: pd.DataFrame, period: int) -> pd.DataFrame:
    """Aggregate a 1m OHLCV DataFrame to a higher timeframe.

    Args:
        df_1m:  DataFrame with columns: timestamp, open, high, low, close, volume
        period: Target period in seconds (300=5m, 900=15m, 3600=1h)

    Returns:
        Aggregated DataFrame sorted by timestamp.
    """
    if df_1m is None or df_1m.empty:
        return pd.DataFrame()

    ts = df_1m["timestamp"].to_numpy(dtype="int64")
    bar_start = (ts // period) * period

    tmp = pd.DataFrame({
        "timestamp": bar_start,
        "open":      df_1m["open"].to_numpy(),
        "high":      df_1m["high"].to_numpy(),
        "low":       df_1m["low"].to_numpy(),
        "close":     df_1m["close"].to_numpy(),
        "volume":    df_1m["volume"].to_numpy(),
    })
    return (
        tmp.groupby("timestamp", sort=True)
        .agg(
            open=("open", "first"),
            high=("high", "max"),
            low=("low", "min"),
            close=("close", "last"),
            volume=("volume", "sum"),
        )
        .reset_index()
    )
