"""
momentum_strategy_mf2_15m.py
MF2-15m — Pure Continuation + Predictive Early Entry, 15-minute variant.
Same state machine as momentum_strategy_mf2.py, just running on 15m candles /
15m Polymarket markets.
"""
from __future__ import annotations

from momentum_strategy_mf2 import MomentumStrategyMF2 as _Base


class MomentumStrategyMF2_15m(_Base):
    id    = "MF2-15m"
    name  = "Pure Continuation + Predictive Entry (15m)"
    tf    = "15m"
    color = "#ffa726"


__all__ = ["MomentumStrategyMF2_15m"]
