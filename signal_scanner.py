"""
signal_scanner.py
Dragon D1–D10 definitions and real-time signal scanner.
Each Dragon has explicit conditions derived from the strategy cards.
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
    BANKROLL = 1000      # default: $1000 account
    KELLY_FRACTION = 0.25  # quarter-Kelly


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
    estimate — avoids over-betting on thin samples where the true edge
    is highly uncertain.  Returns 0 when the CI lower bound crosses 50%.
    """
    wr_adj = _wilson_low(wr, n) if n < 100 else wr
    return int(BANKROLL * KELLY_FRACTION * max(0.0, 2 * wr_adj - 1))


# ─── Dragon metadata ──────────────────────────────────────────────────────────

@dataclass
class Dragon:
    id:        str
    name:      str
    tf:        str      # '5m' | '15m' | '1h'
    direction: str      # 'UP' | 'DOWN'
    family:    str      # A | B | C | D
    wr:        float    # 2024+ win rate
    n:         int      # 2024+ sample count
    kelly_bet: int      # recommended bet ($)
    color:     str      # hex for UI


DRAGONS: dict[str, Dragon] = {
    # wr and n sourced from 2024+ backtest (backtest_summary_2024.csv, wr_1h / n_1h)
    # kelly_bet uses Wilson 95% CI lower bound for n < 100 — see _kb()
    "D1":  Dragon("D1",  "Silent Green Exhaustion",      "5m",  "DOWN", "A", 0.530,  934, _kb(0.530,  934), "#ff6b35"),
    "D2":  Dragon("D2",  "Extended Above-50 Exhaustion", "5m",  "DOWN", "A", 0.525, 1235, _kb(0.525, 1235), "#ff6b35"),
    "D3":  Dragon("D3",  "Above-50 Bearish VWAP Trap",   "15m", "DOWN", "A", 0.579,   19, _kb(0.579,   19), "#ff6b35"),
    "D4":  Dragon("D4",  "Squeeze Exhaustion Fade",      "1h",  "DOWN", "A", 0.710,   31, _kb(0.710,   31), "#ff6b35"),
    "D5":  Dragon("D5",  "Bear Regime Panic Snap",       "15m", "UP",   "B", 0.476,   42, _kb(0.476,   42), "#00e5ff"),
    "D6":  Dragon("D6",  "Thursday Bull Dip Buy",        "1h",  "UP",   "B", 0.643,   14, _kb(0.643,   14), "#00e5ff"),
    "D7":  Dragon("D7",  "Bull Regime RSI Neutral Dip",  "15m", "UP",   "B", 0.585,   82, _kb(0.585,   82), "#00e5ff"),
    "D8":  Dragon("D8",  "Monday Bull Dip VWAP Reload",  "1h",  "UP",   "C", 0.611,   18, _kb(0.611,   18), "#69ff47"),
    "D9":  Dragon("D9",  "Bear Trend RSI Fade",          "1h",  "DOWN", "C", 0.667,   36, _kb(0.667,   36), "#69ff47"),
    "D10": Dragon("D10", "Triple Oversold Confluence",   "15m", "UP",   "D", 0.674,   46, _kb(0.674,   46), "#c77dff"),
    # ─── V2: Dragons D11–D18 (Capitulation family) ────────────────────────────
    "D11": Dragon("D11", "BB Breakdown Vol Capitulation",   "5m",  "UP",  "D", 0.545,  707, _kb(0.545,  707), "#c77dff"),
    "D12": Dragon("D12", "Bull BB Flush Low Vol",           "15m", "UP",  "D", 0.658,   73, _kb(0.658,   73), "#c77dff"),
    "D13": Dragon("D13", "1H Bull Capitulation Reload",      "1h",  "UP",  "D", 0.621,   29, _kb(0.621,   29), "#c77dff"),
    "D14": Dragon("D14", "15m RSI Zone Capitulation",       "15m", "UP",  "D", 0.523,  109, _kb(0.523,  109), "#c77dff"),
    "D15": Dragon("D15", "5m Extreme Oversold Capitulation", "5m",  "UP",  "D", 0.518,  307, _kb(0.518,  307), "#c77dff"),
    "D16": Dragon("D16", "Bull RSI Vol Spike Capitulation", "5m",  "UP",  "D", 0.557,  822, _kb(0.557,  822), "#c77dff"),
    "D18": Dragon("D18", "Bull RSI Deep Streak Low Vol",    "15m", "UP",  "D", 0.580,   88, _kb(0.580,   88), "#c77dff"),
}


