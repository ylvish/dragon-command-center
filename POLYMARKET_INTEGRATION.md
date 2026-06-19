# Polymarket Paper-Trading Logger — Implementation Plan

> **For the AI implementing this:** read this whole file once before writing any code.
> It is self-contained. Every function you need to add, every file you need to touch,
> and every column you need to store is specified below with exact names that match the
> existing codebase. Do not invent new patterns — copy the patterns already in
> `server.py` and `db.py`. When in doubt, prefer "log it" over "skip it".

---

## 0. TL;DR — what we are building and why

Every time one of our 71 strategies (Dragons D1–D18, Snipers S1–S32, Combos SC1–SC21)
fires a live signal, we will:

1. Identify the **Polymarket 5-minute BTC up/down market** that is live at that moment.
2. Record the **price we'd pay** to buy our signal's direction (UP or DOWN token).
3. Record the **time into the window** (we always buy in the first minute).
4. Compute the **expected EV** of that bet using the strategy's backtest win rate.
5. Write one row to a new `polymarket_trades` table.
6. ~10 minutes after the window ends, fill in the **actual outcome** and **realized P&L**.

We do this for **every signal, with no filtering**. We are not deciding what to trade
yet — we are building the dataset that will *later* tell an automated system which
strategies to trade and how to size them.

**This is not real money.** It is a logger. But it is built so that the day we go live,
the only change is swapping "write a row" for "place an order". The logger *is* the
future auto-trader with its trigger disconnected.

### The one principle that governs every decision in this doc

> **The only irreversible mistake available right now is failing to capture data, or
> capturing it wrong.** You can always filter, ignore, or re-weight a strategy later —
> that is a reversible decision on data you already hold. You can never go back and
> recover a price from a moment that has passed. So: capture every signal, capture
> every field needed to reconstruct the trade, and store P&L in a form that lets any
> future sizing scheme be tested without re-running anything.

---

## 1. Context: what this project already is

Real-time BTC signal scanner. Live Binance 1m WebSocket → indicators → 71 strategies →
signals fired on bar close → stored in SQLite (`data/dragon.db`) → broadcast to a
dashboard. Outcomes (WIN/LOSS vs Binance price) are already tracked per signal.

We already have a complete, working **outcome-resolution system** for Binance prices
(`_check_outcomes_loop` in `server.py`, `backfill_outcomes.py`). The Polymarket logger
mirrors that exact architecture, but resolves against **Polymarket markets** instead of
Binance price moves.

Read `CLAUDE.md` in this repo for the full file map and data flow. The pieces this plan
touches:

| File | Role today | What this plan does to it |
|---|---|---|
| `server.py` | FastAPI app, `engine_callback` fires signals, `_check_outcomes_loop` resolves them | **Add** a fire-and-forget logger call + a resolution loop + 3 routes |
| `db.py` | `DragonDB` SQLite manager | **Add** 1 table + 5 methods (same style as existing) |
| `config.example.py` | secrets/config | **Add** ~6 Polymarket keys |
| `polymarket_client.py` | — | **NEW** file, all Polymarket API logic |
| `analytics.html` | analytics dashboard | **Add** a "Polymarket Paper Trading" section |

**Nothing existing is modified destructively.** Every change is additive. If the
Polymarket code is deleted, the rest of the system works exactly as before.

---

## 2. The exact trade model (read this twice)

This is the precise behavior every signal follows. It is deliberately simple.

```
A signal fires on a bar close. Example: a 5m signal on the 12:10–12:15 bar.
  12:15:00  Binance 5m bar closes
  12:15:20  our engine detects it, enriches, runs scanners → signal fires
            fired_ts ≈ 12:15:20

The live Polymarket 5m market at that instant is the window 12:15:00–12:20:00.
  window_start = (fired_ts // 300) * 300   = 12:15:00
  window_end   = window_start + 300        = 12:20:00
  slug         = f"btc-updown-5m-{window_start}"

We "buy" ONE token — the one matching our signal's direction:
  direction == "UP"   → buy the UP token
  direction == "DOWN" → buy the DOWN token

We buy it in the FIRST MINUTE of the window (we're ~20s in — already satisfied).
We HOLD TO RESOLUTION. No exit, no second leg, no spread to pay on the way out.
Stake is small and FLAT (e.g. $10). Kelly sizing is ALSO computed and logged, but
the flat stake is the honest per-strategy scorecard.

~10 minutes after window_end, we check who won and write the realized P&L.
```

### Why `(fired_ts // 300) * 300` is correct for every timeframe

