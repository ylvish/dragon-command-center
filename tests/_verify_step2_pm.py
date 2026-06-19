"""Verify step 2: polymarket_trades table + 5 methods in db.py"""
import os, sqlite3, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from db import DragonDB

tmp = tempfile.mktemp(suffix="_pm_test.db")
d = DragonDB(tmp)

conn = sqlite3.connect(tmp)
conn.row_factory = sqlite3.Row

fail = 0
def check(cond, msg):
    global fail
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        fail += 1

# 1. Table exists
schema = conn.execute("SELECT sql FROM sqlite_master WHERE name='polymarket_trades'").fetchone()
check(schema is not None, "polymarket_trades table created")

# 2. Indices
idx = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='polymarket_trades'")}
for name in ["idx_pm_signal_id", "idx_pm_dragon", "idx_pm_window_end", "idx_pm_pending"]:
    check(name in idx, f"index {name} exists")

# Fake signal row so FK is satisfied
conn.execute(
    "INSERT INTO signals (id,ts,dragon_id,name,tf,direction,price,wr,kelly_bet,"
    "streak,rsi14,vratio,vwapd,atr,session,dow) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
    (999, 1700000000, "D7", "Test", "15m", "UP", 65000, 0.675, 85, 0, 35, 0.5, 0.001, 100, "london", 0),
)
conn.commit()

# 3. write_polymarket_trade
trade_id = d.write_polymarket_trade({
    "signal_id": 999,
    "dragon_id": "D7",
    "signal_type": "dragon",
    "direction": "UP",
    "tf": "15m",
    "market_asset": "BTC",
    "slug": "btc-updown-5m-1700000000",
    "window_start": 1700000000,
    "window_end": 1700000300,
    "window_index": 0,
    "up_token_id": "abc",
    "dn_token_id": "def",
    "entry_token_id": "abc",
    "entry_price": 0.52,
    "seconds_into_window": 20,
    "signal_wr": 0.675,
    "signal_strength": 72.5,
    "prob_edge": 0.155,
    "ev_per_dollar": 0.152,
    "kelly_fraction": 0.0388,
    "kelly_stake": 3.88,
    "flat_stake": 10.0,
    "btc_price_entry": 65000.0,
    "fetch_latency_ms": 120,
    "api_error": None,
    "logged_at": 1700000020,
})
check(isinstance(trade_id, int) and trade_id > 0, f"write_polymarket_trade returned id={trade_id}")

# 4. get_unresolved_polymarket_trades
rows = d.get_unresolved_polymarket_trades()
check(len(rows) == 1, "get_unresolved returns 1 pending row")
check(rows[0]["entry_price"] == 0.52, "pending row has correct entry_price")

# 5. update_polymarket_outcome
ep = 0.52
pnl_per_dollar = round((1 - ep) / ep, 4)
d.update_polymarket_outcome(
    trade_id, "UP", "WIN", pnl_per_dollar, round(10.0 * pnl_per_dollar, 2),
    round(3.88 * pnl_per_dollar, 2), resolved_at=1700000900,
)
rows_after = d.get_unresolved_polymarket_trades()
check(len(rows_after) == 0, "resolved trade no longer in unresolved list")

# Write-once guard
d.update_polymarket_outcome(trade_id, "DOWN", "LOSS", -1.0, -10.0, -3.88, resolved_at=1700001000)
row = conn.execute("SELECT resolution FROM polymarket_trades WHERE id=?", (trade_id,)).fetchone()
check(row["resolution"] == "UP", "write-once guard: resolution not overwritten")

# 6. get_polymarket_trades
check(len(d.get_polymarket_trades()) == 1, "get_polymarket_trades returns all trades")
check(len(d.get_polymarket_trades(dragon_id="D7")) == 1, "dragon_id filter works")
check(len(d.get_polymarket_trades(dragon_id="D1")) == 0, "dragon_id filter excludes others")
check(len(d.get_polymarket_trades(resolved_only=True)) == 1, "resolved_only filter works")

# 7. get_polymarket_performance
perf = d.get_polymarket_performance()
check(len(perf) == 1, "get_polymarket_performance returns 1 row")
p = perf[0]
check(p["dragon_id"] == "D7", "correct dragon_id in perf")
check(p["n_trades"] == 1, "n_trades == 1")
check(p["n_resolved"] == 1, "n_resolved == 1")
check(p["paper_wr"] == 100.0, f"paper_wr == 100.0 (got {p['paper_wr']})")
check(p["roi_flat_pct"] is not None, "roi_flat_pct is not None")

# Null guard: add a trade with api_error (no entry_price) — perf row still shows n_resolved=1 not 2
d.write_polymarket_trade({
    "signal_id": 999, "dragon_id": "D7", "signal_type": "dragon",
    "direction": "UP", "tf": "15m", "market_asset": "BTC",
    "slug": "btc-updown-5m-1700000300",
    "window_start": 1700000300, "window_end": 1700000600, "window_index": 0,
    "up_token_id": None, "dn_token_id": None, "entry_token_id": None,
    "entry_price": None,
    "seconds_into_window": 20, "signal_wr": 0.675, "signal_strength": 72.5,
    "prob_edge": None, "ev_per_dollar": None, "kelly_fraction": None,
    "kelly_stake": 0.0, "flat_stake": 10.0, "btc_price_entry": 65000.0,
    "fetch_latency_ms": 50, "api_error": "token_id_fetch_failed",
    "logged_at": 1700000320,
})
perf2 = d.get_polymarket_performance()
p2 = next(x for x in perf2 if x["dragon_id"] == "D7")
check(p2["n_trades"] == 2, "n_trades incremented to 2 after api_error row")
check(p2["n_resolved"] == 1, "n_resolved stays 1 (api_error row excluded from resolution)")

conn.close()
d._conn.close()
os.unlink(tmp)

print()
print("=" * 50)
print(f"RESULT: {'ALL PASS' if fail == 0 else str(fail) + ' FAILURE(S)'}")
print("=" * 50)
sys.exit(1 if fail else 0)
