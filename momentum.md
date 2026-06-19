# Momentum MF1 — Green Streak Strategy

A Polymarket auto-bet strategy bolted onto the Dragon Command Center. Separate from the
Dragon/Sniper signal system — it's clock-driven (fires every 5 minutes, always) rather
than condition-driven (fires when indicator thresholds align).

---

## 1. The strategy

**Core rule**: bet UP on every green 5-minute BTC candle. Stop betting after a red candle
until green resumes.

Two states:

**ACTIVE** — betting
- Green candle closes → bet UP on this Polymarket slot. Stay ACTIVE.
- Red candle closes → skip this slot, switch to WAIT.

**WAIT** — cooling off
- First green candle seen → bet UP on this slot, switch back to ACTIVE.
- Another red candle → stay in WAIT, no bet.

There is no DOWN logic in this version — a red candle only ever produces a skip, never a
DOWN bet. A separate clone (MF2) that mirrors this for DOWN streaks is a planned future
addition, not yet built.

This is intentionally a dumb, mechanical strategy with no indicator conditions (no RSI,
no volume, no VWAP). The win rate is unknown until enough paper-trade data accumulates —
that's the entire point of building it first and analyzing later.

---

## 2. Timing — how a bet lines up with Polymarket

Polymarket's BTC 5-minute UP/DOWN markets open at Unix timestamps that are multiples of
300 (`:00, :05, :10, ...` of every hour). Slug format: `btc-updown-5m-{window_start}`.

The tricky part: **the 5m candle close event does not fire exactly on the 5-minute
boundary.** It fires when the *last 1-minute candle inside that 5-minute period* closes,
which is ~1 second before the boundary. Concretely, for the 5m candle covering
`[T, T+300)`, the bar-close callback fires at approximately `T+299`.

This matters because the natural-looking code —

```python
slot_start = (now_ts // 300) * 300
```

— computes the **current** (already-running, about-to-close) slot, not the next one.
Using that gave `seconds_into_window ≈ 299` on every single bet attempt, which always
failed the 60-second entry gate. This was the actual bug that caused zero trades to log
in the first hour of testing.

**The fix**: derive the target slot from the candle's own timestamp, not wall-clock time.

```python
candle_ts  = int(row["timestamp"])     # start of the 5m candle just evaluated
slot_start = candle_ts + 300           # the slot that opens right as this candle closes
```

At the moment the bar-close fires (`now_ts ≈ candle_ts + 299`), `slot_start` is ~1 second
in the future — exactly the slot we want to bet into, and it has barely opened. The
60-second entry gate (`MOMENTUM_ENTRY_WINDOW`, in `config.py`) now correctly measures how
far *into the target slot* we are when fetching prices, guarding against server lag
rather than always failing.

---

## 3. Architecture

### Why a separate page, not a Dragon card

Dragon cards are built for condition-based signals: heat-map conditions, known win rates,
fire irregularly. MF1 fires on a clock every 5 minutes regardless of conditions, carries
persistent state (ACTIVE/WAIT), and has no win rate yet. Mixing it into the Dragon grid
would be visually and architecturally wrong. It got its own page (`/momentum`) with its
own nav link, state card, countdown timer, and trade log — separate from but reusing the
Dragon Command Center's shared header/websocket infrastructure.

### Write-first, patch-later pattern

Every 5m bar produces a DB row **immediately and synchronously** inside the engine
callback — including skipped bars (`outcome='SKIPPED'`, `direction=NULL`). This was a
second bug fix: the original version only wrote a row when a bet was placed, so if the
async Polymarket price fetch silently failed, there was zero evidence anything had run at
all (`total_bars` stayed 0 forever, indistinguishable from "the strategy never fired").

Now:
1. **Synchronous**: write the bar outcome (color, state transition, direction or skip) to
   `momentum_trades` and to a CSV file, every single 5m close, no exceptions.
2. **Asynchronous**: if a bet was placed, fire a background task that fetches Polymarket
   token IDs + prices and **patches** the same row with `entry_price`, `up_price`,
   `dn_price`, etc.

