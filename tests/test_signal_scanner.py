"""
Unit tests for signal_scanner.py — Dragon signal detection.

Strategy: For each Dragon, create a row that satisfies ALL conditions exactly,
assert it fires, then flip one condition and assert it doesn't fire.
"""
import pandas as pd
import pytest

from signal_scanner import DRAGONS, check_dragon


def _make_base_row(**overrides) -> pd.Series:
    """
    Create a base candle row with sensible defaults.
    Caller overrides specific fields to test different Dragons.
    """
    base = {
        "timestamp": 1620000000,
        "open": 60000.0,
        "high": 61000.0,
        "low": 59000.0,
        "close": 61000.0,
        "volume": 100.0,
        "streak": 0,
        "vratio": 0.6,   # < 0.7 (low volume)
        "vrank": 20.0,   # < 30 (bottom 30th percentile)
        "vwapd": 0.002,  # above VWAP
        "bull": 1.0,     # above MA200
        "above50": 1.0,  # above MA50
        "rsi14": 35.0,   # neutral
        "pctb": 0.5,     # mid-band
        "bw": 0.05,      # reasonable width
        "bwmin": 0.06,   # bw < bwmin (squeeze)
        "atr": 100.0,
        "atr_prev5": 120.0,  # atr < atr_prev5 (contracting)
        "atr_mean14": 80.0,  # atr > atr_mean14 * 1.1
        "dow": 2,        # Wednesday
        "session": "london",
        "vwap_valid": 1,     # mid-session — VWAP is established (required by D1, D3, D8)
        "rv_pct": 50.0,      # normal volatility regime (< 85 → not high_vol_regime → D1/D2 allowed)
    }
    base.update(overrides)
    return pd.Series(base)


class TestD1:
    """D1: 5m, DOWN, streak≥4, vol_low, vwapd>0.001, atr_contract"""

    def test_d1_fires(self):
        row = _make_base_row(
            streak=4,        # 4+ green
            vrank=20,        # vol_low (vrank < 30)
            vwapd=0.002,     # above VWAP
            atr=80,
            atr_prev5=120,   # atr < atr_prev5
        )
        fired, conds = check_dragon("D1", row)
        assert fired, f"D1 should fire. Conditions: {conds}"
        assert all(conds.values()), f"All conditions should be true: {conds}"

    def test_d1_no_streak(self):
        row = _make_base_row(streak=3, vrank=20, vwapd=0.002, atr=80, atr_prev5=120)
        fired, conds = check_dragon("D1", row)
        assert not fired, "D1 should not fire without 4+ streak"

    def test_d1_no_vol_low(self):
        row = _make_base_row(streak=4, vrank=50, vwapd=0.002, atr=80, atr_prev5=120)
        fired, conds = check_dragon("D1", row)
        assert not fired, "D1 should not fire without vol_low"

    def test_d1_no_vwapd(self):
        row = _make_base_row(streak=4, vrank=20, vwapd=0.0001, atr=80, atr_prev5=120)
        fired, conds = check_dragon("D1", row)
        assert not fired, "D1 should not fire without vwapd > 0.001"

    def test_d1_no_atr_contract(self):
        row = _make_base_row(streak=4, vrank=20, vwapd=0.002, atr=120, atr_prev5=100)
        fired, conds = check_dragon("D1", row)
        assert not fired, "D1 should not fire without atr < atr_prev5"


class TestD2:
    """D2: 5m, DOWN, streak≥4, vol_low, above50==1, atr_contract"""

    def test_d2_fires(self):
        row = _make_base_row(
            streak=4,
            vrank=20,
            above50=1.0,
            atr=80,
            atr_prev5=120,
        )
        fired, conds = check_dragon("D2", row)
        assert fired, f"D2 should fire. Conditions: {conds}"

    def test_d2_no_above50(self):
        row = _make_base_row(streak=4, vrank=20, above50=0.0, atr=80, atr_prev5=120)
        fired, conds = check_dragon("D2", row)
        assert not fired, "D2 should not fire without above50==1"


class TestD5:
    """D5: 15m, UP, streak≤-3, vol_low, bull==0, atr>atr_mean14*1.1"""

    def test_d5_fires(self):
        row = _make_base_row(
            streak=-3,
            vrank=20,
            bull=0.0,
            atr=100,
            atr_mean14=80,  # atr > atr_mean14 * 1.1 = 88
        )
        fired, conds = check_dragon("D5", row)
        assert fired, f"D5 should fire. Conditions: {conds}"

    def test_d5_no_streak(self):
        row = _make_base_row(streak=-2, vrank=20, bull=0.0, atr=100, atr_mean14=80)
        fired, conds = check_dragon("D5", row)
        assert not fired, "D5 should not fire with streak > -3"

    def test_d5_no_bull_regime(self):
        row = _make_base_row(streak=-3, vrank=20, bull=1.0, atr=100, atr_mean14=80)
        fired, conds = check_dragon("D5", row)
        assert not fired, "D5 should not fire when bull==1"


class TestD6:
    """D6: 1h, UP, streak≤-4, vol_low, bull==1, dow==3 (Thursday)"""

    def test_d6_fires(self):
        row = _make_base_row(
            streak=-4,
            vrank=20,
            bull=1.0,
            dow=3,  # Thursday
        )
        fired, conds = check_dragon("D6", row)
        assert fired, f"D6 should fire on Thursday. Conditions: {conds}"

    def test_d6_wrong_dow(self):
        row = _make_base_row(streak=-4, vrank=20, bull=1.0, dow=2)  # Wednesday
        fired, conds = check_dragon("D6", row)
        assert not fired, "D6 should only fire on Thursday (dow==3)"


