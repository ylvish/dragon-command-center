"""
polymarket_client.py
All Polymarket API access for the paper-trading logger.

Design contract:
  * Every public function is defensive: on ANY error it returns None (or a safe empty
    value) and never raises. Callers treat None as "couldn't fetch" and log api_error.
  * Token IDs are stable per slug → cached in-memory.
  * Prices change every second → never cached.
  * Resolution is a PLUGGABLE SLOT (see get_market_resolution) — the owner will supply
    the timed resolution implementation. Until then it returns None (trades stay pending).
"""
from __future__ import annotations

import logging
import time

import requests

logger = logging.getLogger(__name__)

GAMMA_API        = "https://gamma-api.polymarket.com/markets/slug/{slug}"
CLOB_API         = "https://clob.polymarket.com/prices"
CLOB_MARKETS_API = "https://clob.polymarket.com/markets"
TIMEOUT          = 5  # seconds — fast fail, never block signal logging

# Token IDs are immutable per slug. Cache them so multiple signals in the same 5m
# window don't refetch. Key: slug → (up_token_id, dn_token_id).
_token_cache: dict[str, tuple[str, str]] = {}


def get_slug(ts: int) -> str:
    """Slug of the 5m window that CONTAINS ts (the live market at that instant)."""
    return get_slug_for_tf(ts, "5m")


# Polymarket window-market slugs follow "btc-updown-{tf}-{unix_window_start}" for
# every timeframe EXCEPT 1h, which uses a date/ET-based slug instead (not handled
# here — 1h markets are not wired into any strategy yet).
_SLUG_PERIOD_SECONDS = {"5m": 300, "15m": 900, "4h": 14400}


def get_slug_for_tf(ts: int, tf: str) -> str:
    """Slug of the {tf} window that CONTAINS ts, for timestamp-based slug timeframes."""
    period       = _SLUG_PERIOD_SECONDS[tf]
    window_start = (ts // period) * period
    return f"btc-updown-{tf}-{window_start}"


def get_token_ids(slug: str) -> tuple[str, str] | None:
    """
    Return (up_token_id, down_token_id) for a market slug, or None on failure.
    clobTokenIds index 0 = UP, index 1 = DOWN. Cached after first success.
    """
    if slug in _token_cache:
        return _token_cache[slug]
    try:
        r = requests.get(GAMMA_API.format(slug=slug), timeout=TIMEOUT)
        if r.status_code == 404:
            return None  # market not created yet for this window
        r.raise_for_status()
        data = r.json()
        # gamma may return a list or a single object depending on endpoint shape —
        # normalize to a dict.
        market = data[0] if isinstance(data, list) else data
        raw = market.get("clobTokenIds")
        ids = raw if isinstance(raw, list) else __import__("json").loads(raw)
        if not ids or len(ids) < 2:
            return None
        pair = (str(ids[0]), str(ids[1]))
        _token_cache[slug] = pair
        return pair
    except Exception as exc:
        logger.warning(f"get_token_ids({slug}) failed: {exc}")
        return None


def get_prices(up_token: str, dn_token: str) -> dict | None:
    """
    Return {"up": float, "dn": float} BUY prices in (0,1), or None on failure.
    Never cached — prices move every second.
    """
    try:
        r = requests.post(
            CLOB_API,
            json=[
                {"token_id": up_token, "side": "BUY"},
                {"token_id": dn_token, "side": "BUY"},
            ],
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        data = r.json()
        up = float(data[up_token]["BUY"])
        dn = float(data[dn_token]["BUY"])
        return {"up": up, "dn": dn}
    except Exception as exc:
        logger.warning(f"get_prices failed: {exc}")
        return None


def get_market_meta(slug: str) -> dict | None:
    """Full market metadata (question, end_time, liquidity, volume). None on failure.
    Optional context for logging; not required for v1. Returns the raw gamma object."""
    try:
        r = requests.get(GAMMA_API.format(slug=slug), timeout=TIMEOUT)
        r.raise_for_status()
        data = r.json()
        return data[0] if isinstance(data, list) else data
    except Exception as exc:
        logger.warning(f"get_market_meta({slug}) failed: {exc}")
        return None


def get_market_resolution(
    slug: str,
    window_start: int,
    window_end: int,
    up_token_id: str | None = None,
    dn_token_id: str | None = None,
) -> str | None:
    """
    Check if a Polymarket BTC UP/DOWN market has settled, via the Gamma API.

    Uses GET https://gamma-api.polymarket.com/markets/slug/{slug}
    and reads outcomePrices + outcomes to determine the winner.

    outcomePrices: ["1","0"] → outcomes[0] won; ["0","1"] → outcomes[1] won.
    A price of 1 means that side won (settled to $1), 0 means lost.

    Returns "UP" if the UP side won, "DOWN" if the DOWN side won,
    or None if not closed yet / any API error.
    """
    try:
        r = requests.get(GAMMA_API.format(slug=slug), timeout=TIMEOUT)
        if r.status_code == 404:
            return None  # market doesn't exist yet for this window
        r.raise_for_status()
        data = r.json()
        mkt = data[0] if isinstance(data, list) else data

        if not mkt.get("closed"):
            return None  # still trading — retry next tick

        # Gamma returns these as JSON-encoded STRINGS (e.g. '["Up", "Down"]'), not
        # actual arrays — comparing len() on the raw strings always mismatched
        # (string char count vs string char count, never equal in practice), so
        # every closed market fell through to "no outcomePrices" and resolution
        # silently returned None forever. Parse them like get_token_ids already does.
        import json as _json
        outcomes       = mkt.get("outcomes", [])
        outcome_prices = mkt.get("outcomePrices", [])
        if isinstance(outcomes, str):
            outcomes = _json.loads(outcomes)
        if isinstance(outcome_prices, str):
            outcome_prices = _json.loads(outcome_prices)

        if not outcomes or not outcome_prices or len(outcomes) != len(outcome_prices):
            logger.warning(f"get_market_resolution({slug}): closed but no outcomePrices")
            return None

        # Find whichever outcome has price == "1" (the winner)
        for i, label in enumerate(outcomes):
            try:
                price = float(outcome_prices[i])
            except (ValueError, TypeError):
                continue
            if price >= 0.99:
                return "UP" if label.lower() in ("up", "yes") else "DOWN"

        return None

    except Exception as exc:
        logger.error(f"get_market_resolution({slug}) failed: {exc}")
        return None