This means the trade log is always complete and debuggable even when Polymarket's API is
slow, rate-limited, or returns a stale/settled price.

---

## 4. Files

| File | Role |
|---|---|
| [momentum_strategy.py](momentum_strategy.py) | `MomentumStrategy` — the ACTIVE/WAIT state machine. Pure Python, no I/O. `on_bar_close(row)` returns `"UP"` or `None` and mutates `self.state` / `self.last_color`. |
| [server.py](server.py) | Wires the strategy into `engine_callback` on every 5m `bar_close`. Owns the `_momentum` singleton, the synchronous DB+CSV write, the async `_fetch_momentum_prices()` task, and the `_resolve_momentum_loop()` background task that settles trades once their slot closes. Exposes `/momentum`, `/api/momentum`, `/api/momentum/stats`. |
| [db.py](db.py) | `momentum_trades` SQLite table + `write_momentum_trade`, `update_momentum_prices`, `get_momentum_trades`, `get_momentum_stats`, `get_unresolved_momentum_trades`, `update_momentum_outcome`. |
| [momentum.html](momentum.html) | Dedicated page: live state card (ACTIVE/WAIT, last candle color, slot countdown, entry-window indicator), stats row (bets/wins/losses/live WR/PnL), strategy-logic explainer, full trade-log table. Polls `/api/momentum*` and listens on the shared `/ws` websocket for live `momentum_update` pushes. |
| [shared_header.js](shared_header.js) / [dashboard.html](dashboard.html) | Nav link "⚡ Momentum" added to both the shared header (used by chart/analytics/signals/polymarket pages) and the dashboard's own hardcoded header. |
| `data/momentum_MF1.csv` | Append-only CSV, one row per 5m bar (bet or skip), written alongside the DB row. This is the file for offline data analysis — see §6. |

### Config (`config.py`, all optional with safe defaults)

```python
MOMENTUM_ENABLED      = True   # kill switch
MOMENTUM_FLAT_STAKE    = 10.0  # paper-trade stake per bet, dollars
MOMENTUM_ENTRY_WINDOW  = 60    # seconds after slot opens we still consider the entry valid
```

---

## 5. Data flow, end to end

```
Binance 1m WS candle closes
  └─ data_engine.py aggregates to 5m, fires 'bar_close' when a new 5m bar completes
       └─ server.py engine_callback(), tf == "5m" branch:
            1. _momentum.on_bar_close(row)        → state machine update, returns UP/None
            2. db.write_momentum_trade({...})     → synchronous row, always written
            3. _write_momentum_csv_row({...})     → synchronous CSV append, always written
            4. queue.put_nowait(momentum_update)  → broadcast to all open /momentum tabs
            5. if direction:
                 asyncio task → _fetch_momentum_prices(trade_id, ...)
                   → get_token_ids(slug) → get_prices(...)
                   → db.update_momentum_prices(trade_id, entry_price=..., ...)

Background loop (every 60s): _resolve_momentum_loop()
  └─ db.get_unresolved_momentum_trades()
       → for each trade whose slot closed ≥ POLYMARKET_RESOLUTION_DELAY ago:
            get_market_resolution(slug, ...) → "UP" / "DOWN" / None (still pending)
            if resolved: db.update_momentum_outcome(trade_id, resolution, outcome, pnl_flat, ...)
```

---

## 6. The CSV — what it's for

`data/momentum_MF1.csv` is the artifact built specifically so the strategy can be
backtested/analyzed offline once enough data has accumulated (the plan discussed: let it
run untouched for several days, then analyze).

Columns:

```
ts, datetime_utc, candle_color, streak, btc_price,
state_before, state_after, direction,
slot_start, entry_price, up_price, dn_price,
seconds_into_window, api_error, outcome, pnl_flat
```

One row per 5-minute bar close, with no gaps — skipped bars are logged with
`direction=SKIP` rather than omitted, so the row count is a ground-truth count of how many
5m bars the strategy has actually observed since the server started. This was a deliberate
fix after the first version silently dropped skip rows, making it impossible to tell
"strategy isn't running" from "strategy is running but every candle happens to be red."