All bar closes land on 5-minute boundaries (a 15m boundary is also a 5m boundary; a 1h
boundary is also a 5m boundary). So `(fired_ts // 300) * 300` is always the **first 5m
window the signal predicts**, whether the signal is 5m, 15m, or 1h.

- A **5m** signal predicts exactly that one window → perfect alignment.
- A **15m** signal predicts 3 windows; we bet the **first** one in v1.
- A **1h** signal predicts 12 windows; we bet the **first** one in v1.

(Tracking *all* windows of a longer-TF signal is a documented future phase — see §12.
v1 logs the first window only, one row per signal.)

### What we deliberately do NOT track (and why)

| Dropped | Why it's safe to drop |
|---|---|
| **The "vig" (UP price + DOWN price sum)** | We buy one side and hold to resolution. Our cost basis is exactly the entry price we already log. There is no exit leg, so there is no extra spread to account for. The vig only matters for round-trip trading, which we never do. |
| **Order-book depth at entry** | Tickets are ~$10. They will not move the book or fail to fill. Capturing depth is real work for zero v1 value. **Noted as a future field** (§12) — schema leaves room, code doesn't fetch it. |

---

## 3. Data flow

```
Binance 1m WS
  └─ data_engine.py  (BinanceDataEngine)
       └─ fires 'bar_close' → server.py engine_callback()
            ├─ scan_dragons() / scan_snipers()  →  signal fires
            │     ├─ db.write_signal()                    [EXISTING]
            │     ├─ _schedule_outcome_check()            [EXISTING — Binance resolution]
            │     └─ _loop.call_soon_threadsafe(          [NEW]
            │            _log_polymarket_trade(sig))      ── fire-and-forget, never blocks
            │
            └─ (independently, started in _startup)
                  _resolve_polymarket_loop()              [NEW — runs every 60s]
                       └─ for trades whose window ended >10m ago and are still pending:
                              get_market_resolution(slug) [NEW — YOUR resolution code slots here]
                              → compute outcome + per-$1 P&L → db.update_polymarket_outcome()
```

`_log_polymarket_trade` runs as an `asyncio` task scheduled the *exact same way* the
existing Telegram alert is scheduled (`server.py:585-588`). If Polymarket is slow or
down, the signal still fires, broadcasts, and logs to the Binance system normally — the
Polymarket failure is captured in the `api_error` column and nothing else is affected.

---

## 4. The math: entry-time EV and resolution P&L

A Polymarket binary token costs `entry_price` ∈ (0, 1). You spend `$S`, receive
`S / entry_price` tokens. On resolution each token pays `$1` (win) or `$0` (loss).

### Per-$1-staked normalization (store this — it is the key to everything)

```
WIN  : pnl_per_dollar = (1 - entry_price) / entry_price      (e.g. entry 0.50 → +1.00)
LOSS : pnl_per_dollar = -1.0
```

Storing P&L **per $1 staked** means any future sizing scheme (flat $10, Kelly, scaled by
strength, half-Kelly, whatever) can be evaluated on the logged data by simple
multiplication — **no re-running, no re-fetching.** This is the single most important
schema decision.

### Entry-time expected value (computed when the signal fires)

```
signal_wr   = strategy backtest win rate, e.g. 0.585          (we already have this on `sig["wr"]`)
prob_edge   = signal_wr - entry_price                         (simple probability edge; can be negative)
ev_per_dollar = signal_wr * (1 - entry_price) / entry_price
               - (1 - signal_wr) * 1.0                        (expected $ per $1, accounts for payout)
```

`ev_per_dollar` is the honest "would this have been +EV?" number. At `entry_price = 0.50`
it reduces to `2 * signal_wr - 1`. **We log this even when it is negative** — a strategy
that is reliably -EV on Polymarket is exactly as valuable to know as one that is +EV.

### Realized P&L (computed at resolution)

```
outcome             = "WIN" if resolution == direction else "LOSS"
pnl_per_dollar      = (1 - entry_price) / entry_price   if WIN else -1.0
pnl_flat            = FLAT_STAKE  * pnl_per_dollar       (FLAT_STAKE from config, e.g. 10.0)
pnl_kelly           = kelly_stake * pnl_per_dollar       (kelly_stake stored at entry; may be 0)
```

### Kelly stake (computed at entry, stored, NOT used to gate logging)

