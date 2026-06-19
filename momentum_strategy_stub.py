"""
Stub implementations of the MF1 momentum strategy classes.
The real momentum strategy logic lives locally and is not part of this
public repository. These stubs satisfy server.py's import requirements
so the Dragon/Sniper dashboard runs on Render without momentum features.
Set MOMENTUM_ENABLED=False in the Render environment to skip all MF1 paths.
"""
from __future__ import annotations


class MomentumState:
    ACTIVE = "active"
    WAIT   = "wait"


class MomentumStrategy:
    id        = "MF1"
    name      = "Green Streak Momentum (stub)"
    direction = "UP"
    tf        = "5m"
    color     = "#00e676"

    def __init__(self) -> None:
        self.state               = MomentumState.ACTIVE
        self.last_color: str | None          = None
        self.last_p_green: float | None      = None
        self.last_predicted: str | None      = None
        self.last_p_green_source: str | None = None

    def on_bar_close(self, row) -> str | None:
        return None

    def predict_bet(self, predicted_color: str):
        return None, self.state

    @staticmethod
    def compute_displacement(candle_open: float, current_price: float):
        return 0.0, 0.5

    def decide_color(self, p_green: float) -> str | None:
        return None

    def resolve_early_check(self, candle_open, current_price, market_p_green=None) -> dict:
        return {
            "displacement_pct": 0.0,
            "local_p_green":    0.5,
            "p_green":          0.5,
            "source":           "stub",
            "predicted_color":  None,
            "direction":        None,
            "predicted_state":  self.state,
        }

    def state_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "state": self.state,
                "last_color": self.last_color, "direction": self.direction}
