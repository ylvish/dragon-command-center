"""
sniper_scanner.py
Sniper S1–S32 and SC1–SC21 definitions and real-time signal scanner.
Compound signals (SC) combine two or more independent base conditions.
Simple signals (S) use streak direction + filters.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import pandas as pd

from utils import safe_float as _safe, eval_conds as _eval

try:
    from config import BANKROLL, KELLY_FRACTION
except ImportError:
    BANKROLL = 1000
    KELLY_FRACTION = 0.25


# ─── Sniper metadata ──────────────────────────────────────────────────────────

@dataclass
class Sniper:
    id:        str
    name:      str
    tf:        str      # '5m' | '15m' | '1h'
    direction: str      # 'UP' | 'DOWN'
    family:    str      # A | B | C | D
    wr:        float    # win rate
    n:         int      # sample count
    fires_pw:  float    # fires per week
    kelly_bet: int      # recommended bet ($)
    color:     str      # hex for UI


# ─── Helper functions ─────────────────────────────────────────────────────────

def _wilson_low(wr: float, n: int, z: float = 1.96) -> float:
    """Wilson score 95% CI lower bound for a win rate proportion."""
    if n == 0:
        return 0.0
    denom  = 1 + z * z / n
    centre = (wr + z * z / (2 * n)) / denom
    spread = z * math.sqrt(wr * (1 - wr) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - spread)


def _kb(wr: float, n: int) -> int:
    """Quarter-Kelly dollar bet.

    For n < 100 uses the Wilson 95% CI lower bound instead of the point
    estimate — avoids over-betting on thin samples.  Returns 0 when the CI
    lower bound crosses 50%.
    """
    wr_adj = _wilson_low(wr, n) if n < 100 else wr
    return int(BANKROLL * KELLY_FRACTION * max(0.0, 2 * wr_adj - 1))


SNIPERS: dict[str, Sniper] = {
    # ─── S1–S32: Simple Sniper Signals ────────────────────────────────────────
    # kelly_bet uses Wilson 95% CI lower bound for n < 100 — see _kb()

    # UP signals (Family A: Reversals)
    "S1":  Sniper("S1",  "Deep Bull Streak VWAP Undercut",     "15m", "UP", "A", 0.650, 143, 3.2, _kb(0.650, 143), "#58a6ff"),
    "S4":  Sniper("S4",  "1H Bear Panic RSI Neutral",           "1h",  "UP", "A", 0.657,  70, 2.3, _kb(0.657,  70), "#58a6ff"),
    "S5":  Sniper("S5",  "Monday Deep Oversold Bounce",         "1h",  "UP", "A", 0.655,  55, 1.6, _kb(0.655,  55), "#58a6ff"),
    "S7":  Sniper("S7",  "NY Session Bull Dip Reversal",        "1h",  "UP", "A", 0.642,  67, 1.8, _kb(0.642,  67), "#58a6ff"),
    "S8":  Sniper("S8",  "Wednesday VWAP Undercut Snap",        "1h",  "UP", "A", 0.649,  37, 1.0, _kb(0.649,  37), "#58a6ff"),
    "S12": Sniper("S12", "London Session VWAP Flush",           "15m", "UP", "A", 0.621, 124, 2.9, _kb(0.621, 124), "#58a6ff"),
    "S13": Sniper("S13", "Tuesday Bull Regime Dip",             "15m", "UP", "A", 0.626, 123, 3.0, _kb(0.626, 123), "#58a6ff"),
    "S15": Sniper("S15", "Above-50 BB Bounce Confluence",       "15m", "UP", "A", 0.639, 144, 3.7, _kb(0.639, 144), "#58a6ff"),
    "S16": Sniper("S16", "Bull Regime RSI Oversold Vol Play",   "15m", "UP", "A", 0.629, 205, 4.2, _kb(0.629, 205), "#58a6ff"),
    "S18": Sniper("S18", "Vol Spike ATR Contraction Reversal",  "15m", "UP", "A", 0.672,  58, 1.4, _kb(0.672,  58), "#58a6ff"),
    "S19": Sniper("S19", "1H Bull Regime Squeeze Break",        "1h",  "UP", "A", 0.667,  33, 0.9, _kb(0.667,  33), "#58a6ff"),
    "S24": Sniper("S24", "RSI Neutral VWAP Proximity BB",       "15m", "UP", "A", 0.632,  57, 1.3, _kb(0.632,  57), "#58a6ff"),
    "S26": Sniper("S26", "Dead Zone Bull Regime Reversal",      "1h",  "UP", "A", 0.632,  38, 1.0, _kb(0.632,  38), "#58a6ff"),
    "S28": Sniper("S28", "Friday VWAP Undercut 4+ Reds",        "15m", "UP", "A", 0.629,  97, 2.3, _kb(0.629,  97), "#58a6ff"),
    "S31": Sniper("S31", "Deep Oversold 5+ Red RSI Play",       "1h",  "UP", "A", 0.621,  29, 0.8, _kb(0.621,  29), "#58a6ff"),

    # DOWN signals (Family B: Fades)
    "S2":  Sniper("S2",  "Reversal Tuesday Above-50 Fade",      "15m", "DOWN", "B", 0.667,  93, 2.2, _kb(0.667,  93), "#ff6b35"),
    "S3":  Sniper("S3",  "NY Session VWAP Top Fade",            "15m", "DOWN", "B", 0.660,  97, 2.3, _kb(0.660,  97), "#ff6b35"),
    "S6":  Sniper("S6",  "1H Squeeze Breakout VWAP Fade",       "1h",  "DOWN", "B", 0.655,  58, 1.6, _kb(0.655,  58), "#ff6b35"),
    "S9":  Sniper("S9",  "Above-50 RSI Deep Exhaustion Fade",   "15m", "DOWN", "B", 0.631, 233, 5.4, _kb(0.631, 233), "#ff6b35"),
    "S10": Sniper("S10", "Extended 5+ Green Above-50 Exhaustion","15m","DOWN", "B", 0.635, 469, 9.8, _kb(0.635, 469), "#ff6b35"),
    "S11": Sniper("S11", "Bear Regime Above-50 Extended Fade",  "15m", "DOWN", "B", 0.633, 147, 3.5, _kb(0.633, 147), "#ff6b35"),
    "S17": Sniper("S17", "Extended Streak VWAP Top Vol Play",   "15m", "DOWN", "B", 0.645, 189, 4.4, _kb(0.645, 189), "#ff6b35"),
    "S20": Sniper("S20", "Dead Zone Above-50 Exhaustion Fade",  "1h",  "DOWN", "B", 0.650,  40, 1.1, _kb(0.650,  40), "#ff6b35"),
    "S21": Sniper("S21", "Thursday Above-50 Exhaustion Fade",   "1h",  "DOWN", "B", 0.649,  37, 1.0, _kb(0.649,  37), "#ff6b35"),
    "S22": Sniper("S22", "NY Afternoon Above-50 Fade",          "15m", "DOWN", "B", 0.637,  80, 1.9, _kb(0.637,  80), "#ff6b35"),
    "S23": Sniper("S23", "NY Session Above-50 Exhaustion",      "15m", "DOWN", "B", 0.635, 107, 2.5, _kb(0.635, 107), "#ff6b35"),
    "S25": Sniper("S25", "Wednesday VWAP Top Extended Fade",    "1h",  "DOWN", "B", 0.632,  57, 1.5, _kb(0.632,  57), "#ff6b35"),
    "S27": Sniper("S27", "Extended 5+ Green VWAP Fade",         "1h",  "DOWN", "B", 0.630,  46, 1.2, _kb(0.630,  46), "#ff6b35"),
    "S29": Sniper("S29", "Thursday Extended Streak VWAP Fade",  "15m", "DOWN", "B", 0.628, 137, 3.2, _kb(0.628, 137), "#ff6b35"),
    "S30": Sniper("S30", "Thursday VWAP Top 4+ Green Fade",     "1h",  "DOWN", "B", 0.623,  53, 1.4, _kb(0.623,  53), "#ff6b35"),
    # ─── SC1–SC21: Compound Confluence Signals (Family D) ──────────────────────

    "SC1":  Sniper("SC1",  "BB+RSI+MA Confluence Breakout",           "5m",  "UP", "D", 0.667, 162, 2.9, _kb(0.667, 162), "#c77dff"),
    "SC2":  Sniper("SC2",  "Vol Spike RSI Capitulation Reversal",     "5m",  "UP", "D", 0.667,  24, 0.5, _kb(0.667,  24), "#c77dff"),
    "SC3":  Sniper("SC3",  "BB Bull Streak MA Dbl Touch Confluence",  "5m",  "UP", "D", 0.663,  83, 1.5, _kb(0.663,  83), "#c77dff"),
    "SC5":  Sniper("SC5",  "Low Vol ATR + MA Dbl Touch Confluence",   "15m", "UP", "D", 0.655,  29, 0.7, _kb(0.655,  29), "#c77dff"),
    "SC6":  Sniper("SC6",  "BB Asian Low Sweep Confluence",           "5m",  "UP", "D", 0.655,  55, 1.2, _kb(0.655,  55), "#c77dff"),
    "SC7":  Sniper("SC7",  "Asian + Swing Low Sweep Confluence",      "1h",  "UP", "D", 0.653, 101, 2.2, _kb(0.653, 101), "#c77dff"),
    "SC8":  Sniper("SC8",  "Vol Spike + ATR Capitulation Confluence", "5m",  "UP", "D", 0.652,  23, 0.5, _kb(0.652,  23), "#c77dff"),
    "SC9":  Sniper("SC9",  "BB RSI Swing Low Sweep Confluence",       "5m",  "UP", "D", 0.650,  20, 0.4, _kb(0.650,  20), "#c77dff"),
    "SC10": Sniper("SC10", "Above BB Bear RSI Extended Confluence",   "15m", "DOWN", "D", 0.647,  51, 1.2, _kb(0.647,  51), "#c77dff"),
    "SC11": Sniper("SC11", "Above-50 BB ATR Confluence",              "15m", "UP", "D", 0.644,  90, 2.1, _kb(0.644,  90), "#c77dff"),
    "SC12": Sniper("SC12", "BB Low Vol ATR Confluence",               "15m", "UP", "D", 0.641, 106, 2.4, _kb(0.641, 106), "#c77dff"),
    "SC13": Sniper("SC13", "Bear Vol Extended Streak Confluence",     "15m", "DOWN", "D", 0.641,  64, 1.5, _kb(0.641,  64), "#c77dff"),
    "SC14": Sniper("SC14", "Above-50 BB Streak Confluence",           "15m", "UP", "D", 0.639, 144, 3.3, _kb(0.639, 144), "#c77dff"),
    "SC15": Sniper("SC15", "RSI ATR Swing Low Confluence",            "5m",  "UP", "D", 0.636,  22, 0.5, _kb(0.636,  22), "#c77dff"),
    "SC16": Sniper("SC16", "RSI MA Dbl Touch Confluence",             "15m", "UP", "D", 0.636,  99, 2.3, _kb(0.636,  99), "#c77dff"),
    "SC17": Sniper("SC17", "BB RSI Vol Spike Confluence",             "5m",  "UP", "D", 0.633,  60, 1.3, _kb(0.633,  60), "#c77dff"),
    "SC18": Sniper("SC18", "BB Low Vol Streak Confluence",            "15m", "UP", "D", 0.630, 243, 5.6, _kb(0.630, 243), "#c77dff"),
    "SC19": Sniper("SC19", "RSI Low Vol Streak Confluence",           "15m", "UP", "D", 0.629, 205, 4.7, _kb(0.629, 205), "#c77dff"),
    "SC20": Sniper("SC20", "Above BB Asian High Sweep Confluence",    "15m", "DOWN", "D", 0.625,  32, 0.7, _kb(0.625,  32), "#c77dff"),
    "SC21": Sniper("SC21", "Above-50 BB Streak Confluence",           "1h",  "UP", "D", 0.620,  50, 1.3, _kb(0.620,  50), "#c77dff"),
}


def check_sniper(sid: str, row: pd.Series) -> tuple[bool, dict[str, bool]]:
    """
    Evaluate a single Sniper against the last closed candle.
    Returns (fired, {condition_name: bool}).
    """
    # Extract all values
    streak = _safe(row.get("streak"))
    vratio = _safe(row.get("vratio"))
    vrank = _safe(row.get("vrank"))
    vwapd = _safe(row.get("vwapd"))
    bull = _safe(row.get("bull"))
    above50 = _safe(row.get("above50"))
    rsi14 = _safe(row.get("rsi14"))
    pctb = _safe(row.get("pctb"))
    bw = _safe(row.get("bw"))
    bwmin = _safe(row.get("bwmin"))
    atr = _safe(row.get("atr"))
    atr_prev5 = _safe(row.get("atr_prev5"))
    atr_mean14 = _safe(row.get("atr_mean14"))
    dow = _safe(row.get("dow"))
    session = row.get("session", "")
    close = _safe(row.get("close"))
    ma200 = _safe(row.get("ma200"))
    ma50 = _safe(row.get("ma50"))
    # V2 new indicators
    vol_spike_big_dn = _safe(row.get("vol_spike_big_dn"))
    ma_dbl_touch_below = _safe(row.get("ma_dbl_touch_below"))
    atr_fake_brkdn = _safe(row.get("atr_fake_brkdn"))
    asian_high = _safe(row.get("asian_high"))
    asian_low = _safe(row.get("asian_low"))
    asian_low_swept = _safe(row.get("asian_low_swept"))
    asian_high_swept = _safe(row.get("asian_high_swept"))
    swing_low_5 = _safe(row.get("swing_low_5"))
    swing_low_5_swept = _safe(row.get("swing_low_5_swept"))
    swing_low_20_swept = _safe(row.get("swing_low_20_swept"))

    # Helper booleans
    vol_low = vrank is not None and vrank < 30
    vol_med = vratio is not None and 0.7 <= vratio <= 1.5
    rsi_3040 = rsi14 is not None and 30 <= rsi14 < 40
    rsi_5060 = rsi14 is not None and 50 <= rsi14 < 60
    rsi_6070 = rsi14 is not None and 60 <= rsi14 < 70
    bb_squeeze = bw is not None and bwmin is not None and bw <= bwmin
    # Gate VWAP conditions on vwap_valid: VWAP needs ≥1h of bars to be meaningful.
    # First UTC hour (00:00–00:59) VWAP is computed from too few candles — wild swings.
    _vwap_ok = _safe(row.get("vwap_valid")) == 1
    vwap_above = _vwap_ok and vwapd is not None and vwapd > 0.001
    vwap_below = _vwap_ok and vwapd is not None and vwapd < -0.001
    vwap_near  = _vwap_ok and vwapd is not None and abs(vwapd) <= 0.001
    sess_ny = session in ['ny_open', 'ny']
    sess_london = session in ['lon_open', 'london']
    sess_dead = session == 'dead'
    sess_ny_aft = session == 'ny_aft'
    dow_mon = dow is not None and int(dow) == 0
    dow_tue = dow is not None and int(dow) == 1
    dow_wed = dow is not None and int(dow) == 2
    dow_thu = dow is not None and int(dow) == 3
    dow_fri = dow is not None and int(dow) == 4

    # ─── S1–S32: Simple Sniper Signals ────────────────────────────────────────

    # S1: 15m UP | streak >= 5 + vol_low + vwap_below
    if sid == 'S1':
        return _eval({
            'streak >= 5': streak is not None and streak >= 5,
            'vol rank < 30th pct': vol_low,
            'price below VWAP': vwap_below,
        })

    # S2: 15m DOWN | streak >= 4 + vol_low + above50 + dow==Tue
    if sid == 'S2':
        return _eval({
            '4+ green candles': streak is not None and streak >= 4,
            'vol rank < 30th pct': vol_low,
            'price above MA50': above50 is not None and above50 == 1,
            'Tuesday': dow_tue,
        })

    # S3: 15m DOWN | streak >= 4 + vol_low + vwap_above + sess_ny
    if sid == 'S3':
        return _eval({
            '4+ green candles': streak is not None and streak >= 4,
            'vol rank < 30th pct': vol_low,
            'price above VWAP': vwap_above,
            'NY session': sess_ny,
        })

    # S4: 1h UP | streak <= -4 + vol_low + bull + rsi_5060
    if sid == 'S4':
        return _eval({
            '4+ red candles': streak is not None and streak <= -4,
            'vol rank < 30th pct': vol_low,
            'bull regime': bull is not None and bull == 1,
            'RSI 50–60': rsi_5060,
        })

    # S5: 1h UP | streak <= -3 + rsi_3040 + dow==Mon
    if sid == 'S5':
        return _eval({
            '3+ red candles': streak is not None and streak <= -3,
            'RSI 30–40': rsi_3040,
            'Monday': dow_mon,
        })

    # S6: 1h DOWN | streak >= 4 + vol_low + vwap_above + bb_squeeze
    if sid == 'S6':
        return _eval({
            '4+ green candles': streak is not None and streak >= 4,
            'vol rank < 30th pct': vol_low,
            'price above VWAP': vwap_above,
            'BB squeeze': bb_squeeze,
        })

    # S7: 1h UP | streak <= -4 + vol_low + bull + sess_ny
    if sid == 'S7':
        return _eval({
            '4+ red candles': streak is not None and streak <= -4,
            'vol rank < 30th pct': vol_low,
            'bull regime': bull is not None and bull == 1,
            'NY session': sess_ny,
        })

    # S8: 1h UP | streak <= -3 + vol_low + vwap_below + dow==Wed
    if sid == 'S8':
        return _eval({
            '3+ red candles': streak is not None and streak <= -3,
            'vol rank < 30th pct': vol_low,
            'price below VWAP': vwap_below,
            'Wednesday': dow_wed,
        })

    # S9: 15m DOWN | streak >= 3 + vol_low + above50 + rsi_6070
    if sid == 'S9':
        return _eval({
            '3+ green candles': streak is not None and streak >= 3,
            'vol rank < 30th pct': vol_low,
            'price above MA50': above50 is not None and above50 == 1,
            'RSI 60–70': rsi_6070,
        })

    # S10: 15m DOWN | streak >= 5 + vol_low + above50
    if sid == 'S10':
        return _eval({
            '5+ green candles': streak is not None and streak >= 5,
            'vol rank < 30th pct': vol_low,
            'price above MA50': above50 is not None and above50 == 1,
        })

    # S11: 15m DOWN | streak >= 5 + vol_low + bull==0 + above50
    if sid == 'S11':
        return _eval({
            '5+ green candles': streak is not None and streak >= 5,
            'vol rank < 30th pct': vol_low,
            'bear regime': bull is not None and bull == 0,
            'price above MA50': above50 is not None and above50 == 1,
        })

    # S12: 15m UP | streak <= -4 + vol_low + vwap_below + sess_london
    if sid == 'S12':
        return _eval({
            '4+ red candles': streak is not None and streak <= -4,
            'vol rank < 30th pct': vol_low,
            'price below VWAP': vwap_below,
            'London session': sess_london,
        })

    # S13: 15m UP | streak <= -4 + vol_low + bull + dow==Tue
    if sid == 'S13':
        return _eval({
            '4+ red candles': streak is not None and streak <= -4,
            'vol rank < 30th pct': vol_low,
            'bull regime': bull is not None and bull == 1,
            'Tuesday': dow_tue,
        })

    # S15: 15m UP | pctb < 0 + above50 + streak <= -2
    if sid == 'S15':
        return _eval({
            'price below lower BB': pctb is not None and pctb < 0,
            'price above MA50': above50 is not None and above50 == 1,
            '2+ red candles': streak is not None and streak <= -2,
        })

    # S16: 15m UP | bull + rsi14 < 40 + vol_low + streak <= -3
    if sid == 'S16':
        return _eval({
            'bull regime': bull is not None and bull == 1,
            'RSI < 40': rsi14 is not None and rsi14 < 40,
            'vol rank < 30th pct': vol_low,
            '3+ red candles': streak is not None and streak <= -3,
        })

    # S17: 15m DOWN | streak >= 5 + vwap_above + vratio 0.7-1.5
    if sid == 'S17':
        return _eval({
            '5+ green candles': streak is not None and streak >= 5,
            'price above VWAP': vwap_above,
            'normal volume': vol_med,
        })

    # S18: 15m UP | vol_spike_big_dn + atr_fake_brkdn
    if sid == 'S18':
        return _eval({
            'vol spike + big dn': vol_spike_big_dn is not None and vol_spike_big_dn == 1,
            'ATR fake breakdown': atr_fake_brkdn is not None and atr_fake_brkdn == 1,
        })

    # S19: 1h UP | streak <= -3 + vol_low + bull + bb_squeeze
    if sid == 'S19':
        return _eval({
            '3+ red candles': streak is not None and streak <= -3,
            'vol rank < 30th pct': vol_low,
            'bull regime': bull is not None and bull == 1,
            'BB squeeze': bb_squeeze,
        })

    # S20: 1h DOWN | streak >= 3 + vol_low + above50 + sess_dead
    if sid == 'S20':
        return _eval({
            '3+ green candles': streak is not None and streak >= 3,
            'vol rank < 30th pct': vol_low,
            'price above MA50': above50 is not None and above50 == 1,
            'dead zone': sess_dead,
        })

    # S21: 1h DOWN | streak >= 3 + vol_low + above50 + dow==Thu
    if sid == 'S21':
        return _eval({
            '3+ green candles': streak is not None and streak >= 3,
            'vol rank < 30th pct': vol_low,
            'price above MA50': above50 is not None and above50 == 1,
            'Thursday': dow_thu,
        })

    # S22: 15m DOWN | streak >= 3 + vol_low + above50 + sess_ny_aft
    if sid == 'S22':
        return _eval({
            '3+ green candles': streak is not None and streak >= 3,
            'vol rank < 30th pct': vol_low,
            'price above MA50': above50 is not None and above50 == 1,
            'NY afternoon': sess_ny_aft,
        })

    # S23: 15m DOWN | streak >= 3 + vol_low + above50 + sess_ny
    if sid == 'S23':
        return _eval({
            '3+ green candles': streak is not None and streak >= 3,
            'vol rank < 30th pct': vol_low,
            'price above MA50': above50 is not None and above50 == 1,
            'NY session': sess_ny,
        })

    # S24: 15m UP | rsi_3040 + vwap_near + pctb < 0
    if sid == 'S24':
        return _eval({
            'RSI 30–40': rsi_3040,
            'VWAP near': vwap_near,
            'price below lower BB': pctb is not None and pctb < 0,
        })

    # S25: 1h DOWN | streak >= 4 + vwap_above + dow==Wed
    if sid == 'S25':
        return _eval({
            '4+ green candles': streak is not None and streak >= 4,
            'price above VWAP': vwap_above,
            'Wednesday': dow_wed,
        })

    # S26: 1h UP | streak <= -3 + vol_low + bull + sess_dead
    if sid == 'S26':
        return _eval({
            '3+ red candles': streak is not None and streak <= -3,
            'vol rank < 30th pct': vol_low,
            'bull regime': bull is not None and bull == 1,
            'dead zone': sess_dead,
        })

    # S27: 1h DOWN | streak >= 5 + vwap_above
    if sid == 'S27':
        return _eval({
            '5+ green candles': streak is not None and streak >= 5,
            'price above VWAP': vwap_above,
        })

    # S28: 15m UP | streak <= -4 + vol_low + vwap_below + dow==Fri
    if sid == 'S28':
        return _eval({
            '4+ red candles': streak is not None and streak <= -4,
            'vol rank < 30th pct': vol_low,
            'price below VWAP': vwap_below,
            'Friday': dow_fri,
        })

    # S29: 15m DOWN | streak >= 4 + vol_low + vwap_above + dow==Thu
    if sid == 'S29':
        return _eval({
            '4+ green candles': streak is not None and streak >= 4,
            'vol rank < 30th pct': vol_low,
            'price above VWAP': vwap_above,
            'Thursday': dow_thu,
        })

    # S30: 1h DOWN | streak >= 4 + vol_low + vwap_above + dow==Thu
    if sid == 'S30':
        return _eval({
            '4+ green candles': streak is not None and streak >= 4,
            'vol rank < 30th pct': vol_low,
            'price above VWAP': vwap_above,
            'Thursday': dow_thu,
        })

    # S31: 1h UP | streak <= -5 + rsi_3040
    if sid == 'S31':
        return _eval({
            '5+ red candles': streak is not None and streak <= -5,
            'RSI 30–40': rsi_3040,
        })

    # ─── SC1–SC21: Compound Confluence Signals ────────────────────────────────

    # SC1: 5m UP | pctb<0 + (bull AND rsi<40) + ma_dbl_touch
    if sid == 'SC1':
        bb_below = pctb is not None and pctb < 0
        rsi_bull = (bull is not None and bull == 1) and (rsi14 is not None and rsi14 < 40)
        ma_dbl = ma_dbl_touch_below is not None and ma_dbl_touch_below == 1
        return _eval({
            'BB below lower': bb_below,
            'bull regime + RSI<40': rsi_bull,
            'MA double-touch below': ma_dbl,
        })

    # SC2: 5m UP | streak<=-3 + vol_spike_big_dn + rsi<40
    if sid == 'SC2':
        return _eval({
            '3+ red candles': streak is not None and streak <= -3,
            'vol spike + big dn': vol_spike_big_dn is not None and vol_spike_big_dn == 1,
            'RSI < 40': rsi14 is not None and rsi14 < 40,
        })

    # SC3: 5m UP | pctb<0 + (bull AND streak<=-3) + ma_dbl_touch
    if sid == 'SC3':
        bb_below = pctb is not None and pctb < 0
        bull_streak = (bull is not None and bull == 1) and (streak is not None and streak <= -3)
        ma_dbl = ma_dbl_touch_below is not None and ma_dbl_touch_below == 1
        return _eval({
            'BB below lower': bb_below,
            'bull regime + 3+ red': bull_streak,
            'MA double-touch below': ma_dbl,
        })

    # SC5: 15m UP | (vol_low AND streak<=-3) + atr_fake_brkdn + ma_dbl_touch
    if sid == 'SC5':
        vol_streak = vol_low and (streak is not None and streak <= -3)
        atr_fake = atr_fake_brkdn is not None and atr_fake_brkdn == 1
        ma_dbl = ma_dbl_touch_below is not None and ma_dbl_touch_below == 1
        return _eval({
            'low vol + 3+ red': vol_streak,
            'ATR fake breakdown': atr_fake,
            'MA double-touch below': ma_dbl,
        })

    # SC6: 5m UP | pctb<0 + asian_low_swept
    if sid == 'SC6':
        return _eval({
            'BB below lower': pctb is not None and pctb < 0,
            'Asian low swept': asian_low_swept is not None and asian_low_swept == 1,
        })

    # SC7: 1h UP | asian_low_swept + swing_low_20_swept
    if sid == 'SC7':
        return _eval({
            'Asian low swept': asian_low_swept is not None and asian_low_swept == 1,
            '20-bar swing low swept': swing_low_20_swept is not None and swing_low_20_swept == 1,
        })

    # SC8: 5m UP | (streak<=-3 AND vol_spike_big_dn) + atr_fake_brkdn
    if sid == 'SC8':
        streak_vol = (streak is not None and streak <= -3) and (vol_spike_big_dn is not None and vol_spike_big_dn == 1)
        atr_fake = atr_fake_brkdn is not None and atr_fake_brkdn == 1
        return _eval({
            '3+ red + vol spike': streak_vol,
            'ATR fake breakdown': atr_fake,
        })

    # SC9: 5m UP | pctb<0 + rsi<40 + swing_low_20_swept
    if sid == 'SC9':
        return _eval({
            'BB below lower': pctb is not None and pctb < 0,
            'RSI < 40': rsi14 is not None and rsi14 < 40,
            '20-bar swing low swept': swing_low_20_swept is not None and swing_low_20_swept == 1,
        })

    # SC10: 15m DOWN | pctb>1 + (bull==0 AND rsi>60) + streak>=4
    if sid == 'SC10':
        bb_above = pctb is not None and pctb > 1
        bear_rsi = (bull is not None and bull == 0) and (rsi14 is not None and rsi14 > 60)
        return _eval({
            'BB above upper': bb_above,
            'bear regime + RSI>60': bear_rsi,
            '4+ green candles': streak is not None and streak >= 4,
        })

    # SC11: 15m UP | pctb<0 + above50 + atr_fake_brkdn
    if sid == 'SC11':
        return _eval({
            'BB below lower': pctb is not None and pctb < 0,
            'price above MA50': above50 is not None and above50 == 1,
            'ATR fake breakdown': atr_fake_brkdn is not None and atr_fake_brkdn == 1,
        })

    # SC12: 15m UP | pctb<0 + vol_low + atr_fake_brkdn
    if sid == 'SC12':
        return _eval({
            'BB below lower': pctb is not None and pctb < 0,
            'vol rank < 30th pct': vol_low,
            'ATR fake breakdown': atr_fake_brkdn is not None and atr_fake_brkdn == 1,
        })

    # SC13: 15m DOWN | (streak>=4 AND vol_low) + (bull==0 AND streak>=3)
    if sid == 'SC13':
        streak_vol = (streak is not None and streak >= 4) and vol_low
        bear_streak = (bull is not None and bull == 0) and (streak is not None and streak >= 3)
        return _eval({
            '4+ green + low vol': streak_vol,
            'bear regime + 3+ green': bear_streak,
        })

    # SC14: 15m UP | pctb<0 + (above50 AND streak<=-2)
    if sid == 'SC14':
        bb_below = pctb is not None and pctb < 0
        above50_streak = (above50 is not None and above50 == 1) and (streak is not None and streak <= -2)
        return _eval({
            'BB below lower': bb_below,
            'Above-50 + 2+ red': above50_streak,
        })

    # SC15: 5m UP | rsi<40 + atr_fake_brkdn + swing_low_20_swept
    if sid == 'SC15':
        return _eval({
            'RSI < 40': rsi14 is not None and rsi14 < 40,
            'ATR fake breakdown': atr_fake_brkdn is not None and atr_fake_brkdn == 1,
            '20-bar swing low swept': swing_low_20_swept is not None and swing_low_20_swept == 1,
        })

    # SC16: 15m UP | rsi<40 + ma_dbl_touch
    if sid == 'SC16':
        return _eval({
            'RSI < 40': rsi14 is not None and rsi14 < 40,
            'MA double-touch below': ma_dbl_touch_below is not None and ma_dbl_touch_below == 1,
        })

    # SC17: 5m UP | pctb<0 + rsi<40 + vol_spike_big_dn
    if sid == 'SC17':
        return _eval({
            'BB below lower': pctb is not None and pctb < 0,
            'RSI < 40': rsi14 is not None and rsi14 < 40,
            'vol spike + big dn': vol_spike_big_dn is not None and vol_spike_big_dn == 1,
        })

    # SC18: 15m UP | pctb<0 + (vol_low AND streak<=-3)
    if sid == 'SC18':
        bb_below = pctb is not None and pctb < 0
        vol_streak = vol_low and (streak is not None and streak <= -3)
        return _eval({
            'BB below lower': bb_below,
            'low vol + 3+ red': vol_streak,
        })

    # SC19: 15m UP | rsi<40 + (vol_low AND streak<=-3)
    if sid == 'SC19':
        vol_streak = vol_low and (streak is not None and streak <= -3)
        return _eval({
            'RSI < 40': rsi14 is not None and rsi14 < 40,
            'low vol + 3+ red': vol_streak,
        })

    # SC20: 15m DOWN | pctb>1 + asian_high_swept
    if sid == 'SC20':
        return _eval({
            'BB above upper': pctb is not None and pctb > 1,
            'Asian high swept': asian_high_swept is not None and asian_high_swept == 1,
        })

    # SC21: 1h UP | pctb<0 + (above50 AND streak<=-2)
    if sid == 'SC21':
        bb_below = pctb is not None and pctb < 0
        above50_streak = (above50 is not None and above50 == 1) and (streak is not None and streak <= -2)
        return _eval({
            'BB below lower': bb_below,
            'Above-50 + 2+ red': above50_streak,
        })

    return False, {}


def scan_snipers(df: pd.DataFrame, tf: str) -> list[dict]:
    """
    Evaluate all Snipers for the given timeframe on the last closed candle.
    Returns list of fired signal dicts (empty if none fire).
    """
    if df is None or len(df) < 5:
        return []

    last   = df.iloc[-1]
    fired  = []

    for sid, sniper in SNIPERS.items():
        if sniper.tf != tf:
            continue
        is_fired, conds = check_sniper(sid, last)
        if is_fired:
            fired.append(_build_signal(sid, sniper, last, conds))

    return fired


def get_sniper_status(df: pd.DataFrame, tf: str) -> dict[str, dict]:
    """
    Return condition status for every Sniper of this timeframe.
    Used to drive the dashboard heat-map.
    """
    if df is None or len(df) < 5:
        return {}

    last   = df.iloc[-1]
    result = {}

    for sid, sniper in SNIPERS.items():
        if sniper.tf != tf:
            continue
        is_fired, conds = check_sniper(sid, last)
        met   = sum(1 for v in conds.values() if v)
        total = len(conds)
        result[sid] = {
            "fired":      is_fired,
            "met":        met,
            "total":      total,
            "pct":        round(met / total, 2) if total else 0,
            "conditions": conds,
        }

    return result


def _build_signal(sid: str, sniper: Sniper, row: pd.Series, conds: dict) -> dict:
    """Build a signal dict for WebSocket broadcast."""
    return {
        "sniper_id":   sid,
        "name":        sniper.name,
        "tf":          sniper.tf,
        "direction":   sniper.direction,
        "wr":          sniper.wr,
        "n":           sniper.n,
        "kelly_bet":   sniper.kelly_bet,
        "color":       sniper.color,
        "conditions":  conds,
        "price":       float(_safe(row.get("close")) or 0),
        "streak":      int(_safe(row.get("streak")) or 0),
        "rsi14":       round(float(_safe(row.get("rsi14")) or 0), 1),
        "vratio":      round(float(_safe(row.get("vratio")) or 0), 2),
        "vwapd":       round(float(_safe(row.get("vwapd")) or 0), 4),
        "atr":         round(float(_safe(row.get("atr")) or 0), 2),
        "session":     str(row.get("session", "")),
        "dow":         int(_safe(row.get("dow")) or 0),
    }


# Subset dicts for dashboard filtering
S_SNIPERS = {k: v for k, v in SNIPERS.items() if k.startswith('S') and not k.startswith('SC')}
SC_SNIPERS = {k: v for k, v in SNIPERS.items() if k.startswith('SC')}


def sync_from_csv(csv_path: str) -> int:
    """Update SNIPERS wr/n/kelly_bet in-place from backtest_summary_2024.csv.

    Reads wr_1h (stored as percentage) and n_1h from the CSV.
    Returns the number of strategies updated.
    """
    import csv as _csv
    from pathlib import Path
    if not Path(csv_path).exists():
        return 0
    updated = 0
    try:
        with open(csv_path, newline="") as fh:
            for row in _csv.DictReader(fh):
                sid = row.get("id", "").strip()
                if sid not in SNIPERS:
                    continue
                try:
                    new_wr = float(row["wr_1h"]) / 100.0
                    new_n  = int(float(row["n_1h"]))
                except (KeyError, ValueError, TypeError):
                    continue
                s = SNIPERS[sid]
                s.wr        = new_wr
                s.n         = new_n
                s.kelly_bet = _kb(new_wr, new_n)
                updated += 1
    except Exception:
        pass
    return updated