`outcome` and `pnl_flat` are filled in later by `_resolve_momentum_loop` once the
Polymarket market settles (~5+ minutes after the bet, plus `POLYMARKET_RESOLUTION_DELAY`).
Rows analyzed before resolution will show these as empty/pending.

---

## 7. Known bugs found and fixed during build

1. **404 on `/momentum`** — the FastAPI route was added to `server.py` but the running
   uvicorn process was the old one; routes only register on restart. Fix: restart the
   server process (not just refresh the browser).

2. **Zero trades after an hour of runtime** — two compounding bugs:
   - Skipped bars were never written to the DB, so there was no way to distinguish "the
     strategy isn't firing" from "every candle has been red." Fixed by writing every bar,
     bet or skip, synchronously.
   - `slot_start = (now_ts // 300) * 300` computed the *current*, already 299-seconds-old
     slot instead of the next one, because the bar-close event fires ~1 second before the
     5-minute boundary, not after it. Every bet attempt failed the 60-second entry gate as
     a result. Fixed by deriving the target slot from the candle's own timestamp
     (`candle_ts + 300`) instead of wall-clock time.

---

## 8. What's deliberately not built yet

- **MF2 (DOWN clone)** — same state machine, inverted: bet DOWN on red streaks, skip on
  green. Not implemented; same `MomentumStrategy` class can be instantiated a second time
  with a `direction="DOWN"` flag once the logic is generalized.
- **Win rate / Kelly sizing** — MF1 has no backtested win rate. `MOMENTUM_FLAT_STAKE` is a
  flat $10 paper stake, not Kelly-sized, because there's no historical edge to size
  against yet. This is intentional — the CSV exists so the win rate can be derived from
  real data first.
- **Real-money execution** — everything here is paper-trading (logs intended bets and
  fetched prices, never places an actual Polymarket order). Wiring up real order
  submission is a distinct, much higher-stakes task not attempted here.
- **1h variant** — Polymarket's 1h BTC UP/DOWN markets use a date/ET-based slug
  (`bitcoin-up-or-down-{month}-{day}-{year}-{hour}{am|pm}-et`), not the timestamp-based
  `btc-updown-{tf}-{window_start}` format used by 5m/15m/4h. Deliberately not built —
  needs a confirmed slug rule (including DST handling) before wiring it up.

---

## 9. MF1-15m and MF1-4h — same strategy, two more timeframes

Same ACTIVE/WAIT green-streak state machine as MF1, run independently against the
Polymarket 15-minute and 4-hour BTC UP/DOWN markets. Built as **separate** strategy
modules, DB tables, and CSV files per timeframe — not parameterized into one shared
table — so each timeframe's paper-trading log and state are fully independent and a bug
in one can't corrupt another's history.

| | MF1 (5m) | MF1-15m | MF1-4h |
|---|---|---|---|
| Strategy class | `MomentumStrategy` (`momentum_strategy.py`) | `MomentumStrategy15m` (`momentum_strategy_15m.py`) | `MomentumStrategy4h` (`momentum_strategy_4h.py`) |
| DB table | `momentum_trades` | `momentum_trades_15m` | `momentum_trades_4h` |
| CSV | `data/momentum_MF1.csv` | `data/momentum_MF1_15m.csv` | `data/momentum_MF1_4h.csv` |
| Page | `/momentum` | `/momentum/15m` | `/momentum/4h` |
| API | `/api/momentum`, `/api/momentum/stats` | `/api/momentum/15m`, `/api/momentum/15m/stats` | `/api/momentum/4h`, `/api/momentum/4h/stats` |
| Polymarket slug | `btc-updown-5m-{window_start}` | `btc-updown-15m-{window_start}` | `btc-updown-4h-{window_start}` |

