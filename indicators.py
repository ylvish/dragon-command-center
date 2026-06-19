"""
indicators.py
Compute all BTC features for Dragon signal detection.
Mirrors poly_signal_alert.py enrich() exactly — same column names, same logic.
"""
import numpy as np
import pandas as pd
from zoneinfo import ZoneInfo


def _wilders(series: pd.Series, period: int) -> pd.Series:
    # Seed the EWM from SMA(period) at the first valid bar — matches TradingView.
    # Without seeding, EWM with adjust=False starts from the first raw observation
    # rather than a 14-bar simple average, causing a ~70-bar divergence from TV.
    sma_seed = series.rolling(period).mean()
    valid = sma_seed.notna()
    if not valid.any():
        return pd.Series(np.nan, index=series.index)
    first_pos = int(valid.to_numpy().argmax())
    seeded = series.copy().astype(float)
    seeded.iloc[:first_pos] = np.nan
    seeded.iloc[first_pos] = float(sma_seed.iloc[first_pos])
    return seeded.ewm(alpha=1 / period, min_periods=1, adjust=False).mean()


def enrich(df: pd.DataFrame) -> pd.DataFrame:
    """
    Compute all indicators on an OHLCV DataFrame.
    Required input columns: timestamp (unix seconds), open, high, low, close, volume
    Returns enriched DataFrame with all feature columns added.
    """
    c = df.copy()

    dt = pd.to_datetime(c["timestamp"], unit="s", utc=True)
    c["year"]     = dt.dt.year
    c["dow"]      = dt.dt.dayofweek   # 0=Monday … 6=Sunday
    c["hour_utc"] = dt.dt.hour
    c["utc_date"] = dt.dt.date.astype(str)

    # VWAP resets at UTC midnight. During the first UTC hour (00:00–00:59) VWAP
    # is computed from too few bars to be meaningful. Dragons that depend on
    # vwapd (D1, D3, D8) gate on this flag so backtest and live behave the same.
    c["vwap_valid"] = (c["hour_utc"] >= 1).astype(int)

    # ── Session labels (DST-aware) ────────────────────────────────────────────
    # London uses GMT (UTC+0) in winter and BST (UTC+1) late-Mar to late-Oct.
    # Convert timestamps to Europe/London local time so lon_open/london
    # boundaries track the actual clock (08:00–13:00 local) year-round.
    # Asian and NY sessions are defined in UTC and don't shift with London.
    _london = ZoneInfo("Europe/London")
    london_hour = dt.dt.tz_convert(_london).dt.hour

    # np.select: first matching condition wins (lon_open checked before asian
    # so a 07:00 UTC bar in BST gets lon_open, not asian).
    _conds = [
        london_hour == 8,                                         # lon_open: 08:00–09:00 London local
        (london_hour >= 9) & (london_hour < 13),                  # london:   09:00–13:00 London local
        (c["hour_utc"] >= 2) & (c["hour_utc"] < 8),              # asian:    02:00–08:00 UTC
        (c["hour_utc"] >= 13) & (c["hour_utc"] < 14),            # ny_open:  13:00–14:00 UTC
        (c["hour_utc"] >= 14) & (c["hour_utc"] < 17),            # ny:       14:00–17:00 UTC
        (c["hour_utc"] >= 17) & (c["hour_utc"] < 20),            # ny_aft:   17:00–20:00 UTC
    ]
    _labels = ["lon_open", "london", "asian", "ny_open", "ny", "ny_aft"]
    c["session"] = np.select(_conds, _labels, default="dead")

    # ── Candle anatomy ────────────────────────────────────────────────────────
    rng = (c["high"] - c["low"]).clip(lower=1e-9)
    c["ret"]      = c["close"] / c["close"].shift(1) - 1
    c["body_pct"] = (c["close"] - c["open"]).abs() / rng
    c["is_up"]    = (c["close"] >= c["open"]).astype(int)
    c["wick_up"]  = (c["high"] - c[["open", "close"]].max(axis=1)) / rng
    c["wick_dn"]  = (c[["open", "close"]].min(axis=1) - c["low"])  / rng

    # ── Streak ────────────────────────────────────────────────────────────────
    # Use close-to-close direction (return momentum), not candle body color.
    # First candle has no previous close so treat it as up (no streak to break).
    close_prev = c["close"].shift(1)
    ret_dir = (c["close"] > close_prev) | close_prev.isna()
    di = pd.Series(np.where(ret_dir.values, 1, -1))
    gr = (di != di.shift(1)).cumsum()
    c["streak"] = (di * (di.groupby(gr).cumcount() + 1)).values

    # ── Moving averages ───────────────────────────────────────────────────────
    c["ma20"]    = c["close"].rolling(20).mean()
    c["ma50"]    = c["close"].rolling(50).mean()
    c["ma200"]   = c["close"].rolling(200).mean()
    c["bull"]    = (c["close"] > c["ma200"]).astype(float)
    c["above50"] = (c["close"] > c["ma50"]).astype(float)

    # ── RSI(14) ───────────────────────────────────────────────────────────────
    # Wilder's RSI seeded from SMA(14) — matches TradingView exactly.
    delta = c["close"].diff()
    gain  = delta.clip(lower=0)
    loss  = (-delta).clip(lower=0)
    rs    = _wilders(gain, 14) / _wilders(loss, 14).replace(0, np.nan)
    c["rsi14"] = 100 - (100 / (1 + rs))

    # ── ATR(14) ───────────────────────────────────────────────────────────────
    tr = pd.concat(
        [
            c["high"] - c["low"],
            (c["high"] - c["close"].shift(1)).abs(),
            (c["low"]  - c["close"].shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    c["atr"]      = _wilders(tr, 14)
    c["atr_r"]    = c["ret"].abs() / c["atr"].shift(1).replace(0, np.nan)
    c["atr_prev5"]= c["atr"].shift(5)          # used for contracting check
    c["atr_mean14"]= c["atr"].rolling(14).mean() # used for high-ATR check

    # ── Realized Volatility (20-bar, annualized) ──────────────────────────────
    # 1m bars → annualize: sqrt(365 * 24 * 60 minutes) — BTC trades 24/7/365
    c["rv20"] = c["ret"].rolling(20).std() * np.sqrt(365 * 24 * 60)
    # Percentile rank of rv20 in rolling 200-bar window (0–100)
    c["rv_pct"] = c["rv20"].rolling(200).rank(pct=True) * 100

    # ── Volume ────────────────────────────────────────────────────────────────
    c["vol20"]  = c["volume"].rolling(20).mean()
    c["vratio"] = (c["volume"] / c["vol20"].replace(0, np.nan)).clip(0, 20)
    c["vrank"]  = c["volume"].rolling(200).rank(pct=True) * 100

    # ── Bollinger Bands ───────────────────────────────────────────────────────
    ma20s    = c["ma20"]
    bb_std   = c["close"].rolling(20).std()
    c["bbu"]  = ma20s + 2 * bb_std
    c["bbl"]  = ma20s - 2 * bb_std
    c["bw"]   = (c["bbu"] - c["bbl"]) / ma20s.replace(0, np.nan)
    c["pctb"] = ((c["close"] - c["bbl"]) / (c["bbu"] - c["bbl"] + 1e-9)).clip(-2, 3)
    c["bwmin"]= c["bw"].rolling(20).min()

    # ── VWAP (resets each UTC day) ────────────────────────────────────────────
    tp         = (c["high"] + c["low"] + c["close"]) / 3
    c["_tpv"]  = tp * c["volume"]
    c["vwap"]  = (
        c.groupby("utc_date")["_tpv"].cumsum()
        / c.groupby("utc_date")["volume"].cumsum().replace(0, np.nan)
    )
    c["vwapd"] = (c["close"] - c["vwap"]) / c["vwap"].replace(0, np.nan)
    c.drop(columns=["_tpv"], inplace=True)

    # ── Swing levels (used by sniper sweep conditions) ────────────────────────
    # swing_low_5 → swing_low_5_swept (SC6-family)
    # swing_low_20 → swing_low_20_swept (SC7, SC9, SC15)
    # swing_high_* and swing_low_10 are not referenced by any scanner — omitted.
    c["swing_low_5"]   = c["low"].shift(1).rolling(5).min()
    c["swing_low_20"]  = c["low"].shift(1).rolling(20).min()

    # ── V2 New Indicators (Dragons D11–D18 + Snipers) ──────────────────────────

    # 1a. Volume spike + big down candle (used by D11, D13–D17, SC2, SC8, SC17)
    c["vol_spike_big_dn"] = (
        (c["vratio"] > 1.5) &
        (c["body_pct"] >= 0.5) &
        (c["is_up"] == 0)
    ).astype(int)

    # 1b. MA double-touch below (used by D13–D15, SC1, SC5, SC16)
    # Fires on the 2nd consecutive bar below MA20 — the fresh crossunder signal.
    # Requiring shift(2) >= ma20.shift(2) ensures the bar before the prior one
    # was still above MA20, so this is truly the crossing event, not "still below
    # after a week-long downtrend." Without this gate, the flag is True on every
    # bar of a sustained selloff, causing D13/D14/D15/SC1/SC3/SC5/SC16 to fire
    # continuously rather than only at the initial touch.
    c["ma_dbl_touch_below"] = (
        (c["close"] < c["ma20"]) &
        (c["close"].shift(1) < c["ma20"].shift(1)) &
        (c["close"].shift(2) >= c["ma20"].shift(2))
    ).astype(int)

    # 1d. ATR fake breakdown (used by SC5, SC8, SC11, SC12, SC15)
    c["atr_fake_brkdn"] = (
        (c["close"] < c["close"].shift(1).rolling(5).min()) &
        (c["atr"] < c["atr_prev5"])
    ).astype(int)

    # 1e. Asian session high/low (02:00–08:00 UTC, used by SC6, SC7, SC20, S14)
    asian_mask = c["hour_utc"].between(2, 7)
    asian_stats = (
        c[asian_mask]
        .groupby("utc_date")
        .agg(asian_high=("high", "max"), asian_low=("low", "min"))
    )
    c = c.merge(asian_stats, on="utc_date", how="left")
    # Forward-fill within each UTC day so all London/NY candles see same-day Asian range
    c["asian_high"] = c.groupby("utc_date")["asian_high"].transform("first")
    c["asian_low"]  = c.groupby("utc_date")["asian_low"].transform("first")
    # Causal guard: the Asian range is only KNOWN once the session (02:00–07:59
    # UTC) has fully closed at 08:00. transform("first") back-fills the completed
    # range onto that day's pre-/intra-session bars — a look-ahead leak that lets
    # a 01:40 bar "see" a low not finalized until 08:00. Mask those bars to NaN so
    # sweeps can only fire from 08:00 onward (matches the live trailing-window
    # engine, which cannot see the future). Without this, Asian strategies
    # (SC6/SC7/S14/SC20) show inflated backtest win rates.
    pre_session = c["hour_utc"] < 8
    c.loc[pre_session, "asian_high"] = np.nan
    c.loc[pre_session, "asian_low"]  = np.nan

    # Explicit validity flag — 0 for the first (partial) day when the DataFrame starts
    # mid-session with no 02:00–07:59 UTC bars, 1 for every day that has at least one
    # Asian bar. Strategies can gate on asian_valid==1 instead of relying on the implicit
    # NaN-propagation from the comparisons above (which already prevents misfires, but
    # makes the intent invisible in a backtest filter or debug session).
    dates_with_asian = set(c.loc[asian_mask, "utc_date"].unique())
    c["asian_valid"] = c["utc_date"].isin(dates_with_asian).astype(int)

    # 1f. Asian sweep flags (single-candle, used by SC6, SC7, SC20)
    c["asian_low_swept"] = (
        (c["low"] < c["asian_low"]) &
        (c["close"] > c["asian_low"])
    ).astype(int)

    c["asian_high_swept"] = (
        (c["high"] > c["asian_high"]) &
        (c["close"] < c["asian_high"])
    ).astype(int)

    # 1g. Swing low sweep flags
    # 5-bar version kept for backward compat; 20-bar version is more structural
    c["swing_low_5_swept"] = (
        (c["low"] < c["swing_low_5"]) &
        (c["close"] > c["swing_low_5"]) &
        (c["is_up"] == 1)
    ).astype(int)
    c["swing_low_20_swept"] = (
        (c["low"] < c["swing_low_20"]) &
        (c["close"] > c["swing_low_20"]) &
        (c["is_up"] == 1)
    ).astype(int)

    return c
