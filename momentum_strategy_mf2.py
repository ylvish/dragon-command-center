"""
momentum_strategy_mf2.py
MF2 — Pure Continuation Strategy with Predictive Early Entry.

Logic:
  Always ACTIVE — no WAIT state. Bets in the same direction as the last
  closed 5m candle's color, every single bar, no skips (unlike MF1, a red
  candle produces a DOWN bet rather than a skip).

  resolve_early_check() estimates a "green probability" ~30s before the
  bar closes, preferring the live price of Polymarket's market for the
  CURRENT (about-to-close) bar — that market's payout is literally "did
  price end above where it started," the same event as "does this candle
  close green," and it's been trading on real order flow for ~4.5 minutes
  by the time we check it. The local displacement-from-open calculation
  (compute_displacement) is used only as a fallback when that market price
  is unavailable (e.g. a transient API failure) — see MF2_IMPLEMENTATION_PLAN.md
  Revision 2 for why the original displacement-only formula was replaced
  (it clamped to 0/1 confidence on a fixed, volatility-blind 0.05% threshold,
  which is easily reversible noise on a 5m BTC bar and was empirically wrong
  at "full confidence").

  on_bar_close() always returns "UP" or "DOWN" based on the actual closed
  candle color — MF2 never skips a slot.

Pure Python, no I/O — callers fetch the Polymarket price and pass the
resulting probability in. See momentum_MF2.md for the original spec.
"""
from __future__ import annotations

try:
    from config import MF2_CONFIDENCE_THRESHOLD, MF2_CONFIDENT_DISPLACEMENT
except ImportError:
    MF2_CONFIDENCE_THRESHOLD   = 0.70
    MF2_CONFIDENT_DISPLACEMENT = 0.0005


class MomentumStrategyMF2:
    id        = "MF2"
    name      = "Pure Continuation + Predictive Entry"
    direction = "BOTH"
    tf        = "5m"
    color     = "#a78bfa"

    def __init__(self) -> None:
        self.state         = "active"        # always active — kept for dashboard parity with MF1
        self.last_color: str | None      = None   # "green" | "red", set by on_bar_close
        self.last_p_green: float | None  = None
        self.last_predicted: str | None  = None
        self.last_p_green_source: str | None = None   # "polymarket" | "displacement_fallback"

    @staticmethod
    def compute_displacement(candle_open: float, current_price: float) -> tuple[float, float]:
        """
        Return (displacement_pct, p_green).
        displacement_pct is signed, in percent (e.g. 0.05 means +0.05%).
        p_green is clamped to [0.0, 1.0].
        """
        if not candle_open or candle_open <= 0:
            return 0.0, 0.5

        displacement = (current_price - candle_open) / candle_open
        abs_disp = abs(displacement)

        if abs_disp >= MF2_CONFIDENT_DISPLACEMENT:
            p_green = 1.0 if displacement > 0 else 0.0
        else:
            p_green = 0.5 + (displacement / MF2_CONFIDENT_DISPLACEMENT) * 0.5

        p_green = max(0.0, min(1.0, p_green))
        return displacement * 100, p_green

    def decide_direction(self, p_green: float) -> str | None:
        """Gate a probability into a direction, or None if too ambiguous to bet early."""
        if p_green >= MF2_CONFIDENCE_THRESHOLD:
            return "UP"
        if p_green <= 1 - MF2_CONFIDENCE_THRESHOLD:
            return "DOWN"
        return None

    def resolve_early_check(
        self, candle_open: float, current_price: float, market_p_green: float | None = None,
    ) -> dict:
        """
        Evaluate the in-progress candle ~30s before close (see
        MF2_EARLY_CHECK_OFFSET in config.py for the exact timing).

        market_p_green, when provided, is the Polymarket-derived probability
        for the CURRENT bar (normalized from that bar's own UP/DOWN market
        price — see _mf2_resolve_early_check in server.py for how it's
        fetched). It takes priority over the local displacement estimate,
        which is computed unconditionally anyway (cheap, no I/O) so the two
        can be compared later in the CSV/DB for analysis.

        Returns a dict: displacement_pct, local_p_green, p_green (the value
        actually used), source ("polymarket" | "displacement_fallback"),
        predicted_direction ("UP"/"DOWN"/None).

        Does not mutate self.state (MF2 is always ACTIVE) but records
        last_p_green/last_predicted for the dashboard's live confidence gauge.
        """
        try:
            candle_open   = float(candle_open or 0)
            current_price = float(current_price or 0)
        except (TypeError, ValueError):
            candle_open, current_price = 0.0, 0.0

        if candle_open <= 0 or current_price <= 0:
            displacement_pct, local_p_green = 0.0, 0.5
        else:
            displacement_pct, local_p_green = self.compute_displacement(candle_open, current_price)

        if market_p_green is not None:
            p_green = max(0.0, min(1.0, float(market_p_green)))
            source  = "polymarket"
        else:
            p_green = local_p_green
            source  = "displacement_fallback"

        predicted = self.decide_direction(p_green)

        self.last_p_green        = p_green
        self.last_predicted      = predicted
        self.last_p_green_source = source

        return {
            "displacement_pct":    displacement_pct,
            "local_p_green":       local_p_green,
            "p_green":             p_green,
            "source":              source,
            "predicted_direction": predicted,
        }

    def on_bar_close(self, row) -> str:
        """
        Evaluate the just-closed 5m candle. Always returns "UP" or "DOWN" —
        MF2 never skips a slot. Updates self.last_color in-place.

        row must have 'close' and 'open' keys (pandas Series or dict).
        """
        try:
            close = float(row.get("close", 0) or 0)
            open_ = float(row.get("open",  0) or 0)
        except (TypeError, ValueError):
            close, open_ = 0.0, 0.0

        is_green = close > open_
        self.last_color = "green" if is_green else "red"
        return "UP" if is_green else "DOWN"

    def state_dict(self) -> dict:
        return {
            "id":             self.id,
            "name":           self.name,
            "state":          self.state,
            "last_color":     self.last_color,
            "direction":      self.direction,
            "last_p_green":   self.last_p_green,
            "last_predicted": self.last_predicted,
            "last_p_green_source": self.last_p_green_source,
        }
