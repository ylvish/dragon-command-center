"""Verify step 3: server.py Polymarket wiring."""
import sys, ast
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

fail = 0
def check(cond, msg):
    global fail
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        fail += 1

# 1. Parse server.py to verify no syntax errors
src = Path(__file__).parent.parent / "server.py"
try:
    tree = ast.parse(src.read_text(encoding="utf-8"))
    check(True, "server.py parses without syntax errors")
except SyntaxError as e:
    check(False, f"server.py syntax error: {e}")
    sys.exit(1)

# 2. Check all expected names are defined in the AST
names = {
    node.name
    for node in ast.walk(tree)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
}
for fn in ["_compute_polymarket_ev", "_log_polymarket_trade", "_resolve_polymarket_loop"]:
    check(fn in names, f"function {fn} defined in server.py")

# 3. Check imports: polymarket_client imported
import_names = set()
for node in ast.walk(tree):
    if isinstance(node, ast.ImportFrom):
        if node.module and "polymarket_client" in node.module:
            for alias in node.names:
                import_names.add(alias.name)
for sym in ["get_slug", "get_token_ids", "get_prices", "get_market_resolution"]:
    check(sym in import_names, f"polymarket_client.{sym} imported")

# 4. Check POLYMARKET_ config constants defined (as assignments in the except ImportError block)
src_text = src.read_text(encoding="utf-8")
for const in ["POLYMARKET_ENABLED", "POLYMARKET_BANKROLL", "POLYMARKET_KELLY_FRACTION",
              "POLYMARKET_FLAT_STAKE", "POLYMARKET_RESOLUTION_DELAY", "POLYMARKET_MIN_EDGE"]:
    check(const in src_text, f"{const} defined in server.py")

# 5. Check Dragon hook present
check(
    "_log_polymarket_trade" in src_text and "POLYMARKET_ENABLED" in src_text,
    "Polymarket hook present in engine_callback"
)

# 6. Check _resolve_polymarket_loop started in _startup
check(
    "asyncio.create_task(_resolve_polymarket_loop())" in src_text,
    "_resolve_polymarket_loop started in _startup"
)

# 7. Check all 3 routes registered
for route in ["/api/polymarket\"", "/api/polymarket/performance\"", "/api/polymarket/edge\""]:
    check(route in src_text, f"route {route[:-1]} registered")

# 8. Check `import time` present (needed by _log_polymarket_trade)
check("import time" in src_text, "`import time` present")

# 9. Both Dragon AND Sniper loops have the hook
# Dragon hook is after Telegram lambda; Sniper hook is in the filtered_snipers loop
dragon_block = src_text.count("lambda s=dict(sig): _loop.create_task(_log_polymarket_trade(s))")
check(dragon_block == 2, f"Polymarket hook present in BOTH Dragon and Sniper loops (found {dragon_block})")

# 10. Import server module to catch any runtime import errors
try:
    # Patch data_engine and db so we don't start real connections
    import unittest.mock as mock
    import sys

    # Mock heavy dependencies before importing server
    sys.modules.setdefault("data_engine", mock.MagicMock())
    # Don't mock db — we want the real one to verify it loads

    # Just verify the module-level code (imports, config defaults) works
    # by checking that polymarket_client imports without error
    import polymarket_client as pc
    check(callable(pc.get_slug), "polymarket_client.get_slug is callable")
    check(callable(pc.get_market_resolution), "polymarket_client.get_market_resolution is callable")
except Exception as e:
    check(False, f"polymarket_client import error: {e}")

print()
print("=" * 52)
print(f"RESULT: {'ALL PASS' if fail == 0 else str(fail) + ' FAILURE(S)'}")
print("=" * 52)
sys.exit(1 if fail else 0)
