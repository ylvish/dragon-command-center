"""
tests/test_atr_parity.py

Validates that indicators.py ATR uses Wilder's smoothing method:
  - Seeds from SMA(14) at the first valid bar (matches TradingView)
  - Uses adjust=False EWM: ATR[t] = (ATR[t-1] * 13 + TR[t]) / 14

Run with:  python -m pytest tests/test_atr_parity.py -v
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from indicators import enrich


def _make_df(n: int, prices, highs, lows) -> pd.DataFrame:
    prices = list(prices)
    return pd.DataFrame({
        "timestamp": np.arange(n) * 60 + 1_700_000_000,
        "open":   prices,
        "high":   list(highs),
        "low":    list(lows),
        "close":  prices,
        "volume": [1_000.0] * n,
    })


class TestWildersATR:
    def test_constant_tr_converges_to_range(self):
        """
        When every candle has the same high-low range (200) and open==close,
        every TR = 200. Wilder's SMA seed = 200. Recurrence ATR[t] = 200 forever.
        """
        n = 60
        p = [50_000.0] * n
        df = _make_df(n, p, [p[i] + 100 for i in range(n)], [p[i] - 100 for i in range(n)])
        atr = enrich(df)["atr"]

        # Bars 0..12: not enough history for SMA(14) seed — must be NaN
        assert atr.iloc[:13].isna().all(), "ATR should be NaN before warmup"

        # Bar 13 onward: Wilder's ATR = 200.0 exactly
        atr_warm = atr.iloc[13:]
        assert not atr_warm.isna().any(), "ATR should not be NaN after warmup"
        assert (atr_warm - 200.0).abs().max() < 1e-6, (
            f"Constant-TR ATR should equal 200.0; "
            f"max deviation = {(atr_warm - 200.0).abs().max():.2e}"
        )

    def test_seed_from_sma_not_first_observation(self):
        """
        The SMA seed means ATR[13] = mean(TR[0:14]), NOT TR[0].
        We verify this by making TR[0] deliberately different from the rest.

        Setup: TR[0] = 400, TR[1..13] = 200
          SMA seed = (400 + 200*13) / 14 = 3000/14 ≈ 214.286
          ATR[14]  = (13/14) * seed + (1/14) * 200 ≈ 213.265
        """
        n = 30
        p = [50_000.0] * n
        h = [p[i] + 100 for i in range(n)]
        l = [p[i] - 100 for i in range(n)]
        h[0] = 50_200.0   # first candle: wide range (TR[0] = 400)
        l[0] = 49_800.0

        df = _make_df(n, p, h, l)
        atr = enrich(df)["atr"]

        expected_seed = (400.0 + 200.0 * 13) / 14          # ≈ 214.2857
        expected_atr14 = (13 * expected_seed + 200.0) / 14  # ≈ 213.2653

        assert abs(atr.iloc[13] - expected_seed) < 0.001, (
            f"ATR[13] (SMA seed) should be {expected_seed:.4f}, got {atr.iloc[13]:.4f}"
        )
        assert abs(atr.iloc[14] - expected_atr14) < 0.001, (
            f"ATR[14] should be {expected_atr14:.4f}, got {atr.iloc[14]:.4f}"
        )

    def test_wilder_recurrence_matches_manual(self):
        """
        For random OHLCV data, manually apply Wilder's recurrence and check
        every ATR value matches enrich() output to within floating-point tolerance.
        """
        np.random.seed(42)
        n = 60
        prices = 50_000.0 + np.cumsum(np.random.randn(n) * 200)
        hl = np.abs(np.random.randn(n) * 50) + 80
        df = _make_df(n, prices, prices + hl, prices - hl)
        enriched = enrich(df)

        # Compute TR manually: max(H-L, |H-prev_C|, |L-prev_C|)
        prev_c = df["close"].shift(1)
        tr = pd.concat([
            df["high"] - df["low"],
            (df["high"] - prev_c).abs(),
            (df["low"]  - prev_c).abs(),
        ], axis=1).max(axis=1)

        # Wilder's seed = SMA of first 14 TR values (indices 0..13)
        seed = tr.iloc[:14].mean()
        manual = [seed]
        for i in range(14, n):
            manual.append((manual[-1] * 13 + tr.iloc[i]) / 14)

        # enriched["atr"].iloc[13] == seed; iloc[14] == manual[1]; etc.
        enriched_atr = enriched["atr"].iloc[13:].values
        for bar, (expected, actual) in enumerate(zip(manual, enriched_atr)):
            assert abs(expected - actual) < 0.001, (
                f"ATR mismatch at bar {bar + 13}: "
                f"Wilder's manual={expected:.4f}, enrich()={actual:.4f}"
            )

    def test_adjust_false_differs_from_adjust_true(self):
        """
        The Wilder's (SMA-seeded, adjust=False) implementation must differ from
        a naive adjust=True EWM for the first ~30 bars. This confirms we are NOT
        using the biased adjust=True default.
        """
        np.random.seed(7)
        n = 60
        prices = 50_000.0 + np.cumsum(np.random.randn(n) * 200)
        hl = np.abs(np.random.randn(n) * 60) + 100
        df = _make_df(n, prices, prices + hl, prices - hl)
        enriched = enrich(df)

        # Wrong (biased) ATR: adjust=True with no SMA seed
        prev_c = df["close"].shift(1)
        tr = pd.concat([
            df["high"] - df["low"],
            (df["high"] - prev_c).abs(),
            (df["low"]  - prev_c).abs(),
        ], axis=1).max(axis=1)
        wrong_atr = tr.ewm(alpha=1 / 14, adjust=True).mean()

        correct_atr = enriched["atr"]
        # Compare bars 14..29 (after warmup, before convergence)
        early_diff = (correct_atr.iloc[14:30] - wrong_atr.iloc[14:30]).abs()
        assert early_diff.max() > 0.1, (
            "Wilder's (SMA seed, adjust=False) should differ from adjust=True for early bars. "
            f"Max difference was only {early_diff.max():.4f}"
        )

    def test_atr_always_positive_after_warmup(self):
        """ATR must be strictly positive for all real price data after the first 13 bars."""
        np.random.seed(99)
        n = 300
        prices = 50_000.0 + np.cumsum(np.random.randn(n) * 100)
        hl = np.abs(np.random.randn(n) * 40) + 50
        df = _make_df(n, prices, prices + hl, prices - hl)
        atr = enrich(df)["atr"].iloc[13:]
        assert not atr.isna().any(), "ATR should not be NaN after warmup"
        assert (atr > 0).all(), "ATR must always be positive"


class TestRSIParity:
    def test_rsi_bounded(self):
        """RSI must stay in [0, 100] after warmup."""
        np.random.seed(3)
        n = 200
        prices = 50_000.0 + np.cumsum(np.random.randn(n) * 100)
        hl = 100.0
        df = _make_df(n, prices, prices + hl, prices - hl)
        rsi = enrich(df)["rsi14"].dropna()
        assert (rsi >= 0).all() and (rsi <= 100).all(), (
            f"RSI out of bounds: min={rsi.min():.1f}, max={rsi.max():.1f}"
        )

    def test_rsi_strong_uptrend_high(self):
        """
        Deterministic uptrend: 2 up bars (+200 each), 1 down bar (-50), repeating.
        RS = (200*2/3) / (50*1/3) ≈ 8 → RSI ≈ 88.
        """
        n = 60
        prices = [50_000.0]
        for i in range(n - 1):
            prices.append(prices[-1] + (-50 if i % 3 == 2 else 200))
        prices = np.array(prices)
        df = _make_df(n, prices, prices + 50, prices - 50)
        rsi = enrich(df)["rsi14"].iloc[-1]
        assert not np.isnan(rsi), "RSI should not be NaN"
        assert rsi > 80, f"RSI should be > 80 in a strong uptrend with dips, got {rsi:.1f}"

    def test_rsi_strong_downtrend_low(self):
        """
        Deterministic downtrend: 2 down bars (-200 each), 1 up bar (+50), repeating.
        RS = (50*1/3) / (200*2/3) ≈ 0.125 → RSI ≈ 11.
        """
        n = 60
        prices = [50_000.0]
        for i in range(n - 1):
            prices.append(prices[-1] + (50 if i % 3 == 2 else -200))
        prices = np.array(prices)
        df = _make_df(n, prices, prices + 50, prices - 50)
        rsi = enrich(df)["rsi14"].iloc[-1]
        assert not np.isnan(rsi), "RSI should not be NaN"
        assert rsi < 20, f"RSI should be < 20 in a strong downtrend, got {rsi:.1f}"