```
b           = (1 - entry_price) / entry_price            net odds
full_kelly  = max(0.0, signal_wr - (1 - signal_wr) / b)  0 if no edge
kelly_frac  = full_kelly * POLYMARKET_KELLY_FRACTION      e.g. quarter-Kelly
kelly_stake = POLYMARKET_BANKROLL * kelly_frac            virtual $; 0 if no edge
```

Note the existing `config.example.py` already has `BANKROLL` and `KELLY_FRACTION` for the
Binance-side sizing. The Polymarket keys (§9) are **separate** so the two systems can be
tuned independently. Do not reuse the existing keys.

---

## 5. `polymarket_client.py` (NEW FILE)

Single-responsibility module. **Every function returns `None`/empty on error and never
raises.** The rest of the system must never crash because Polymarket is slow or down.
Uses `requests` (already a dependency) with a short timeout.

```python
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

GAMMA_API = "https://gamma-api.polymarket.com/markets/slug/{slug}"
CLOB_API  = "https://clob.polymarket.com/prices"
TIMEOUT   = 5  # seconds — fast fail, never block signal logging

# Token IDs are immutable per slug. Cache them so multiple signals in the same 5m
# window don't refetch. Key: slug → (up_token_id, dn_token_id).
_token_cache: dict[str, tuple[str, str]] = {}


def get_slug(ts: int) -> str:
    """Slug of the 5m window that CONTAINS ts (the live market at that instant)."""
    window_start = (ts // 300) * 300
    return f"btc-updown-5m-{window_start}"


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


# ─────────────────────────────────────────────────────────────────────────────
#  RESOLUTION — PLUGGABLE SLOT
#  ⚠️  The repo owner will supply the timed resolution implementation here.
#  Until then this returns None and trades simply stay "pending" forever (safe).
#  CONTRACT the resolution loop relies on — do not change this signature:
#
#      get_market_resolution(slug, window_start, window_end) -> "UP" | "DOWN" | None
#
#      "UP"   → the UP side won
#      "DOWN" → the DOWN side won
#      None   → not resolved yet, or could not determine (caller leaves it pending
#               and retries on the next loop tick)
#
#  The intended implementation (owner-provided): wait until ~10 min after window_end,
#  then read Polymarket's settled outcome (gamma `outcomePrices` == ["1","0"] → UP,
#  ["0","1"] → DOWN). Polymarket resolves via Chainlink, so this is the source of truth.
# ─────────────────────────────────────────────────────────────────────────────
def get_market_resolution(slug: str, window_start: int, window_end: int) -> str | None:
    """PLACEHOLDER — returns None until the owner's resolution code is dropped in."""
    return None
```

**Implementation notes for the AI:**
- `requests` is already imported in `server.py`; add it to `polymarket_client.py` too.
- Keep `get_market_resolution` as the placeholder exactly as written. Do **not** write a
  Binance-based fallback resolver — Polymarket resolves via Chainlink and a mismatched
  oracle would silently corrupt the outcomes on close calls. Leaving trades pending until
  the real resolver exists is the safe choice.

---

## 6. Database: `db.py`

Add one table and five methods to the `DragonDB` class. **Match the existing style
exactly**: use `with self._lock:`, `self._conn`, `self._conn.commit()`, and the
`PRAGMA table_info` migration pattern already used at `db.py:110-120`.

### 6.1 Table (create inside `DragonDB.__init__`, next to the other `CREATE TABLE`s)