# ─── Condition evaluator ──────────────────────────────────────────────────────

def check_dragon(did: str, row: pd.Series) -> tuple[bool, dict[str, bool]]:
    """
    Evaluate a single Dragon against the last closed candle.
    Returns (fired, {condition_name: bool}).
    All conditions must be True for the signal to fire.
    """
    streak     = _safe(row.get("streak"))
    vrank      = _safe(row.get("vrank"))
    rv_pct     = _safe(row.get("rv_pct"))
    vwapd      = _safe(row.get("vwapd"))
    bull       = _safe(row.get("bull"))
    above50    = _safe(row.get("above50"))
    rsi14      = _safe(row.get("rsi14"))
    pctb       = _safe(row.get("pctb"))
    bw         = _safe(row.get("bw"))
    bwmin      = _safe(row.get("bwmin"))
    atr        = _safe(row.get("atr"))
    atr_prev5  = _safe(row.get("atr_prev5"))
    atr_mean14 = _safe(row.get("atr_mean14"))
    dow        = _safe(row.get("dow"))   # 0=Mon … 6=Sun
    vwap_valid = _safe(row.get("vwap_valid"))  # 0 during first UTC hour, 1 after
    # V2 new indicators (D11–D18)
    vol_spike_big_dn   = _safe(row.get("vol_spike_big_dn"))
    ma_dbl_touch_below = _safe(row.get("ma_dbl_touch_below"))

    # Derived booleans
    # vol_low: use percentile rank of volume (bottom 30th percentile) instead of ratio
    vol_low      = vrank is not None and vrank < 30
    atr_contract = (atr is not None and atr_prev5 is not None
                    and atr < atr_prev5)
    atr_high     = (atr is not None and atr_mean14 is not None
                    and atr > atr_mean14 * 1.1)
    # high_vol_regime: suppress low-entropy exhaustion trades in panic conditions
    # rv_pct > 85 = 85th percentile realized volatility (extreme regime)
    # rv_pct is None for the first 220 bars (needs 20 for rv20 + 200 for rank).
    # Treat NaN rv_pct as "regime unknown" → gate blocks the signal (conservative).
    high_vol_regime = rv_pct is None or rv_pct > 85

    _conds_map: dict[str, dict[str, bool]] = {
        # D1: 5m  4+ greens, low vol, above VWAP, ATR contracting → DOWN
        # Gated: suppress in high-volatility regimes (panic moves don't exhaust cleanly)
        "D1": {
            "4+ green candles":       streak is not None and streak >= 4,
            "vol rank < 30th pct":    vol_low,
            "price above VWAP":       vwapd is not None and vwapd > 0.001,
            "ATR contracting":        atr_contract,
            "not high-vol regime":    not high_vol_regime,
            "VWAP established (>1h)": vwap_valid is not None and vwap_valid == 1,
        },
        # D2: 5m  4+ greens, low vol, above MA50, ATR contracting → DOWN
        # Gated: suppress in high-volatility regimes
        "D2": {
            "4+ green candles":    streak is not None and streak >= 4,
            "vol rank < 30th pct": vol_low,
            "price above MA50":    above50 is not None and above50 == 1,
            "ATR contracting":     atr_contract,
            "not high-vol regime": not high_vol_regime,
        },
        # D3: 15m 4+ greens, low vol, above MA50, below VWAP → DOWN
        "D3": {
            "4+ green candles":       streak is not None and streak >= 4,
            "vol rank < 30th pct":    vol_low,
            "price above MA50":       above50 is not None and above50 == 1,
            "price below VWAP":       vwapd is not None and vwapd < -0.001,
            "VWAP established (>1h)": vwap_valid is not None and vwap_valid == 1,
        },
        # D4: 1h  4+ greens, low vol, above MA50, BB squeeze → DOWN
        "D4": {
            "4+ green candles":    streak is not None and streak >= 4,
            "vol rank < 30th pct": vol_low,
            "price above MA50":    above50 is not None and above50 == 1,
            "BB squeeze (bw≤min)": bw is not None and bwmin is not None and bw <= bwmin,
        },
        # D5: 15m 3+ reds, low vol, bear regime, HIGH ATR → UP
        "D5": {
            "3+ red candles":       streak is not None and streak <= -3,
            "vol rank < 30th pct":  vol_low,
            "bear regime (<MA200)": bull is not None and bull == 0,
            "ATR elevated":         atr_high,
        },
        # D6: 1h  4+ reds, low vol, bull regime, Thursday → UP
        "D6": {
            "4+ red candles":       streak is not None and streak <= -4,
            "vol rank < 30th pct":  vol_low,
            "bull regime (>MA200)": bull is not None and bull == 1,
            "Thursday only":        dow is not None and int(dow) == 3,
        },
        # D7: 15m 4+ reds, low vol, bull regime, RSI 30–40 → UP
        "D7": {
            "4+ red candles":       streak is not None and streak <= -4,
            "vol rank < 30th pct":  vol_low,
            "bull regime (>MA200)": bull is not None and bull == 1,
            "RSI 30–40":            rsi14 is not None and 30 <= rsi14 < 40,
        },
        # D8: 1h  3+ reds, low vol, bull regime, below VWAP, Monday → UP
        "D8": {
            "3+ red candles":         streak is not None and streak <= -3,
            "vol rank < 30th pct":    vol_low,
            "bull regime (>MA200)":   bull is not None and bull == 1,
            "price below VWAP":       vwapd is not None and vwapd < -0.001,
            "Monday only":            dow is not None and int(dow) == 0,
            "VWAP established (>1h)": vwap_valid is not None and vwap_valid == 1,
        },
        # D9: 1h  3+ greens, low vol, bear regime, above MA50, RSI 60–70 → DOWN
        "D9": {
            "3+ green candles":     streak is not None and streak >= 3,
            "vol rank < 30th pct":  vol_low,
            "bear regime (<MA200)": bull is not None and bull == 0,
            "price above MA50":     above50 is not None and above50 == 1,
            "RSI 60–70":            rsi14 is not None and 60 <= rsi14 < 70,
        },
        # D10: 15m 3+ reds, low vol, bull regime, BB below lower, RSI<40 → UP
        "D10": {
            "3+ red candles":       streak is not None and streak <= -3,
            "vol rank < 30th pct":  vol_low,
            "bull regime (>MA200)": bull is not None and bull == 1,
            "price below lower BB": pctb is not None and pctb < 0,
            "RSI < 40":             rsi14 is not None and rsi14 < 40,
        },
        # ── V2: Dragons D11–D18 (Capitulation Reversals) ──────────────────────
        # D11: 5m  BB below, bull, 3+ reds, vol spike → UP
        "D11": {
            "price below lower BB": pctb is not None and pctb < 0,
            "bull regime (>MA200)": bull is not None and bull == 1,
            "3+ red candles":       streak is not None and streak <= -3,
            "vol spike + big dn":   vol_spike_big_dn is not None and vol_spike_big_dn == 1,
        },
        # D12: 15m bull BB flush, low vol → UP
        "D12": {
            "price below lower BB": pctb is not None and pctb < 0,
            "bull regime (>MA200)": bull is not None and bull == 1,
            "3+ red candles":       streak is not None and streak <= -3,
            "vol rank < 30th pct":  vol_low,
        },
        # D13: 1h capitulation triple fire → UP
        # Differentiated: bull regime required — hourly capitulation only fires in uptrend
        "D13": {
            "3+ red candles":       streak is not None and streak <= -3,
            "bull regime (>MA200)": bull is not None and bull == 1,
            "vol spike + big dn":   vol_spike_big_dn is not None and vol_spike_big_dn == 1,
            "MA dbl touch below":   ma_dbl_touch_below is not None and ma_dbl_touch_below == 1,
            "RSI < 40":             rsi14 is not None and rsi14 < 40,
        },
        # D14: 15m capitulation triple fire → UP
        # Differentiated: RSI tightened to 30–40 (confirms oversold without being extreme)
        "D14": {
            "3+ red candles":     streak is not None and streak <= -3,
            "vol spike + big dn": vol_spike_big_dn is not None and vol_spike_big_dn == 1,
            "MA dbl touch below": ma_dbl_touch_below is not None and ma_dbl_touch_below == 1,
            "RSI 30–40":          rsi14 is not None and 30 <= rsi14 < 40,
        },
        # D15: 5m capitulation triple fire → UP  (4+ reds + RSI < 30)
        # D14 fires on RSI 30–40 (moderate); D15 fires on RSI < 30 (deep) — mutually exclusive.
        "D15": {
            "4+ red candles":     streak is not None and streak <= -4,
            "vol spike + big dn": vol_spike_big_dn is not None and vol_spike_big_dn == 1,
            "MA dbl touch below": ma_dbl_touch_below is not None and ma_dbl_touch_below == 1,
            "RSI < 30":           rsi14 is not None and rsi14 < 30,
        },
        # D16: 5m bull RSI vol spike → UP
        "D16": {
            "3+ red candles":       streak is not None and streak <= -3,
            "bull regime (>MA200)": bull is not None and bull == 1,
            "RSI < 40":             rsi14 is not None and rsi14 < 40,
            "vol spike + big dn":   vol_spike_big_dn is not None and vol_spike_big_dn == 1,
        },
        # D18: 15m bull RSI deep streak low vol → UP
        "D18": {
            "4+ red candles":       streak is not None and streak <= -4,
            "bull regime (>MA200)": bull is not None and bull == 1,
            "RSI < 40":             rsi14 is not None and rsi14 < 40,
            "vol rank < 30th pct":  vol_low,
        },
    }
    if did not in _conds_map:
        return False, {}
    return _eval(_conds_map[did])


