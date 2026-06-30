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
# Target's total net worth (cash + positions) — YOUR estimate, in USD
# ---------------------------------------------------------------------------
# We size every position as the SAME fraction of YOUR money that the target
# commits of HIS: K = my_capital / TARGET_EQUITY_USD, then we hold K x (his
# shares). So if he puts 76% of his wealth on a bet, you put ~76% of yours.
#
# His idle cash is NOT readable anywhere (verified — on-chain balance and the
# Data API both hide it), so YOU supply this number. Estimate it as roughly his
# biggest recent bet, rounded UP (he's at least that big, plus dry powder).
#   - Errors fail SAFE: guess too HIGH -> you trade smaller (conservative).
#     Only guessing too low makes you over-deploy. When unsure, round up.
#   - It's a dial, not a precise calibration: if the bot sits on idle cash while
#     he's clearly heavily invested, lower it; if it deploys too hard, raise it.
# 0 = unset -> the bot refuses to start (forces a conscious choice). Override
# per-bot in .env with TARGET_EQUITY_USD.
TARGET_EQUITY_USD = 0.0

# ---------------------------------------------------------------------------
# MULTI-TARGET mode (copy several wallets from ONE account) — configured in .env
# ---------------------------------------------------------------------------
# Add numbered lines in .env to copy more than one target at once:
#   TARGET_1=<wallet>,<peak>,<budget>,<label>
#   TARGET_2=<wallet>,<peak>,<budget>,<label>
# where <peak> is the "Peak deployment" from estimate_equity.py, <budget> is the max $
# you dedicate to copying that guy when he's fully deployed, and <label> names him in logs.
# If ANY TARGET_n line exists, the bot copies all of them and IGNORES the single-target
# TARGET_WALLET / TARGET_EQUITY_USD above. Each guy's scale: K = budget / (peak x EQUITY_MARGIN).
#
# EQUITY_MARGIN: the bot multiplies every target's peak by this (one "conservatism" dial;
# higher = trade smaller = safer). GLOBAL_CAP_USD: a SOFT reference shown in the log
# ("deploying $X / $cap") — your REAL cap is simply what you deposit into the account.
EQUITY_MARGIN = 1.25
GLOBAL_CAP_USD = 0.0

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
# Self-trade isolation — markets the bot must NEVER touch (see src/filters.py)
# ---------------------------------------------------------------------------
# Lets you run YOUR OWN bets (e.g. an Elon/Trump tweet-count bot) in the SAME wallet
# without this copy bot fighting them. Any position whose title/slug matches a rule is
# removed from BOTH books before the strategy runs — never bought, never sold, never
# counted in sizing; it just sits, untouched.
#
# A rule is an AND-group of substrings (joined by "+"); rules are separated by commas.
# A position is ignored if it matches ANY rule (every term of that rule is in its
# title + slug + eventSlug, case-insensitive). The tweet markets recur weekly with new
# ids, but their title/slug always contains "tweet" + the person's name, so these
# keyword rules auto-cover next week's markets with no upkeep. Override per-bot in .env
# with IGNORE_MARKET_RULES. Empty string = filter OFF (bot touches everything).
#
# Default rules cover two other bots sharing this wallet:
#   tweet+musk / tweet+elon / tweet+trump  -> the Elon/Trump tweet-count bot
#   updown                                 -> the crypto "Up or Down" bot. Every such market
#       (BTC/ETH/SOL/... at 5m/15m/1h/...) has slug "<coin>-updown-<tf>-<ts>", so "updown"
#       catches them all. To ignore ONLY the 5-minute ones instead, use "updown-5m".
IGNORE_MARKET_RULES = "tweet+musk, tweet+elon, tweet+trump, updown"

# USDC to leave untouched for your OTHER bot(s) in this shared wallet. Subtracted from
# the copy bot's bankroll (my_capital) before sizing, so it won't spend cash the tweet
# bot needs. Single-target sizing only — in MULTI-target mode exposure is bounded by each
# target's budget, not by my_capital, so size that down directly instead. 0 = no reserve.
BANKROLL_RESERVE_USD = 0.0

# ---------------------------------------------------------------------------
# Bankroll & PERMANENT circuit breakers (never remove these)
# ---------------------------------------------------------------------------
# my_capital = cash + cost-basis of my LIVE positions + value of my RESOLVED
# positions. Cost-basis (what I PAID) is used for live bets so a price wiggle on
# an open position does NOT change my_capital -> no churn / no trimming winners.
# When a bet WINS and resolves it converts to (higher) value/cash, so my_capital
# grows on realized profit and shrinks on realized loss ("win $100 -> play with
# $400"). This is the "my money" half of K = my_capital / TARGET_EQUITY_USD.
BANKROLL_MODE = "realized"

# Hard cap on my_capital. Permanent safety rail, NOT a test-phase setting. Because
# my_capital is now cost-basis (price-stable), this cap binding no longer causes
# churn. Set it to roughly 3-5x your real intended capital: high enough never to
# bind in normal operation, low enough to bound a runaway from a balance-read bug,
# a bad API response, or a fat-finger deposit.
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