```sql
CREATE TABLE IF NOT EXISTS polymarket_trades (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,

    -- link back to the signal
    signal_id       INTEGER NOT NULL,   -- FK → signals.id
    dragon_id       TEXT    NOT NULL,   -- "D7","SC4","S12" (sniper_id stored here too)
    signal_type     TEXT    NOT NULL,   -- "dragon" | "sniper"
    direction       TEXT    NOT NULL,   -- "UP" | "DOWN"
    tf              TEXT    NOT NULL,   -- "5m" | "15m" | "1h"

    -- market identity
    market_asset    TEXT    NOT NULL DEFAULT 'BTC',  -- future-proof for ETH etc.
    slug            TEXT    NOT NULL,   -- "btc-updown-5m-1781453700"
    window_start    INTEGER NOT NULL,   -- unix ts, 5m window open
    window_end      INTEGER NOT NULL,   -- window_start + 300
    window_index    INTEGER NOT NULL DEFAULT 0,  -- 0 in v1; >0 reserved for multi-window

    -- tokens + entry price
    up_token_id     TEXT,
    dn_token_id     TEXT,
    entry_token_id  TEXT,               -- the token we actually "bought"
    entry_price     REAL,               -- BUY price of our direction's token (0..1)

    -- timing
    seconds_into_window INTEGER,        -- fired_ts - window_start (we buy in first minute)

    -- entry-time EV (computed when signal fires; may be negative — that's fine)
    signal_wr       REAL    NOT NULL,   -- backtest WR of the strategy
    signal_strength REAL,               -- 0..100 strength score
    prob_edge       REAL,               -- signal_wr - entry_price
    ev_per_dollar   REAL,               -- expected $ per $1 staked at entry

    -- sizing (computed + stored; NOT used to gate logging)
    kelly_fraction  REAL,               -- adjusted Kelly fraction (0 if no edge)
    kelly_stake     REAL,               -- virtual $ Kelly would bet
    flat_stake      REAL,               -- the flat reference stake (e.g. 10.0)

    -- context
    btc_price_entry REAL,               -- BTC/USDT spot when signal fired

    -- api metadata
    fetch_latency_ms INTEGER,
    api_error        TEXT,              -- NULL = clean fetch; else reason
    logged_at        INTEGER NOT NULL,  -- unix ts row was written

    -- outcome (filled by _resolve_polymarket_loop, NULL until resolved)
    resolution       TEXT    DEFAULT NULL,  -- "UP" | "DOWN"
    outcome          TEXT    DEFAULT NULL,  -- "WIN" | "LOSS"
    pnl_per_dollar   REAL    DEFAULT NULL,  -- (1-entry)/entry if win else -1
    pnl_flat         REAL    DEFAULT NULL,  -- flat_stake  * pnl_per_dollar
    pnl_kelly        REAL    DEFAULT NULL,  -- kelly_stake * pnl_per_dollar
    resolved_at      INTEGER DEFAULT NULL,

    FOREIGN KEY (signal_id) REFERENCES signals(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_pm_signal_id  ON polymarket_trades(signal_id);
CREATE INDEX IF NOT EXISTS idx_pm_dragon     ON polymarket_trades(dragon_id);
CREATE INDEX IF NOT EXISTS idx_pm_window_end ON polymarket_trades(window_end);
CREATE INDEX IF NOT EXISTS idx_pm_pending    ON polymarket_trades(resolution) WHERE resolution IS NULL;
```

### 6.2 Methods (add to `DragonDB`)

```python
def write_polymarket_trade(self, data: dict) -> int:
    """Insert one polymarket_trades row, return its id. Mirrors write_signal style."""

def get_unresolved_polymarket_trades(self, limit: int = 200) -> list[dict]:
    """Rows where resolution IS NULL AND entry_price IS NOT NULL, oldest window_end first.
    (Rows that never got a price — api_error set — are skipped; they can't be resolved
    into a P&L. Optionally surface them separately for diagnostics.)"""

def update_polymarket_outcome(
    self, trade_id: int, resolution: str, outcome: str,
    pnl_per_dollar: float, pnl_flat: float, pnl_kelly: float, resolved_at: int,
) -> None:
    """Write outcome columns once. Use a write-once guard (WHERE resolution IS NULL)
    exactly like write_outcome_checkpoint does at db.py:285-289, so a restart can't
    overwrite a settled trade."""

def get_polymarket_trades(self, dragon_id: str | None = None,
                          limit: int = 500, resolved_only: bool = False) -> list[dict]:
    """For the analytics table. Optional dragon_id filter; resolved_only drops pending."""

def get_polymarket_performance(self) -> list[dict]:
    """Per-strategy aggregates. One row per dragon_id:
       { dragon_id, signal_type, tf, direction, n_trades, n_resolved,
         paper_wr,                  -- realized win rate on Polymarket
         avg_entry_price, avg_prob_edge, avg_ev_per_dollar,
         total_pnl_flat, roi_flat_pct,   -- sum(pnl_flat) / sum(flat_stake) * 100
         total_pnl_kelly,
         avg_strength }
       Compute WR/ROI only over resolved rows. Return null (not 0) where n_resolved=0
       so the UI can distinguish 'no data yet' from 'genuinely zero'. Follow the
       null-on-empty convention already used in get_performance (db.py:472-473)."""
```

**Migration note:** the live DB (`data/dragon.db`) already exists. `CREATE TABLE IF NOT
EXISTS` handles the new table on next startup with zero manual steps. If you later add
columns to this table, use the same `PRAGMA table_info` + `ALTER TABLE` loop already in
`db.py:110-120`.

---

## 7. Server wiring: `server.py`

