"""momentum_strategy_15m.py — MF1-15m stub for public deployment."""
from momentum_strategy_stub import MomentumStrategy as _Base, MomentumState  # noqa: F401


class MomentumStrategy15m(_Base):
    id    = "MF1-15m"
    name  = "Green Streak Momentum 15m (stub)"
    tf    = "15m"
    color = "#00b8d4"


__all__ = ["MomentumStrategy15m", "MomentumState"]
