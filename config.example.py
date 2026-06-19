"""
config.py — Secrets configuration (DO NOT COMMIT)

Copy this to config.py and fill in your Telegram details.
config.py is in .gitignore and stays on your machine only.
"""

# Telegram alerts (optional)
# Get these from BotFather on Telegram (@BotFather)
TELEGRAM_ENABLED = False
TELEGRAM_BOT_TOKEN = "YOUR_BOT_TOKEN_HERE"
TELEGRAM_CHAT_ID = "YOUR_CHAT_ID_HERE"

# Telegram signal threshold (0-100)
# Only alert if signal strength >= this value
TELEGRAM_MIN_STRENGTH = 75

# Public URL of this server — used in Telegram alert links
# Change to your server's address if deployed remotely (e.g. "http://myserver.com:8080")
SERVER_URL = "http://localhost:8080"

# Kelly position sizing
# kelly_bet shown on each signal = BANKROLL * KELLY_FRACTION * (2*wr - 1)
# Set BANKROLL to your actual account size in dollars.
# KELLY_FRACTION = 0.25 means quarter-Kelly (recommended for small sample sizes).
BANKROLL = 1000      # your account size in USD
KELLY_FRACTION = 0.25  # fraction of full Kelly to apply

# Email alerts (future)
# EMAIL_ENABLED = False
# EMAIL_FROM = "your@email.com"
# EMAIL_PASSWORD = "your_app_password"
# EMAIL_TO = "trader@email.com"

# ── Polymarket paper-trading logger ─────────────────────────────────────────
POLYMARKET_ENABLED          = True    # master switch
POLYMARKET_BANKROLL         = 1000.0  # virtual bankroll for the (logged) Kelly stake
POLYMARKET_KELLY_FRACTION   = 0.25    # quarter-Kelly for the logged Kelly stake
POLYMARKET_FLAT_STAKE       = 10.0    # the real plan: flat small ticket per signal
POLYMARKET_RESOLUTION_DELAY = 300     # seconds after window_end before checking outcome
POLYMARKET_MIN_EDGE         = 0.0     # min prob_edge for a NON-ZERO kelly_stake
                                      #   (0.0 = always size on any positive edge)
                                      #   NOTE: this never gates logging — every signal
                                      #   is logged regardless. It only affects kelly_stake.

# ── Momentum MF1 (Green Streak) paper-trading logger ────────────────────────
# All optional — server.py falls back to these exact defaults if config.py
# doesn't define them.
MOMENTUM_ENABLED      = True    # kill switch
MOMENTUM_FLAT_STAKE   = 10.0    # paper-trade stake per bet, dollars
MOMENTUM_ENTRY_WINDOW = 60      # seconds after slot open still considered a valid entry

# ── Momentum MF2 (Pure Continuation + Predictive Early Entry) ───────────────
# See momentum_MF2.md for the full spec. Also optional, same fallback pattern.
MF2_ENABLED                = True     # kill switch
MF2_FLAT_STAKE             = 10.0     # paper-trade stake per bet, dollars
MF2_ENTRY_WINDOW           = 60       # seconds after slot open still considered valid
MF2_EARLY_CHECK_OFFSET     = 270      # seconds into the 5m bar to fire the early check
MF2_CONFIDENCE_THRESHOLD   = 0.70     # p_green must be >= this (or <= 1-this) to bet early
MF2_CONFIDENT_DISPLACEMENT = 0.0005   # 0.05% price move from candle open = full confidence
                                       #   (fallback only — see MF2_USE_POLYMARKET_SIGNAL)
MF2_USE_POLYMARKET_SIGNAL  = True      # prefer the CURRENT bar's own Polymarket market price
                                       #   (it's been trading on real order flow for ~4.5min by
                                       #   the time we check it) over the local displacement
                                       #   heuristic above. Falls back to displacement only if
                                       #   that market's price can't be fetched. See
                                       #   MF2_IMPLEMENTATION_PLAN.md Revision 2.
MF2_RESOLUTION_DELAY       = 120      # fixed seconds after a market's own window_end before
                                       #   querying Gamma for settlement, regardless of tf (5m/15m/4h)