### 7.1 Imports + config load (top of file, near the existing config try/except at line 49)

```python
from polymarket_client import (
    get_slug, get_token_ids, get_prices, get_market_resolution,
)

try:
    from config import (
        POLYMARKET_ENABLED, POLYMARKET_BANKROLL, POLYMARKET_KELLY_FRACTION,
        POLYMARKET_FLAT_STAKE, POLYMARKET_RESOLUTION_DELAY, POLYMARKET_MIN_EDGE,
    )
except ImportError:
    POLYMARKET_ENABLED        = True
    POLYMARKET_BANKROLL       = 100.0
    POLYMARKET_KELLY_FRACTION = 0.25
    POLYMARKET_FLAT_STAKE     = 10.0
    POLYMARKET_RESOLUTION_DELAY = 600   # seconds after window_end before we check
    POLYMARKET_MIN_EDGE       = 0.0     # 0 = log a Kelly stake for every positive edge
```

### 7.2 The logger (add near `_send_telegram_alert`, ~line 231)

```python
def _compute_polymarket_ev(signal_wr: float, entry_price: float) -> dict:
    """Entry-time EV + Kelly sizing. Pure function, no IO. See §4 for the math."""
    b = (1.0 - entry_price) / entry_price if entry_price > 0 else 0.0
    prob_edge = signal_wr - entry_price
    ev_per_dollar = (signal_wr * (1.0 - entry_price) / entry_price
                     - (1.0 - signal_wr)) if entry_price > 0 else None
    full_kelly = max(0.0, signal_wr - (1.0 - signal_wr) / b) if b > 0 else 0.0
    kelly_frac = full_kelly * POLYMARKET_KELLY_FRACTION
    kelly_stake = POLYMARKET_BANKROLL * kelly_frac if prob_edge >= POLYMARKET_MIN_EDGE else 0.0
    return {
        "prob_edge":      round(prob_edge, 4),
        "ev_per_dollar":  round(ev_per_dollar, 4) if ev_per_dollar is not None else None,
        "kelly_fraction": round(kelly_frac, 4),
        "kelly_stake":    round(kelly_stake, 2),
    }


async def _log_polymarket_trade(sig: dict) -> None:
    """
    Fire-and-forget after every signal. Fetches the live Polymarket price for the
    signal's direction, computes entry-time EV, writes one polymarket_trades row.
    NEVER raises — any failure is captured in the api_error column. NEVER blocks the
    signal broadcast (it runs as its own asyncio task; see scheduling in engine_callback).

    Logs EVERY signal regardless of strength or edge — we are building a dataset.
    """
    try:
        fired_ts     = int(sig["ts"])
        direction    = sig["direction"]
        dragon_id    = sig.get("dragon_id") or sig.get("sniper_id")
        signal_type  = "sniper" if sig.get("sniper_id") else "dragon"
        window_start = (fired_ts // 300) * 300
        window_end   = window_start + 300
        slug         = get_slug(fired_ts)

        t0        = time.monotonic()
        token_ids = await asyncio.to_thread(get_token_ids, slug)
        prices    = await asyncio.to_thread(get_prices, *token_ids) if token_ids else None
        latency   = int((time.monotonic() - t0) * 1000)

        up_token = token_ids[0] if token_ids else None
        dn_token = token_ids[1] if token_ids else None

        entry_price = entry_token = None
        if prices:
            if direction == "UP":
                entry_price, entry_token = prices["up"], up_token
            else:
                entry_price, entry_token = prices["dn"], dn_token

        if entry_price is not None:
            ev = _compute_polymarket_ev(float(sig["wr"]), entry_price)
            api_error = None
        else:
            ev = {"prob_edge": None, "ev_per_dollar": None,
                  "kelly_fraction": None, "kelly_stake": 0.0}
            api_error = "token_id_fetch_failed" if not token_ids else "price_fetch_failed"

        db.write_polymarket_trade({
            "signal_id":       sig["signal_id"],
            "dragon_id":       dragon_id,
            "signal_type":     signal_type,
            "direction":       direction,
            "tf":              sig["tf"],
            "market_asset":    "BTC",
            "slug":            slug,
            "window_start":    window_start,
            "window_end":      window_end,
            "window_index":    0,
            "up_token_id":     up_token,
            "dn_token_id":     dn_token,
            "entry_token_id":  entry_token,
            "entry_price":     entry_price,
            "seconds_into_window": fired_ts - window_start,
            "signal_wr":       float(sig["wr"]),
            "signal_strength": sig.get("strength"),
            "prob_edge":       ev["prob_edge"],
            "ev_per_dollar":   ev["ev_per_dollar"],
            "kelly_fraction":  ev["kelly_fraction"],
            "kelly_stake":     ev["kelly_stake"],
            "flat_stake":      POLYMARKET_FLAT_STAKE,
            "btc_price_entry": sig["price"],
            "fetch_latency_ms": latency,
            "api_error":       api_error,
            "logged_at":       fired_ts,
        })
        logger.info(
            f"  📊 PM {slug} {direction} entry={entry_price} "
            f"edge={ev['prob_edge']} ev/$={ev['ev_per_dollar']} err={api_error}"
        )
    except Exception as exc:
        logger.error(f"_log_polymarket_trade error: {exc}")
```

