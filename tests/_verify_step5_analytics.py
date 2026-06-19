"""Verify step 5: analytics.html Polymarket Paper Trading section."""
import sys, re
from pathlib import Path

src = (Path(__file__).parent.parent / "analytics.html").read_text(encoding="utf-8")

fail = 0
def check(cond, msg):
    global fail
    print(("  PASS  " if cond else "  FAIL  ") + msg)
    if not cond:
        fail += 1

# 1. No broken HTML — basic well-formedness checks
check(src.count("<html") == 1,   "single <html> tag")
check(src.count("</html>") == 1, "single </html> closing tag")
check(src.count("<body") == 1,   "single <body> tag")
check(src.count("</body>") == 1, "single </body> closing tag")
check(src.count("<script") == src.count("</script>"), "<script> tags balanced")
check(src.count("<style>") == src.count("</style>"),   "<style> tags balanced")

# 2. Section header present
check("Polymarket Paper Trading" in src, "Section heading 'Polymarket Paper Trading' present")

# 3. Coverage stat elements
for eid in ["pmTotal", "pmResolved", "pmPending", "pmPaperWR", "pmPnlFlat", "pmAvgEV"]:
    check(f'id="{eid}"' in src, f"stat element #{eid} present")

# 4. Per-strategy table
check('id="pmPerfBody"' in src,            "pmPerfBody tbody present")
check("/api/polymarket/performance" in src, "/api/polymarket/performance endpoint fetched")
for col in ["Strategy", "TF", "Dir", "Logged", "Resolved", "Paper WR",
            "Avg Entry", "Avg Edge", "Avg EV/$", "ROI (flat)"]:
    check(col in src, f"perf table column '{col}' present")

# 5. Recent trades table
check('id="pmTradesBody"' in src,    "pmTradesBody tbody present")
check("/api/polymarket?limit=100" in src, "/api/polymarket?limit=100 endpoint fetched")
for col in ["Time (UTC)", "Strategy", "Entry Price", "Secs In", "EV/$", "Outcome"]:
    check(col in src, f"trades table column '{col}' present")

# 6. JS functions
for fn in ["loadPolymarket", "renderPolymarketPerf", "renderPolymarketTrades"]:
    check(f"function {fn}" in src, f"JS function {fn}() defined")

# 7. Both loads wired into init()
check(src.count("loadPolymarket()") >= 2,   "loadPolymarket() called in init() + interval")
check("setInterval(loadPolymarket, 60000)" in src, "loadPolymarket on 60s interval")

# 8. "How to read this" note
check("crowd underprices" in src, '"crowd underprices" explanatory note present')
check("go-live" in src,           '"go-live" call-to-action present')

# 9. Empty state message
check("No Polymarket trades logged yet" in src, "empty state message for zero trades")

# 10. Existing analytics section not broken (key elements still present)
check('id="topDragons"' in src,   "existing topDragons table still present")
check('id="totalSignals"' in src, "existing totalSignals element still present")
check("loadAnalytics" in src,     "existing loadAnalytics function still present")

print()
print("=" * 52)
print(f"RESULT: {'ALL PASS' if fail == 0 else str(fail) + ' FAILURE(S)'}")
print("=" * 52)
sys.exit(1 if fail else 0)
