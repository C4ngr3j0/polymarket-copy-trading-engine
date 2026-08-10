# Polymarket Copy-Trading Engine

A Python engine that mirrors the positions of selected Polymarket traders into a
small account, live, via the Polymarket CLOB V2 API. It ran (and traded) with real
money on an AWS instance, polling every 10–60 seconds via cron.

This repo is published as an engineering portfolio piece. The commit history is the
real development history of a live trading system: design, redesign after a
documented failure, testing, deployment, and iteration on real results.

> **Not financial advice, and not a plug-and-play product.** Copy-trading carries
> slippage, timing and counterparty-selection risk; the honest lessons below include
> losing nights. Everything runs in dry-run by default.

---

## What it does

Each cycle the engine:

1. Fetches the target trader's open positions and its own (public Data API).
2. Computes a desired holding for every position: `desired_shares = K × target_shares`,
   where `K = my_capital / TARGET_EQUITY_USD` — i.e. commit the same *fraction* of my
   money that the target commits of theirs.
3. Compares desired vs. actual holdings and closes the **share gap** with market
   orders — subject to a set of safety gates (below).
4. Positions the target no longer holds are exited (live markets) or held to
   redemption (resolved markets — never fire-sold).

The design is **stateless**: every cycle recomputes everything from public data. No
position ledger, no accumulator. Small gaps self-correct; a crashed cycle costs
nothing but 10 seconds.

**Multi-target mode** mirrors N wallets from one account: each target gets its own
budget and scale factor, and their scaled books are summed into one synthetic
portfolio that the same gap logic then executes — no per-target attribution state
needed, because desired holdings are additive.

## The interesting engineering decision: shares, not dollars

The first version sized positions by **dollar weight** (`desired_$ = target_weight ×
bankroll`). Live trading exposed two structural flaws, forensically documented in
[DESIGN.md](DESIGN.md) §7.3:

- **Price churn:** when a held position's price rose, its dollar weight rose, so the
  bot "rebalanced" — selling winners on the way up and re-buying dips the target
  never traded. Pure spread bleed.
- **The lone-position blind spot:** a single open position is always 100% of the
  target's live book, so a $9.82 leftover bet once attracted the entire bankroll.

The fix was to mirror **share counts** instead: a share count only changes when
someone actually *trades*, so price moves alone can never trigger an order. Scale-in
and scale-out are captured directly; a tiny position maps to a tiny copy. The
redesign is covered by regression tests
(`test_price_move_alone_is_noop_does_not_trim_winner`,
`test_reckless_tiny_single_position_is_ignored`, …) and was validated over a
multi-day live run.

## Safety gates

Orders pass through independent, unit-tested gates:

| Gate | Purpose |
|---|---|
| Resolved-market filter | Never trade into decided markets (redeemable, or price ≤2¢ / ≥98¢) |
| Minimum order | Ignore gaps below `MIN_ORDER_USD` — they self-correct |
| Retained-upside ("don't chase") | Skip a buy if the price ran up so far past the target's entry that `<70%` of the win-prize remains |
| Live-book slippage gate | Walk the live order book depth; skip if the estimated average fill exceeds live midpoint × (1+X). The live book, not the cached API price — they diverge in fast markets |
| Circuit breakers | Hard caps `MAX_BANKROLL_USD` / `MAX_PER_TRADE_USD` bound any runaway |
| Self-trade isolation | An `.env` rule list marks markets the engine must never touch, so manual positions can coexist in the same wallet |

Bankroll is measured as **realized equity**: cash + cost basis of open bets + value
of resolved bets. Unrealized price swings don't change it (no churn); realized wins
grow it.

## Architecture

```
run.py               orchestration: poll loop / single-shot cron mode, order execution
config.py            tunables (committed; every value .env-overridable per bot)
src/
  strategy.py        PURE decision core: gap logic -> list[Decision]   (no I/O)
  gates.py           PURE helpers: filters, book-walking fill estimator (no I/O)
  filters.py         self-trade isolation rules
  settings.py        config + .env loading and validation, multi-target parsing
  data_api.py        Data API positions client (paged, retrying)
  polymarket.py      CLOB V2 client wrapper: auth, order book, market orders
  logsetup.py        stdout/stderr split so cron separates normal logs from errors
tests/               71 network-free unit tests over the decision core
find_targets.py      leaderboard scanner: ranks copy candidates by hold time & ROI
estimate_equity.py   trade-history replay: estimates a wallet's peak deployment
get_port_val.py      candidate diagnostic: book concentration & copyability
```

All decision logic is pure and tested; network I/O is isolated at the edges.
Operational details (cron + flock single-instance lock, Telegram crash alerts,
log rotation) are in [DEPLOY.md](DEPLOY.md).

## Honest results & lessons

Documented in [DESIGN.md](DESIGN.md) §8 with real numbers:

- **Target selection dominates everything.** Copying a ~20k-trades/day live-sports
  trader lost ~50% of a small test bankroll in one night — 1,067 orders, each
  crossing the spread. The same engine copying a slow "conviction holder" produced a
  clean +17% day, with zero churn, validated position-by-position.
- **You cannot copy speed.** A fast trader's edge lives in entry timing; a mirror
  enters seconds later at a worse price and captures a diluted — often negative —
  version of their return. Slow holders (hours-to-days) are the only copyable
  profile, which is what `find_targets.py` screens for (median hold time, not P&L).
- **A merge isn't a sell.** Traders who hold both sides of a market can merge the
  pair back into $1 cash on-chain; a mirror that only sees positions disappear will
  sell instead. Cost: the spread. Documented as a known limitation.

## Running it

```
pip install -r requirements.txt
cp .env.example .env        # keys + per-bot config; never committed
python -m pytest -q         # 71 tests, no network needed
python run.py --dry-run     # logs intended trades, places nothing
```

Going live requires editing `DRY_RUN=false` in `.env` by hand — there is
deliberately no `--live` flag. Note that Polymarket restricts order placement in
some jurisdictions; the engine must be operated from a permitted one.