The 15m/4h subclasses just override `id`, `name`, `tf`, `color` on the base
`MomentumStrategy` — the ACTIVE/WAIT logic itself isn't duplicated. Slug generation is
shared via `polymarket_client.get_slug_for_tf(ts, tf)`. The DB layer is internally
generic (`_mt_table(tf)` picks the table name) but exposes per-tf method names
(`write_momentum_trade_tf`, `get_momentum_stats_tf`, etc.) so callers always say which
table they mean.

`data_engine.py` needed one addition to support this: `4h` wasn't in `TF_SECONDS` or
`SCAN_TFS` before — `bar_close` was never fired for it. Both `15m` and `4h` are now
in `SCAN_TFS`. (`15m` was already there for the Dragon scanner; `4h` is new.) Binance's
REST klines API accepts `4h` as a native interval, so no aggregation changes were needed.

The shared `/ws` websocket carries all three strategies' `momentum_update` messages,
distinguished by a `"tf"` field (`"5m"` / `"15m"` / `"4h"`) so each page only reacts to
its own timeframe's broadcasts.

### Bug fixed alongside this: skipped bars never got a Polymarket price

Before this change, `_fetch_momentum_prices` only ran `if direction:` — i.e. only when a
bet was placed. Skipped slots got a DB row (color, state, streak) but no Polymarket price
at all, so there was no way to confirm the system was alive and watching a slot when it
chose not to bet. Fixed by always scheduling the price fetch, for every bar — bet or
skip. `entry_price`/`entry_token_id` still stay `NULL` on a skip (no position taken), but
`up_price`, `dn_price`, `slug`, and `seconds_into_window` are now populated whenever the
fetch lands inside `MOMENTUM_ENTRY_WINDOW`. This applies to all three timeframes (5m,
15m, 4h) since they share the same fetch logic shape.

### A second, deeper bug found while chasing the above: rows repeatedly targeting an already-bet-on slot

Even after the fix above, live rows kept showing the *same* `slot_start`/`slug` as the
row immediately before them — two consecutive bar closes, seconds or minutes apart, both
betting on a slot that had already opened (and already been bet on once). That's not the
reconnect-replay case from §3; it happened on ordinary live ticks. Two compounding causes,
both in `data_engine.py`:

1. **`_backfill_reconnect`'s off-by-one.** `current_bar = (reconnect_ts // period) * period`
   computes the period *containing* `reconnect_ts` — which is still forming, not closed.
   Every reconnect (including the one that fires moments after every server restart)
   therefore overcounted `n_missed` by one bar, "replayed" a bar that hadn't actually
   closed yet (silently clipped to whatever the last truly-closed candle was), and
   advanced `_last_scan_ts[tf]` past it. When that bar *genuinely* closed a little later,
   `_check_bar_closes`'s `bar_start <= last_scan_ts` guard should have skipped it — except:

2. **`row["timestamp"]` can lag `bar_start` by a full period exactly at the boundary.**
   `_check_bar_closes` decides *whether* to fire using `bar_start`, computed straight from
   the 1-minute candle clock — that part is always exactly on time. But the momentum code
   in `server.py` was deriving the Polymarket slot from `row["timestamp"]` (the last row of
   whatever `fetch_candles_rest` just returned) instead. Right at the instant a period
   closes, Binance's klines REST endpoint can take a moment to actually publish the
   newly-closed candle — so the fetch can still come back one period behind even though
   `bar_start` correctly says "a new bar just closed." The fix: the `bar_close` event now
   carries `bar_start` explicitly (set in `data_engine.py`, never derived from REST data),
   and `server.py` uses it directly for `slot_start = bar_start + period` instead of
   trusting `row["timestamp"]`. Combined with the `_backfill_reconnect` off-by-one fix,
   each bar now reliably targets a strictly advancing slot.

Rows that still show `api_error="entry_window_expired"` with no prices after this fix are
the legitimate remaining case: bars replayed during a real reconnect/restart gap (§3),
where the target slot has already closed by the time the bar is processed. Polymarket has
no historical CLOB price API for a slot that's already moved on, so an honest
`entry_window_expired` is correct there — there's no live price to fetch.
