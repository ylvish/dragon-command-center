"""
utils.py
Shared utility functions used across signal_scanner, sniper_scanner, and db.
"""
from __future__ import annotations

import math
from typing import Optional


def safe_float(val) -> Optional[float]:
    """Return None if val is NaN/None/non-numeric, else float(val)."""
    if val is None:
        return None
    try:
        v = float(val)
        return None if math.isnan(v) else v
    except (TypeError, ValueError):
        return None


def eval_conds(conds: dict[str, bool]) -> tuple[bool, dict[str, bool]]:
    """Return (all_true, conds). Used by check_dragon and check_sniper."""
    return all(conds.values()), conds


def wilson_ci_low(wr: float, n: int, z: float = 1.96) -> float:
    """Wilson score 95% CI lower bound for a win-rate proportion."""
    if n == 0:
        return 0.0
    denom = 1 + z * z / n
    centre = (wr + z * z / (2 * n)) / denom
    spread = z * math.sqrt(wr * (1 - wr) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - spread)


def wilson_ci(wins: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score 95% CI (low, high) for a win count proportion."""
    if n == 0:
        return 0.0, 0.0
    import numpy as np
    p = wins / n
    denom = 1 + z ** 2 / n
    centre = (p + z ** 2 / (2 * n)) / denom
    half = (z * np.sqrt(p * (1 - p) / n + z ** 2 / (4 * n ** 2))) / denom
    return max(0.0, centre - half), min(1.0, centre + half)
