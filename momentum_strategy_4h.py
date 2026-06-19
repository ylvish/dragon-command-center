"""momentum_strategy_4h.py — MF1-4h stub for public deployment."""
from momentum_strategy_stub import MomentumStrategy as _Base, MomentumState  # noqa: F401


class MomentumStrategy4h(_Base):
    id    = "MF1-4h"
    name  = "Green Streak Momentum 4h (stub)"
    tf    = "4h"
    color = "#ab47bc"


__all__ = ["MomentumStrategy4h", "MomentumState"]