# ─── Public scanner functions ─────────────────────────────────────────────────

def scan_dragons(df: pd.DataFrame, tf: str) -> list[dict]:
    """
    Evaluate all Dragons for the given timeframe on the last closed candle.
    Returns list of fired signal dicts (empty if none fire).
    """
    if df is None or len(df) < 5:
        return []

    last   = df.iloc[-1]
    fired  = []

    for did, dragon in DRAGONS.items():
        if dragon.tf != tf:
            continue
        is_fired, conds = check_dragon(did, last)
        if is_fired:
            fired.append(_build_signal(did, dragon, last, conds))

    return fired


def get_dragon_status(df: pd.DataFrame, tf: str) -> dict[str, dict]:
    """
    Return condition status for every Dragon of this timeframe.
    Used to drive the dashboard card heat-map without requiring a signal to fire.
    """
    if df is None or len(df) < 5:
        return {}

    last   = df.iloc[-1]
    result = {}

    for did, dragon in DRAGONS.items():
        if dragon.tf != tf:
            continue
        is_fired, conds = check_dragon(did, last)
        met   = sum(1 for v in conds.values() if v)
        total = len(conds)
        result[did] = {
            "fired":      is_fired,
            "met":        met,
            "total":      total,
            "pct":        round(met / total, 2) if total else 0,
            "conditions": conds,
        }

    return result


