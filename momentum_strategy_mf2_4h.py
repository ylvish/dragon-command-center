"""
momentum_strategy_mf2_4h.py
MF2-4h — Pure Continuation + Predictive Early Entry, 4-hour variant.
Same state machine as momentum_strategy_mf2.py, just running on 4h candles /
4h Polymarket markets.
"""
from __future__ import annotations

from momentum_strategy_mf2 import MomentumStrategyMF2 as _Base


class MomentumStrategyMF2_4h(_Base):
    id    = "MF2-4h"
    name  = "Pure Continuation + Predictive Entry (4h)"
    tf    = "4h"
    color = "#7e57c2"


__all__ = ["MomentumStrategyMF2_4h"]