### 7.3 Hook point (inside `engine_callback`)

There are **two** signal loops in `engine_callback`: Dragons (~line 555) and Snipers
(~line 609). Add the same scheduling line to **both**, right after the existing Telegram
scheduling block (Dragons) / right after the sniper is written (Snipers). Use the exact
thread-safe pattern already at `server.py:585-588`:

```python
# After sig["signal_id"] is set, schedule the Polymarket logger (fire-and-forget).
if _loop and POLYMARKET_ENABLED:
    _loop.call_soon_threadsafe(
        lambda s=dict(sig): _loop.create_task(_log_polymarket_trade(s))
    )
```

> `lambda s=dict(sig):` snapshots the dict per-iteration. Without the default-arg capture
> every lambda would see the last iteration's `sig` — the same bug the Telegram code
> avoids. Pass a copy (`dict(sig)`) so later mutations to `sig` can't affect the task.

### 7.4 Resolution loop (add near `_check_outcomes_loop`, ~line 324)

```python
async def _resolve_polymarket_loop() -> None:
    """
    Every 60s, resolve Polymarket trades whose window ended at least
    POLYMARKET_RESOLUTION_DELAY seconds ago and are still pending.
    Calls get_market_resolution() — the pluggable slot (currently a placeholder that
    returns None, so trades simply stay pending until the owner's resolver is added).
    Caps at 20 resolutions per tick to avoid a write burst on restart, mirroring
    _check_outcomes_loop's cap (server.py:369).
    """
    while True:
        try:
            await asyncio.sleep(60)
            if not POLYMARKET_ENABLED:
                continue
            now_ts = int(datetime.now(timezone.utc).timestamp())
            pending = db.get_unresolved_polymarket_trades()
            due = [t for t in pending
                   if (t["window_end"] + POLYMARKET_RESOLUTION_DELAY) <= now_ts]

            for trade in due[:20]:
                resolution = await asyncio.to_thread(
                    get_market_resolution,
                    trade["slug"], trade["window_start"], trade["window_end"],
                )
                if resolution not in ("UP", "DOWN"):
                    continue  # not resolvable yet — retry next tick

                ep = trade["entry_price"]
                outcome = "WIN" if resolution == trade["direction"] else "LOSS"
                pnl_per_dollar = ((1.0 - ep) / ep) if outcome == "WIN" else -1.0
                pnl_flat  = (trade["flat_stake"]  or 0.0) * pnl_per_dollar
                pnl_kelly = (trade["kelly_stake"] or 0.0) * pnl_per_dollar

                db.update_polymarket_outcome(
                    trade["id"], resolution, outcome,
                    round(pnl_per_dollar, 4), round(pnl_flat, 2), round(pnl_kelly, 2),
                    resolved_at=now_ts,
                )
                logger.info(
                    f"  ✓ PM resolved {trade['slug']} {resolution} ({outcome}) "
                    f"flat=${pnl_flat:.2f}"
                )
        except Exception as exc:
            logger.error(f"_resolve_polymarket_loop error: {exc}")
```

### 7.5 Start the loop (in `_startup`, next to the existing `create_task` calls ~line 727)

```python
asyncio.create_task(_resolve_polymarket_loop())
```

**Restart safety is automatic:** the resolution loop reads pending trades from the DB
every tick, so a restart loses nothing — exactly like the existing outcome system reloads
`db.get_outcomes_pending()` on startup (server.py:734).

### 7.6 Routes (add with the other `/api/*` routes)