class TestD7:
    """D7: 15m, UP, streak≤-4, vol_low, bull==1, 30≤rsi14<40"""

    def test_d7_fires(self):
        row = _make_base_row(
            streak=-4,
            vrank=20,
            bull=1.0,
            rsi14=35.0,
        )
        fired, conds = check_dragon("D7", row)
        assert fired, f"D7 should fire. Conditions: {conds}"

    def test_d7_rsi_too_low(self):
        row = _make_base_row(streak=-4, vrank=20, bull=1.0, rsi14=25.0)
        fired, conds = check_dragon("D7", row)
        assert not fired, "D7 should not fire with RSI < 30"

    def test_d7_rsi_too_high(self):
        row = _make_base_row(streak=-4, vrank=20, bull=1.0, rsi14=45.0)
        fired, conds = check_dragon("D7", row)
        assert not fired, "D7 should not fire with RSI >= 40"


class TestD8:
    """D8: 1h, UP, streak≤-3, vol_low, bull==1, vwapd<-0.001, dow==0 (Monday)"""

    def test_d8_fires(self):
        row = _make_base_row(
            streak=-3,
            vrank=20,
            bull=1.0,
            vwapd=-0.002,
            dow=0,  # Monday
        )
        fired, conds = check_dragon("D8", row)
        assert fired, f"D8 should fire on Monday. Conditions: {conds}"

    def test_d8_wrong_dow(self):
        row = _make_base_row(streak=-3, vrank=20, bull=1.0, vwapd=-0.002, dow=2)
        fired, conds = check_dragon("D8", row)
        assert not fired, "D8 should only fire on Monday (dow==0)"


class TestD9:
    """D9: 1h, DOWN, streak≥3, vol_low, bull==0, above50==1, 60≤rsi14<70"""

    def test_d9_fires(self):
        row = _make_base_row(
            streak=3,
            vrank=20,
            bull=0.0,
            above50=1.0,
            rsi14=65.0,
        )
        fired, conds = check_dragon("D9", row)
        assert fired, f"D9 should fire. Conditions: {conds}"

    def test_d9_rsi_boundary_low(self):
        row = _make_base_row(streak=3, vrank=20, bull=0.0, above50=1.0, rsi14=59.0)
        fired, conds = check_dragon("D9", row)
        assert not fired, "D9 should not fire with RSI < 60"

    def test_d9_rsi_boundary_high(self):
        row = _make_base_row(streak=3, vrank=20, bull=0.0, above50=1.0, rsi14=70.0)
        fired, conds = check_dragon("D9", row)
        assert not fired, "D9 should not fire with RSI >= 70"


class TestD10:
    """D10: 15m, UP, streak≤-3, vol_low, bull==1, pctb<0, rsi14<40"""

    def test_d10_fires(self):
        row = _make_base_row(
            streak=-3,
            vrank=20,
            bull=1.0,
            pctb=-0.1,  # below lower Bollinger Band
            rsi14=35.0,
        )
        fired, conds = check_dragon("D10", row)
        assert fired, f"D10 should fire. Conditions: {conds}"

    def test_d10_no_pctb_below(self):
        row = _make_base_row(streak=-3, vrank=20, bull=1.0, pctb=0.5, rsi14=35.0)
        fired, conds = check_dragon("D10", row)
        assert not fired, "D10 should not fire with pctb >= 0"

    def test_d10_rsi_boundary(self):
        row = _make_base_row(streak=-3, vrank=20, bull=1.0, pctb=-0.1, rsi14=40.0)
        fired, conds = check_dragon("D10", row)
        assert not fired, "D10 should not fire with RSI >= 40"


class TestD3:
    """D3: 15m, DOWN, streak≥4, vol_low, above50==1, vwapd<-0.001"""

    def test_d3_fires(self):
        row = _make_base_row(
            streak=4,
            vrank=20,
            above50=1.0,
            vwapd=-0.002,
        )
        fired, conds = check_dragon("D3", row)
        assert fired, f"D3 should fire. Conditions: {conds}"


class TestD4:
    """D4: 1h, DOWN, streak≥4, vol_low, above50==1, bw≤bwmin"""

    def test_d4_fires(self):
        row = _make_base_row(
            streak=4,
            vrank=20,
            above50=1.0,
            bw=0.05,
            bwmin=0.06,
        )
        fired, conds = check_dragon("D4", row)
        assert fired, f"D4 should fire. Conditions: {conds}"

    def test_d4_no_squeeze(self):
        row = _make_base_row(streak=4, vrank=20, above50=1.0, bw=0.08, bwmin=0.06)
        fired, conds = check_dragon("D4", row)
        assert not fired, "D4 should not fire without squeeze (bw > bwmin)"


class TestNoneHandling:
    """Test that None values are handled gracefully (don't crash, return False)"""

    def test_none_streak(self):
        row = _make_base_row(streak=None, vrank=20, vwapd=0.002, atr=80, atr_prev5=120)
        fired, conds = check_dragon("D1", row)
        assert not fired, "Should not fire with None streak"

    def test_none_vratio(self):
        row = _make_base_row(streak=4, vrank=None, vwapd=0.002, atr=80, atr_prev5=120)
        fired, conds = check_dragon("D1", row)
        assert not fired, "Should not fire with None vrank"

    def test_all_dragons_exist(self):
        """Sanity check: core Dragons D1–D10 are all defined"""
        for dragon_id in ["D1", "D2", "D3", "D4", "D5", "D6", "D7", "D8", "D9", "D10"]:
            assert dragon_id in DRAGONS, f"Dragon {dragon_id} not found"
