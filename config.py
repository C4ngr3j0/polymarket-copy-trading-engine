"""
config.py — the single, easy-to-edit parameters file.

Edit values here to tune the agent. NO SECRETS go in this file — the private key
and funder address live in `.env` (see .env.example). This file is safe to commit.
"""

# ---------------------------------------------------------------------------
# Who to copy
# ---------------------------------------------------------------------------
# The target's Polymarket PROXY wallet address (0x...). This is NOT the username.
# How to find it for @lovelystuff: open https://polymarket.com/@lovelystuff , then
# either read the address from the profile/share URL, or click through to one of
# their trades on Polygonscan. Paste the 0x... address below.

#surfandturf
#TARGET_WALLET = "0x0000000000000000000000000000000000000001"

#lovelystuff
#TARGET_WALLET = "0x0000000000000000000000000000000000000004"

#newdogbeginning
#TARGET_WALLET = "0x0000000000000000000000000000000000000005"

#Latina
#TARGET_WALLET = "0x0000000000000000000000000000000000000002"

#brightshieldd
TARGET_WALLET = "0x0000000000000000000000000000000000000003"

# ---------------------------------------------------------------------------
# Loop timing
# ---------------------------------------------------------------------------
POLL_INTERVAL_SEC = 60          # how often to re-sync to the target (seconds)

# ---------------------------------------------------------------------------
# Safety — START IN DRY-RUN. Flip to False only when you are ready to trade real money.
# ---------------------------------------------------------------------------
DRY_RUN = True                  # True = log intended orders, place NONE.

# ---------------------------------------------------------------------------
# Strategy tunables
# ---------------------------------------------------------------------------
ENTRY_SLIPPAGE_X = 0.10         # skip a BUY if est. avg fill > LIVE order-book mid * (1+X)
MIN_ORDER_USD = 1.0             # gaps smaller than this (USD) are ignored this cycle
                                # (also the practical Polymarket minimum ~ $1)

# Retained-upside gate (Improvement #2): only open/add a position if you still keep at
# least this fraction of the target's remaining upside-to-$1, where
#   retained = (1 - current_price) / (1 - target_entry_price).
# This blocks "chasing" a bet that already ran up far past where the target got in,
# while staying lenient at low prices (a 4x move from 0.5c barely touches the prize).
# 0.70 = fairly lenient (only blocks big run-ups). Set to 0.0 to disable (faithful mirror).
MIN_RETAINED_UPSIDE = 0.70

# Never trade into a decided market: skip if resolved/redeemable, expired, or price
# at/beyond these extremes.
RESOLVED_PRICE_HIGH = 0.98
RESOLVED_PRICE_LOW = 0.02

# ---------------------------------------------------------------------------
# Bankroll & PERMANENT circuit breakers (never remove these)
# ---------------------------------------------------------------------------
# Bankroll = live total account value (USDC cash + current value of my positions),
# recomputed every cycle.
BANKROLL_MODE = "live"

# Hard cap on the bankroll figure used for scaling. This is a permanent safety rail,
# NOT a test-phase setting. Set it to roughly 3-5x your real intended bankroll:
# high enough never to bind in normal operation, low enough to bound a runaway caused
# by a balance-read bug, a bad API response, or a fat-finger deposit.
MAX_BANKROLL_USD = 100

# Hard cap on any single order's USD size. Also permanent — bounds one bad order.
MAX_PER_TRADE_USD = 25

# ---------------------------------------------------------------------------
# Connection / account (rarely changed)
# ---------------------------------------------------------------------------
SIGNATURE_TYPE = 1              # 1 = email/Magic proxy account (this account's type)
CHAIN_ID = 137                  # Polygon mainnet
CLOB_HOST = "https://clob.polymarket.com"
DATA_API = "https://data-api.polymarket.com"