```python
@app.get("/api/polymarket")
async def api_polymarket(dragon_id: str = None, limit: int = 500, resolved_only: bool = False):
    """All logged Polymarket paper trades (for the analytics table)."""
    try:
        return JSONResponse(db.get_polymarket_trades(dragon_id, limit, resolved_only))
    except Exception as exc:
        logger.error(f"api_polymarket error: {exc}")
        return JSONResponse([], status_code=500)

@app.get("/api/polymarket/performance")
async def api_polymarket_performance():
    """Per-strategy Polymarket aggregates (paper WR, avg edge, ROI)."""
    try:
        return JSONResponse(db.get_polymarket_performance())
    except Exception as exc:
        logger.error(f"api_polymarket_performance error: {exc}")
        return JSONResponse([], status_code=500)

@app.get("/api/polymarket/edge")
async def api_polymarket_edge():
    """Strategies ranked by avg_ev_per_dollar descending (which the crowd underprices)."""
    try:
        perf = db.get_polymarket_performance()
        ranked = sorted(perf, key=lambda r: (r.get("avg_ev_per_dollar") or -9), reverse=True)
        return JSONResponse(ranked)
    except Exception as exc:
        logger.error(f"api_polymarket_edge error: {exc}")
        return JSONResponse([], status_code=500)
```

---

## 8. Config: `config.example.py`

Append (and tell the owner to copy these into their real `config.py`):

```python
# ── Polymarket paper-trading logger ─────────────────────────────────────────
POLYMARKET_ENABLED          = True    # master switch
POLYMARKET_BANKROLL         = 100.0   # virtual bankroll for the (logged) Kelly stake
POLYMARKET_KELLY_FRACTION   = 0.25    # quarter-Kelly for the logged Kelly stake
POLYMARKET_FLAT_STAKE       = 10.0    # the real plan: flat small ticket per signal
POLYMARKET_RESOLUTION_DELAY = 600     # seconds after window_end before checking outcome
POLYMARKET_MIN_EDGE         = 0.0     # min prob_edge for a NON-ZERO kelly_stake
                                      #   (0.0 = always size on any positive edge)
                                      #   NOTE: this never gates logging — every signal
                                      #   is logged regardless. It only affects kelly_stake.
```

These are intentionally **separate** from the existing `BANKROLL` / `KELLY_FRACTION`
(which drive the Binance-side `kelly_bet` shown on the dashboard). Do not merge them.

---

## 9. Analytics: `analytics.html`

Add a "Polymarket Paper Trading" section. It is read-only and consumes the three new
endpoints. Minimum viable content:

1. **Per-strategy table** (`/api/polymarket/performance`): columns —
   `dragon_id | tf | dir | n_trades | n_resolved | paper_wr | avg_entry | avg_edge |
   avg_ev/$ | ROI (flat) | total P&L (flat)`. Sortable. Grey out rows with `n_resolved=0`.
2. **Pending vs resolved counts** up top (how much data we've gathered, how much is still
   maturing).
3. **Recent trades table** (`/api/polymarket?limit=100`): one row per trade with
   slug, strategy, direction, entry_price, seconds_into_window, ev/$, outcome, P&L.
4. A short **"how to read this"** note: positive `avg_ev/$` over a large `n_resolved`
   means the crowd underprices that strategy; that's a go-live candidate later.

Match the existing analytics.html styling/fetch patterns — do not introduce a framework.

---

## 10. Failure philosophy & edge cases (must all hold)

- **Never block a signal.** All Polymarket calls are `await asyncio.to_thread(...)` inside
  a fire-and-forget task. If Polymarket is down, signals still fire, broadcast, and log to
  the Binance outcome system normally.
- **Log even on API failure.** If token IDs or prices can't be fetched, still write the
  row with `entry_price = NULL` and `api_error` set. These rows tell us which timestamps
  Polymarket had no market for (e.g. very new windows). They are excluded from P&L (no
  price) but counted in coverage stats.
- **Log even when edge is negative.** `prob_edge` / `ev_per_dollar` can be negative and
  are stored as-is. Negative-EV strategies are a finding, not an error.
- **Market not created yet (404).** `get_token_ids` returns `None` → row written with
  `api_error="token_id_fetch_failed"`. No retry in v1 (the window will have moved on).
- **Restart safety.** The resolver re-reads pending trades from the DB each tick; nothing
  is lost across restarts.
- **Write-once on resolution.** `update_polymarket_outcome` guards with
  `WHERE resolution IS NULL` so a restart can't overwrite a settled trade.
- **Clocks are UTC, always.** `window_start`/`window_end`/`logged_at` are unix seconds.
  Slugs come straight from `(ts // 300) * 300`. 5m windows are DST-agnostic, so the math
  is correct year-round; only convert to ET for *display*, never for computation.
