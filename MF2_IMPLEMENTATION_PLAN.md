# MF2 Implementation Plan — Pure Continuation + Predictive Early Entry

> Written: 2026-06-16
> Status: Implementing now (this plan is executed in the same session it's written).
> Source spec: [momentum_MF2.md](momentum_MF2.md)

---

## 0. Design decisions made while turning the spec into code

The spec (momentum_MF2.md) is correct on the strategy logic but leaves two
implementation details ambiguous. Both are resolved here, explicitly, so the
behavior is unambiguous and testable.

1. **What does "early bet already placed" mean at bar close?**
   The spec's §2 fallback text says the fallback fires "if the early-entry
   task has not yet succeeded by candle_ts+299" — which sounds like it depends
   on whether the async price fetch *succeeded*. But that's a race: the early
   fetch task can legitimately still be in-flight at candle_ts+299 (it has a
   budget extending to `slot_start + MF2_ENTRY_WINDOW`, i.e. up to T+360),
   and bar-close happens at T+299. Gating on fetch success would create a
   window where both the early task AND the bar-close path could place a bet
   into the same slot — a real double-bet bug.
   **Decision:** "early bet already placed" means *a confident direction was
   predicted* at the early-check (`predicted_direction is not None`), not
   whether its price fetch succeeded. This is decided synchronously and
   deterministically at candle_ts+270, before any race is possible. If the
   early fetch later fails (slug not live, timeout), that bet is logged with
   `api_error` set and `entry_price = NULL` — exactly how MF1 already handles
   a failed price fetch on a placed bet. No second bet is ever placed into a
   slot that already got an early prediction.

2. **How is "30 seconds before close" detected without a dedicated scheduler?**
   The engine has no per-second timer — it only fires `tick` (many times/sec,
   driven by Binance trade prints) and `bar_close` (once per TF rollover).
   **Decision:** piggyback on the existing `tick` event. On every tick, compute
   `seconds_into_bar = int(time.time()) % 300`. The first tick where
   `seconds_into_bar >= MF2_EARLY_CHECK_OFFSET` for a given 5m `bar_start`
   fires the early check exactly once (guarded by a "last bar checked"
   marker). Ticks arrive multiple times per second in practice, so this fires
   within ~1 second of the T+270 target — close enough for "approximately."

3. **Where does the early check get the in-progress 5m candle's open price?**
   The engine's `_dfs["5m"]` only holds *closed* 5m bars. The currently-forming
   5m bar's open price is the open of the first 1-minute candle inside the
   current 5-minute window, which IS in the engine's rolling 1m buffer
   (`_buf_1m`) as soon as that first minute closes (i.e. within the first 60s
   of the 5m window — always true by T+270). A new method,
   `BinanceDataEngine.get_candle_open(ts)`, exposes this lookup.

---

## 1. Files touched

| File | Change |
|---|---|
| `momentum_strategy_mf2.py` | **New.** `MomentumStrategyMF2` — pure logic, no I/O. |
| `data_engine.py` | Add `get_candle_open(ts)` helper (reads `_buf_1m`). |
| `db.py` | Add `momentum_trades_mf2` table + `write_mf2_trade`, `update_mf2_prices`, `patch_mf2_bar_close`, `get_mf2_trades`, `get_mf2_stats`, `get_unresolved_mf2_trades`, `update_mf2_outcome`, `increment_mf2_resolve_attempts`. |
| `server.py` | Config import block (`MF2_*`), `_mf2` singleton, early-check logic in the `tick` branch of `engine_callback`, bar-close logic in the `tf == "5m"` branch, `_write_mf2_csv_row`, `_fetch_mf2_prices` (with retry/poll until slug is live or budget expires), `_resolve_mf2_loop`, routes `/momentum2`, `/api/momentum2`, `/api/momentum2/stats`. |
| `momentum2.html` | **New.** Dedicated page mirroring `momentum.html`'s structure, with a confidence gauge and `phase`/`p_green`/`predicted`/`actual`/`confirmed` trade-log columns. |
| `momentum_hub.html` | Add an MF2 card next to the MF1 5m/15m/4h cards. |
| `config.example.py` | Document `MF2_*` keys (defaults already hardcoded as a fallback in `server.py`, matching how `MOMENTUM_*` works today). |

---

## 2. Step-by-step build order

1. **`momentum_strategy_mf2.py`** — pure state machine, unit-testable in isolation
   with no server/DB dependency. `on_early_check(candle_open, current_price)` →
   `(displacement_pct, p_green, predicted_direction)`. `on_bar_close(row)` →
   always `"UP"` or `"DOWN"`.
2. **`data_engine.py`** — `get_candle_open(ts)`. Read-only, additive, cannot
   break any existing TF logic.
3. **`db.py`** — new table + 7 methods, all additive (no existing table/method
   touched). Mirrors the exact write-first/patch-later shape of the MF1
   methods directly above it.
4. **`server.py`**:
   a. Config import-with-fallback block for `MF2_ENABLED`, `MF2_FLAT_STAKE`,
      `MF2_ENTRY_WINDOW`, `MF2_EARLY_CHECK_OFFSET`, `MF2_CONFIDENCE_THRESHOLD`,
      `MF2_CONFIDENT_DISPLACEMENT`.
   b. `_mf2 = MomentumStrategyMF2()` singleton + `_mf2_last_early_bar = 0`
      (module-level int — last 5m `bar_start` for which the early check has
      already fired) + `_mf2_pending_early: dict[int, tuple[int, str]] = {}`
      (`slot_start -> (trade_id, predicted_direction)`), so bar-close can
      detect "already placed" in O(1) and pop it once consumed.
   c. In `engine_callback`'s `event_type == "tick"` branch: compute
      `seconds_into_bar`, fire `_mf2_handle_early_check(...)` once per 5m bar
      when the offset is crossed.
   d. In the `tf == "5m"` branch (right next to the existing MF1 block):
      compute `slot_start` exactly the same way MF1 does (`bar_start + 300`,
      never `row["timestamp"]` — see momentum.md §9 for why), look up
      `_mf2_pending_early.pop(slot_start, None)`:
      - found → `db.patch_mf2_bar_close(trade_id, actual_color, confirmed)`,
        broadcast, **no new row, no new price fetch**.
      - not found → `db.write_mf2_trade(phase="FALLBACK", ...)` with the
        actual closed-candle direction, then schedule `_fetch_mf2_prices`.
   e. `_resolve_mf2_loop()` — identical shape to `_resolve_momentum_loop()`,
      period=300, registered in `lifespan()` alongside the other resolve loops.
   f. Routes.
5. **`momentum2.html`** — copy `momentum.html`'s skeleton; replace the
   ACTIVE/WAIT status card with an always-ACTIVE + confidence-gauge card;
   add `phase`/`p_green`/`predicted`/`actual`/`confirmed` columns to the
   trade table; wire to `/api/momentum2*` and the shared `/ws` socket
   filtering on `msg.type === 'momentum_update' && msg.tf === '5m-mf2'`.
6. **`momentum_hub.html`** — add the MF2 card, `ENDPOINTS['mf2'] = '/api/momentum2/stats'`.

---

## 3. Foolproofing checklist — what could go wrong and how it's blocked

| Risk | Mitigation |
|---|---|
| **Double bet on one slot** (early bet + fallback bet both fire) | `_mf2_pending_early` keyed by `slot_start`, popped exactly once at bar close. Fallback path only runs when the pop returns nothing. Covered in §0.1 above. |
| **Early check never fires** (tick events stop arriving, or server restarts mid-bar past T+270) | Bar-close fallback handles it unconditionally — `_mf2_pending_early.pop(slot_start, None)` returns `None`, so the bar still gets bet on via the real candle color. Zero bars are ever silently dropped. |
| **Early check fires more than once for the same bar** | Guarded by `_mf2_last_early_bar` — compared against the bar's own `bar_start` (5-minute-aligned), not wall-clock seconds, so it can't double-fire even if ticks arrive in a burst right at the offset. |
| **`candle_open` not available yet** (asked for before the first 1m candle of the window has closed) | `get_candle_open()` returns `None` if not found; the early-check call is skipped for that tick (retried on the next tick — offset 270 gives 30s of ticks to find it, and the 1m candle that defines the open closes at T+60, so it is always available well before T+270). |
| **Polymarket slug not live yet at T+270** (market hasn't opened) | `_fetch_mf2_prices` polls `get_token_ids` every ~1.5s in a loop, bounded by `slot_start + MF2_ENTRY_WINDOW` (same outer bound MF1 uses for "is this entry still valid"), not by a fixed retry count. Times out cleanly with `api_error="entry_window_expired"` — the bet is still logged (direction set), just without a confirmed entry price, identical to MF1's existing failure mode. |
| **`displacement` division by zero / bad price data** | `compute_displacement` guards `candle_open <= 0` and returns `(0.0, 0.5, None)` — same "neutral, no bet" behavior as the spec's "no signal" case. |
| **CSV/DB write fails** | Both wrapped in `try/except`, logged via `logger.error`, never raises into the engine thread (mirrors `_write_momentum_csv_row`). |
| **Resolve loop double-resolves or stalls forever on a dead slug** | `update_mf2_outcome` uses the same write-once `WHERE resolution IS NULL` guard as MF1. `resolve_attempts` capped at 20 (same constant MF1 uses), then excluded from `get_unresolved_mf2_trades`. |
| **Restart mid-bar loses in-flight early prediction** | `_mf2_pending_early` is in-memory only (matches MF1's `_momentum.state` — also in-memory, not persisted). Worst case after a restart: one bar's early prediction is lost and that bar falls through to the fallback path, which still places a correct bet from the real candle color. No bar is ever left entirely unbet. |
| **Two slots colliding due to REST publish lag** | Reuses the exact `bar_start`-derived `slot_start` fix already proven for MF1 (momentum.md §9) — never derives the slot from `row["timestamp"]`. |
| **Confidence math producing `p_green` outside [0,1]** | Explicitly clamped: `p_green = max(0.0, min(1.0, p_green))`. |

---

## 4. Verification checkpoints — how to confirm each piece actually works

Run these in order after implementation. Each checkpoint should be
independently verifiable without waiting for the others.

1. **Unit-level sanity (no server needed):**
   ```python
   from momentum_strategy_mf2 import MomentumStrategyMF2
   s = MomentumStrategyMF2()
   # confident green
   print(s.on_early_check(60000, 60035))   # displacement ~0.058% > 0.05% -> p_green=1.0, "UP"
   # confident red
   print(s.on_early_check(60000, 59965))   # -> p_green=0.0, "DOWN"
   # ambiguous
   print(s.on_early_check(60000, 60005))   # small move -> p_green near 0.5 -> None
   # bar close always resolves
   print(s.on_bar_close({"open": 60000, "close": 60010}))  # "UP"
   print(s.on_bar_close({"open": 60000, "close": 59990}))  # "DOWN"
   ```
   Confirms the math and the "never None at bar close" guarantee before any
   server wiring is trusted.

2. **Server starts clean:** start uvicorn, confirm no import errors, confirm
   `GET /momentum2` returns 200, `GET /api/momentum2/stats` returns a JSON
   object with `total_bars: 0` (or existing count) and `state: "active"`.

3. **One full 5m cycle, watch the log line-by-line:**
   - At `T+270` (±1s): log line `MF2 EARLY ...` showing `p_green`, `predicted`.
   - If predicted is not None: log line from `_fetch_mf2_prices` showing
     either a secured `entry_price` or a clear `api_error`.
   - At `T+299`: log line `MF2 {CONFIRM|FALLBACK} ...`.
     - If `CONFIRM`: must reference the *same* `trade_id` as the EARLY row —
       confirms no duplicate row was created.
     - If `FALLBACK`: a brand new `trade_id`, `phase=FALLBACK`.
   - Query `data/dragon.db` (`SELECT * FROM momentum_trades_mf2 ORDER BY id DESC LIMIT 5`)
     and confirm exactly one row has `direction IS NOT NULL` per `slot_start`
     — this is the "never double-bet a slot" invariant from §3, checked
     directly against real data, not just code review.

4. **CSV correctness:** after a few cycles, open `data/momentum_MF2.csv` and
   confirm:
   - One row per 5m bar minimum (more if a SKIP_LOW_CONFIDENCE early row was
     also written).
   - `phase` is always one of `EARLY` / `FALLBACK` / `SKIP_LOW_CONFIDENCE`.
   - Every row with `direction` set also has a `slot_start` in the future
     relative to its own `ts` (or only slightly past) — confirms the timing
     fix carried over correctly from MF1.

5. **Resolution loop:** after a slot's market closes (5m + `POLYMARKET_RESOLUTION_DELAY`),
   confirm the row's `resolution`/`outcome`/`pnl_flat` get filled exactly
   once (re-check the same row 5 minutes later — values must not change a
   second time, proving the write-once guard works).

6. **Dashboard:** open `/momentum2`, confirm the confidence gauge updates
   live via the websocket within ~1s of each `T+270` event, and the trade
   table shows `phase`/`predicted`/`actual`/`confirmed` columns populating
   correctly (`confirmed` should visually read green when `predicted ==
   actual`, red when they disagree, and blank for `FALLBACK`/`SKIP_LOW_CONFIDENCE`
   rows where no prediction was made).

7. **Crash-resilience smoke test:** restart the server mid-bar (kill it
   between T+270 and T+299 on purpose), confirm on restart that the slot in
   progress at the time still gets exactly one bet logged via the fallback
   path on the next bar close — no missing bar, no duplicate bet.

---

## 5. Explicitly out of scope (matches momentum_MF2.md §10)

- Real-money execution.
- Kelly sizing (flat stake only).
- Adaptive confidence threshold.
- Multi-timeframe (1m sub-candle) confirmation layer.

---

## 6. Revision 2 — Polymarket-sourced prediction (replaces displacement-only confidence)

**Problem found in production**: the original confidence formula clamped to
`p_green = 0.0` or `1.0` the instant price displacement from the bar's open
crossed a fixed 0.05% threshold. That's well within normal reversible noise
for a 5m BTC bar — the live data immediately showed `p_green=1.000` being
wrong (predicted UP, candle actually closed red). Two compounding flaws:
no volatility awareness (same 0.05% means different things in calm vs.
volatile conditions) and no empirical calibration (a hand-picked constant,
not fit to any outcome data).

**Fix**: at the early check, fetch the price of Polymarket's own market for
the **current** (about-to-close) bar — slug `btc-updown-5m-{bar_start}`,
distinct from the **entry** slug `btc-updown-5m-{bar_start+300}` we're
betting into. That market's payout is literally "did price end above where
it started" — the same event as "does this candle close green" — and it's
been trading on real order flow for ~4.5 minutes by the time we check it
(T+270), so its price is a market-calibrated probability rather than a
guessed constant. `p_green = market_up / (market_up + market_dn)`.

The local displacement calculation is kept as a fallback (used only when the
current-bar market price can't be fetched) and is always computed and
logged alongside the final value, so the two can be compared empirically
once enough data accumulates — `p_green_source` records which one actually
drove each decision.

**Changes**:
- `momentum_strategy_mf2.py`: replaced `on_early_check` with
  `decide_direction(p_green)` (pure threshold gate) +
  `resolve_early_check(candle_open, current_price, market_p_green=None)`
  (combines market vs. local signal, always returns both for comparison).
- `server.py`: the tick-driven `_mf2_check_early_entry` now only detects the
  T+270 trigger and candle_open synchronously (no I/O on the engine thread),
  then hands off to a new async `_mf2_resolve_early_check()` which fetches
  the current-bar Polymarket price (`asyncio.to_thread`, never blocks),
  resolves the probability, writes the DB/CSV rows, and — if confident —
  schedules the existing entry-price fetch into the *next* slot exactly as
  before.
- `db.py` / CSV: added `local_p_green`, `market_up_price`, `market_dn_price`,
  `p_green_source` columns. Existing rows/files were migrated in place
  (ALTER TABLE for the live DB, header + row remap for the CSV) rather than
  dropped, preserving the production data collected before this revision.
- `config.py`: new `MF2_USE_POLYMARKET_SIGNAL` kill switch (default `True`) —
  set `False` to force pure-displacement mode for comparison/rollback
  without a code change.
- `momentum2.html`: added "Source", "Current-Bar Mkt Up/Dn", and
  "Entry Mkt Up/Dn" columns to the trade log; confidence gauge now shows
  which source drove the last decision.

**Foolproofing carried over**: the "early bet already placed" slot-dedup
logic (§3) is unaffected — it still keys off whether a `predicted_direction`
was committed, not which signal produced it. If the current-bar Polymarket
fetch fails outright, `market_p_green` stays `None` and `resolve_early_check`
falls back to displacement automatically — the bar is never silently
skipped because of a network hiccup.

**Verified in production** (not just offline): after deploying, the live
server's `/api/momentum2/stats` showed real accumulated data with mixed
`p_green_source` values (`"polymarket"` and `"displacement_fallback"`)
across dozens of real bars, confirming the fallback path engages correctly
under real network conditions, not just in simulation.

---

## 7. Revision 3 — MF2-15m / MF2-4h (same ideology, two more timeframes)

Same always-ACTIVE, bet-every-bar, Polymarket-current-bar-price-first logic
as MF2 (5m), run independently against the 15-minute and 4-hour Polymarket
BTC UP/DOWN markets. Built the same way MF1-15m/4h were built relative to
MF1 (5m) — separate strategy subclasses, separate DB tables, separate CSVs,
shared SQL/logic via tf-parameterized (`_tf`-suffixed) functions — so a bug
in one timeframe's table or trade log can't corrupt another's history.

| | MF2 (5m) | MF2-15m | MF2-4h |
|---|---|---|---|
| Strategy class | `MomentumStrategyMF2` | `MomentumStrategyMF2_15m` | `MomentumStrategyMF2_4h` |
| DB table | `momentum_trades_mf2` | `momentum_trades_mf2_15m` | `momentum_trades_mf2_4h` |
| CSV | `data/momentum_MF2.csv` | `data/momentum_MF2_15m.csv` | `data/momentum_MF2_4h.csv` |
| Page | `/momentum2` | `/momentum2/15m` | `/momentum2/4h` |
| API | `/api/momentum2`, `/api/momentum2/stats` | `/api/momentum2/15m(/stats)` | `/api/momentum2/4h(/stats)` |

**One deliberate generalization**: the early-check lead time stays a fixed
**30 seconds before bar close** for every timeframe, not a proportional
fraction of the bar length. The lead time exists purely to give the async
Polymarket fetch+entry enough wall-clock time before the next slot opens —
that requirement doesn't scale with candle length, so scaling it would be
wrong. Derived once as `_MF2_EARLY_LEAD_SECONDS = 300 - MF2_EARLY_CHECK_OFFSET`
(i.e. from the existing 5m config value) rather than adding new config keys
per timeframe.

**History reset**: per explicit instruction, `momentum_trades_mf2` (5m) and
`data/momentum_MF2.csv` were cleared (AUTOINCREMENT sequence reset to 0) at
the same time this revision shipped, so all three MF2 timeframes have a
clean, comparable starting point. MF2-15m/4h had no prior history to clear.

**Verified in production**: both new tables/CSVs received real rows within
minutes of deploy (`FALLBACK` phase on the very first bar each, as expected
since no early prediction existed yet at the moment the code went live).

**Note for future sessions**: while building this, `server.py` was observed
being edited concurrently by another process — `_mf1_pending_early` and a
parallel "predictive early entry" mechanism for MF1 appeared mid-session
(see `_mf1_pending_early`, `patch_momentum_bar_close_tf` around the MF1-15m/4h
bar-close block). That work is unrelated to MF2 and wasn't touched here, but
if you're reading this later and MF1's behavior looks different from
momentum.md's original spec, that's why — momentum.md itself wasn't updated
for it as part of this session.