def _build_signal(did: str, dragon: Dragon, row: pd.Series, conds: dict) -> dict:
    # Apply tiered fractional Kelly based on sample size.
    # dragon.kelly_bet is already at 25% Kelly (via _kb()).
    # For n < 50, the 95% CI on WR spans ~40pp — halve it again to ~12.5%.
    # For n < 100 but >= 50, CI spans ~25pp — keep at 25% with a warning flag.
    # For n >= 100, distribution is reasonably converged — keep at 25%.
    if dragon.n < 50:
        kelly = max(1, dragon.kelly_bet // 2)
        kelly_warning = True
    else:
        kelly = dragon.kelly_bet
        kelly_warning = dragon.n < 100

    return {
        "dragon_id":  did,
        "name":       dragon.name,
        "tf":         dragon.tf,
        "direction":  dragon.direction,
        "wr":         dragon.wr,
        "n":          dragon.n,
        "kelly_bet":  kelly,
        "kelly_warning": kelly_warning,
        "color":      dragon.color,
        "conditions": conds,
        "price":      float(_safe(row.get("close")) or 0),
        "streak":     int(_safe(row.get("streak")) or 0),
        "rsi14":      round(float(_safe(row.get("rsi14")) or 0), 1),
        "vratio":     round(float(_safe(row.get("vratio")) or 0), 2),
        "vwapd":      round(float(_safe(row.get("vwapd")) or 0), 4),
        "atr":        round(float(_safe(row.get("atr")) or 0), 2),
        "session":    str(row.get("session", "")),
        "dow":        int(_safe(row.get("dow")) or 0),
    }


def signal_strength_score(did: str, row: pd.Series) -> float:
    """
    Compute a 0–100 signal strength score.
    Measures how deep into each condition a signal is (0–1 per condition),
    then averages across all conditions.
    """
    if did.startswith('S'):
        from sniper_scanner import check_sniper
        _, conds = check_sniper(did, row)
    else:
        _, conds = check_dragon(did, row)
    if not conds:
        return 0.0

    streak           = _safe(row.get("streak"))
    vrank            = _safe(row.get("vrank"))
    vwapd            = _safe(row.get("vwapd"))
    rsi14            = _safe(row.get("rsi14"))
    pctb             = _safe(row.get("pctb"))
    atr              = _safe(row.get("atr"))
    atr_prev5        = _safe(row.get("atr_prev5"))
    atr_mean14       = _safe(row.get("atr_mean14"))
    vol_spike_big_dn = _safe(row.get("vol_spike_big_dn"))

    # Depth table: exact condition key → continuous depth in [0, 1].
    # All formulas return 0.0 when the condition threshold is not met,
    # so no separate met-check is needed.
    # Binary conditions (regime, session, day-of-week, sweep flags, etc.)
    # are handled by the fallback: 1.0 if met else 0.0.
    _dt: dict[str, float] = {
        # ── Streak ────────────────────────────────────────────────────────────
        "streak >= 5":      min((streak - 5 + 1) / 3.0, 1.0) if streak is not None and streak >= 5 else 0.0,
        "5+ green candles": min((streak - 5 + 1) / 3.0, 1.0) if streak is not None and streak >= 5 else 0.0,
        "4+ green candles": min((streak - 4 + 1) / 3.0, 1.0) if streak is not None and streak >= 4 else 0.0,
        "3+ green candles": min((streak - 3 + 1) / 3.0, 1.0) if streak is not None and streak >= 3 else 0.0,
        "5+ red candles":   min((abs(streak) - 5 + 1) / 3.0, 1.0) if streak is not None and streak <= -5 else 0.0,
        "4+ red candles":   min((abs(streak) - 4 + 1) / 3.0, 1.0) if streak is not None and streak <= -4 else 0.0,
        "3+ red candles":   min((abs(streak) - 3 + 1) / 3.0, 1.0) if streak is not None and streak <= -3 else 0.0,
        "2+ red candles":   min((abs(streak) - 2 + 1) / 3.0, 1.0) if streak is not None and streak <= -2 else 0.0,
        # ── Volume ────────────────────────────────────────────────────────────
        "vol rank < 30th pct": max(0.0, (30.0 - vrank) / 30.0) if vrank is not None and vrank < 30 else 0.0,
        "vol spike + big dn":  1.0 if vol_spike_big_dn is not None and vol_spike_big_dn == 1 else 0.0,
        # ── VWAP ──────────────────────────────────────────────────────────────
        "price above VWAP": min(vwapd / 0.005, 1.0) if vwapd is not None and vwapd > 0 else 0.0,
        "price below VWAP": min(abs(vwapd) / 0.005, 1.0) if vwapd is not None and vwapd < 0 else 0.0,
        "VWAP near":        max(0.0, 1.0 - abs(vwapd) / 0.001) if vwapd is not None else 0.0,
        # ── Bollinger Bands ───────────────────────────────────────────────────
        "price below lower BB": min(abs(pctb) / 0.2, 1.0) if pctb is not None and pctb < 0 else 0.0,
        "BB below lower":       min(abs(pctb) / 0.2, 1.0) if pctb is not None and pctb < 0 else 0.0,
        "BB above upper":       min((pctb - 1.0) / 0.2, 1.0) if pctb is not None and pctb > 1 else 0.0,
        # ── RSI ───────────────────────────────────────────────────────────────
        "RSI < 30":  min((30.0 - rsi14) / 15.0, 1.0) if rsi14 is not None and rsi14 < 30 else 0.0,
        "RSI 30–40": (1.0 - abs(rsi14 - 35.0) / 5.0) if rsi14 is not None and 30 <= rsi14 < 40 else 0.0,
        "RSI < 40":  min((40.0 - rsi14) / 20.0, 1.0) if rsi14 is not None and rsi14 < 40 else 0.0,
        "RSI 50–60": (1.0 - abs(rsi14 - 55.0) / 5.0) if rsi14 is not None and 50 <= rsi14 < 60 else 0.0,
        "RSI 60–70": (1.0 - abs(rsi14 - 65.0) / 5.0) if rsi14 is not None and 60 <= rsi14 < 70 else 0.0,
        # ── ATR ───────────────────────────────────────────────────────────────
        "ATR contracting": max(0.0, (atr_prev5 - atr) / (atr_prev5 + 1e-6)) if atr is not None and atr_prev5 is not None else 0.0,
        "ATR elevated":    min(max(0.0, (atr / atr_mean14 - 1.1) / 0.4), 1.0) if atr is not None and atr_mean14 is not None else 0.0,
    }

    depths = [
        _dt.get(cond_name, 1.0 if met else 0.0)
        for cond_name, met in conds.items()
    ]
    return round(sum(depths) / len(depths) * 100, 1) if depths else 0.0



def sync_from_csv(csv_path: str) -> int:
    """Update DRAGONS wr/n/kelly_bet in-place from backtest_summary_2024.csv.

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
                if sid not in DRAGONS:
                    continue
                try:
                    new_wr = float(row["wr_1h"]) / 100.0
                    new_n  = int(float(row["n_1h"]))
                except (KeyError, ValueError, TypeError):
                    continue
                d = DRAGONS[sid]
                d.wr        = new_wr
                d.n         = new_n
                d.kelly_bet = _kb(new_wr, new_n)
                updated += 1
    except Exception:
        pass
    return updated


def live_kelly(
    dragon_id: str,
    n_signals: int,
    live_wr: Optional[float],
    payout: float = 0.95,
) -> Optional[float]:
    """
    Compute live-adjusted Kelly fraction based on actual win rate.

    Kelly Criterion: f* = p - q/b  where:
    - p = win probability (live_wr / 100)
    - q = 1 - p
    - b = net payout per unit risked (default 0.95 to account for Polymarket
      bid-ask spread / BTC trading costs; pure 1:1 would be b=1.0)

    Breakeven win rate at b=0.95: ~51.3% (not 50%!). A 53% WR strategy
    with b=0.95 has f* ≈ 0.026 — much smaller than the b=1 value of 0.06.

    Returns: Kelly fraction clamped to [0, 1], or None if < 30 signals.
    """
    if n_signals < 30 or live_wr is None:
        return None

    p = live_wr / 100.0
    q = 1.0 - p

    kelly = max(0.0, p - q / payout)

    return min(kelly, 1.0)