- **NaN/None safety.** `signal_strength`, `entry_price` etc. may be None — the DB methods
  must accept NULLs (use the existing `self._safe` helper where converting floats).

---

## 11. Definition of done (acceptance checklist)

- [ ] `polymarket_client.py` exists; every function returns None on error, never raises.
      `get_market_resolution` is the documented placeholder (returns None).
- [ ] `python -c "import polymarket_client as p; print(p.get_slug(1781453710))"`
      prints `btc-updown-5m-1781453700`.
- [ ] `db.py` creates `polymarket_trades` on startup (verify with
      `sqlite3 data/dragon.db ".schema polymarket_trades"`).
- [ ] All 5 DB methods exist and match the existing lock/commit style.
- [ ] A live signal produces exactly one `polymarket_trades` row with a non-NULL
      `entry_price` and a sensible `ev_per_dollar` (when Polymarket is reachable).
- [ ] The signal still broadcasts to the dashboard with no added latency
      (logger runs as a separate task).
- [ ] Killing network to Polymarket → signals still fire; rows written with `api_error`.
- [ ] `_resolve_polymarket_loop` is started in `_startup` and logs "resolved" lines once
      the owner's resolver is plugged in (until then: trades stay pending, no errors).
- [ ] `/api/polymarket`, `/api/polymarket/performance`, `/api/polymarket/edge` return JSON.
- [ ] analytics.html shows the new section and renders with zero trades (empty state).
- [ ] Server restart: pending trades persist and continue to resolve.

---

## 12. Explicitly OUT of scope for v1 (future phases)

These are **deliberately not built** now. The schema leaves room so they're cheap to add.

- **Multi-window tracking** for 15m/1h signals (log all 3 / all 12 windows, using the
  reserved `window_index` column). Answers "does a 1h signal's edge persist across all 12
  windows or decay after the first?". Add a `POLYMARKET_TRACK_ALL_WINDOWS` flag and loop
  `range(TF_WINDOWS[tf])` in `_log_polymarket_trade`.
- **Order-book depth** at entry (the schema can gain `book_bid_sz`/`book_ask_sz`). Only
  matters once tickets are large enough to worry about fills.
- **ETH (and other) markets** — `market_asset` already defaults to `'BTC'`; a second
  asset is mostly a slug-format + token-fetch change.
- **Second price snapshot** ~30–60s after entry, to study early-vs-late entry pricing.
- **Benchmark bots** (random-direction, always-favorite) logged into the same table with
  synthetic `dragon_id`s, so real strategies can be compared against naive baselines.
- **The owner's timed resolution code** drops into `get_market_resolution` (§5) — the one
  intentionally-empty slot. Everything downstream of it already works.

---

## 13. Implementation order

1. ✅ `polymarket_client.py` — no deps, testable in isolation (`get_slug` first). **DONE 2026-06-14** — all defensive checks pass; `get_slug(1781453710)` → `btc-updown-5m-1781453700`; all error paths return None, never raise; resolution placeholder confirmed.
2. ✅ `db.py` — table + 5 methods (auto-migrates on next startup). **DONE 2026-06-14** — `polymarket_trades` table + 4 indices created; all 5 methods verified (write, get_unresolved, update_outcome write-once guard, get_trades with filters, get_performance with null guard). 22/22 checks pass.
3. ✅ `server.py` — `_compute_polymarket_ev`, `_log_polymarket_trade`, hook into BOTH signal
   loops, `_resolve_polymarket_loop`, start it in `_startup`, 3 routes. **DONE 2026-06-14** — all 3 functions defined; hooks in Dragon AND Sniper loops; loop started in `_startup`; `/api/polymarket`, `/api/polymarket/performance`, `/api/polymarket/edge` routes registered; `import time` added; 23/23 checks pass.
4. ✅ `config.example.py` — 6 keys. **DONE 2026-06-14** — all 6 Polymarket keys appended with correct defaults; original Binance BANKROLL/KELLY_FRACTION untouched; 15/15 checks pass.
5. ✅ `analytics.html` — the read-only section. **DONE 2026-06-14** — "Polymarket Paper Trading" section added: 6 coverage counters, per-strategy perf table (11 columns, sortable by EV), recent trades table (9 columns, pending/error states handled), "how to read this" note, empty-state messages, 60s auto-refresh. Existing analytics section untouched. 43/43 checks pass.

Total: ~350–400 lines across 5 files. Purely additive. The Binance outcome system,
dashboard, and scanners are untouched.
```
