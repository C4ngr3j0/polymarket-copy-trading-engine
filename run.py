"""
run.py — entrypoint. Polls the target wallet and syncs my holdings to match,
scaled by portfolio weight to my live bankroll.

Two run modes:
  python run.py          forever-loop (do a cycle, sleep POLL_INTERVAL_SEC, repeat).
                         Best for local watching/testing.
  python run.py --once   do exactly one cycle then exit. Used by the cron wrapper on
                         the server — cron re-runs it each minute, so there is no
                         long-lived process to babysit. A failed run exits non-zero so
                         the wrapper can fire a Telegram alert.

Optional flags (combine with the modes above):
  --verbose    log every skip/noop/hold line (same as VERBOSE=true). For inspection.
  --dry-run    force dry-run ON regardless of .env (safe override; never forces live).

Keep DRY_RUN = True (config.py) until you've watched a few cycles and trust the output.
"""
from __future__ import annotations

import dataclasses
import sys
import time

from src.settings import load_settings, ConfigError
from src.logsetup import get_logger
from src.data_api import fetch_positions
from src.polymarket import PolyClient, AuthError, BUY, SELL
from src import strategy, gates

log = get_logger()


def run_cycle(client: PolyClient, s) -> None:
    # 1. target positions
    target = fetch_positions(s.data_api, s.target_wallet)
    # 2. my positions + cash -> my_capital (realized-equity; capped by circuit breaker).
    #    Cost-basis for live bets (price-stable -> no churn) + value for resolved bets
    #    (realized P&L). See strategy.realized_capital.
    mine = fetch_positions(s.data_api, s.funder)
    cash = client.get_cash_balance()
    raw_capital = strategy.realized_capital(
        mine, cash, price_high=s.resolved_price_high, price_low=s.resolved_price_low,
    )
    my_capital = min(raw_capital, s.max_bankroll_usd)

    # Target's live (tradeable) value — context for the log only; sizing uses the
    # estimated equity, not this. K = my_capital / target_equity = my fraction-per-his.
    # Pre-format with f-strings: %-style logging does not support the ',' thousands flag.
    live_value = sum(
        p.current_value for p in target
        if gates.is_tradeable(p.cur_price, p.redeemable, p.end_date,
                              price_high=s.resolved_price_high,
                              price_low=s.resolved_price_low)
    )
    k = my_capital / s.target_equity_usd if s.target_equity_usd > 0 else 0.0

    capped = " (CAPPED by MAX_BANKROLL_USD)" if raw_capital > s.max_bankroll_usd else ""
    log.info(
        "Cycle: target=%d positions | me=%d positions | target live $%s | "
        "cash $%.2f | my_capital $%.2f%s | equity est $%s | K %.6g",
        len(target), len(mine), f"{live_value:,.2f}",
        cash, my_capital, capped, f"{s.target_equity_usd:,.0f}", k,
    )

    # 3-5. compute the plan
    plan = strategy.compute_plan(strategy.PlanInputs(
        target_positions=target,
        my_positions=mine,
        my_capital=my_capital,
        target_equity=s.target_equity_usd,
        min_order_usd=s.min_order_usd,
        max_per_trade_usd=s.max_per_trade_usd,
        price_high=s.resolved_price_high,
        price_low=s.resolved_price_low,
        min_retained_upside=s.min_retained_upside,
    ))

    # Actions (BUY/SELL) are logged in full by their handlers. The "quiet" categories
    # (resolved-skips, below-min NOOPs, holds) are only summarised — for a large target
    # these can be hundreds of lines per cycle and would flood the logs.
    skipped = noop = held = runup = 0
    for d in plan:
        if d.kind == strategy.BUY:
            _handle_buy(client, s, d)
        elif d.kind == strategy.SELL:
            _handle_sell(client, d)
        elif s.verbose:
            # VERBOSE=true: log every quiet decision in full (which market + why).
            log.info("%-5s %s [%s] — %s", d.kind, _short(d.title), d.outcome, d.reason)
        elif d.kind == strategy.SKIP:
            skipped += 1
        elif d.kind == strategy.NOOP:
            noop += 1
        elif d.kind == strategy.HOLD_REDEEM:
            held += 1
        elif d.kind == strategy.RUNUP:
            runup += 1

    if not s.verbose:
        quiet = []
        if skipped:
            quiet.append(f"{skipped} skipped (resolved/decided)")
        if runup:
            quiet.append(f"{runup} skipped (ran up past entry)")
        if noop:
            quiet.append(f"{noop} below min-order")
        if held:
            quiet.append(f"{held} held for redemption")
        if quiet:
            log.info("No action: %s", " | ".join(quiet))


def _handle_buy(client: PolyClient, s, d) -> None:
    # Entry-price gate: estimate the average fill over the LIVE book and compare it to
    # the LIVE midpoint * (1 + X). The reference must come from the order book (where the
    # order executes), NOT the Data API position price (d.cur_price), which can diverge.
    asks, bids = client.get_book(d.token_id)
    est = gates.estimate_avg_fill(asks, d.usd)

    if est.filled_shares <= 0:
        log.info("SKIP  BUY %s [%s] — empty/at-extreme book, no liquidity",
                 _short(d.title), d.outcome)
        return

    ref = gates.midpoint(asks, bids)
    if ref is None or ref <= 0:
        log.info("SKIP  BUY %s [%s] — no live reference price (book one-sided/empty)",
                 _short(d.title), d.outcome)
        return

    # Re-check the decided/extreme filter against the LIVE price too: the resolved gate in
    # strategy uses the Data API price, which can be stale and disagree with the live book
    # (e.g. list says 0.10 but the book is at 0.01). Catch a decided market here as well.
    if ref <= s.resolved_price_low or ref >= s.resolved_price_high:
        log.info("SKIP  BUY %s [%s] — live price %.4f is decided (outside %.2f–%.2f)",
                 _short(d.title), d.outcome, ref, s.resolved_price_low, s.resolved_price_high)
        return

    ceiling = ref * (1 + s.entry_slippage_x)
    if est.avg_price > ceiling:
        log.info(
            "SKIP  BUY %s [%s] — est avg fill %.4f > %.4f (live mid %.4f * (1+%.2f))",
            _short(d.title), d.outcome, est.avg_price, ceiling, ref, s.entry_slippage_x,
        )
        return

    # Don't-chase gate, re-checked against the LIVE average-fill price (what we ACTUALLY
    # pay, depth-aware) — not the laggy Data API price the strategy pre-filter used. In a
    # fast market the feed lags the book, so a run-up can pass the pre-filter and only show
    # up here at the true fill price. retained = (1 - fill) / (1 - target_entry).
    if s.min_retained_upside > 0:
        retained = gates.retained_upside(est.avg_price, d.entry_price)
        if retained < s.min_retained_upside:
            log.info(
                "SKIP  BUY %s [%s] — live fill %.4f ran up past entry %.3f "
                "(keep %.0f%% < min %.0f%%)",
                _short(d.title), d.outcome, est.avg_price, d.entry_price,
                retained * 100, s.min_retained_upside * 100,
            )
            return

    log.info("BUY   %s [%s] — $%.2f (est avg %.4f, live mid %.4f) — %s",
             _short(d.title), d.outcome, d.usd, est.avg_price, ref, d.reason)
    client.place_market_order(token_id=d.token_id, side=BUY, amount=d.usd,
                              label=f"{_short(d.title)} [{d.outcome}]")


def _handle_sell(client: PolyClient, d) -> None:
    if d.shares <= 0:
        log.info("NOOP  SELL %s [%s] — nothing to sell", _short(d.title), d.outcome)
        return
    log.info("SELL  %s [%s] — %.4f shares — %s",
             _short(d.title), d.outcome, d.shares, d.reason)
    client.place_market_order(token_id=d.token_id, side=SELL, amount=d.shares,
                              label=f"{_short(d.title)} [{d.outcome}]")


def _short(title: str, n: int = 48) -> str:
    return title if len(title) <= n else title[: n - 1] + "…"


def main() -> None:
    args = sys.argv[1:]
    once = "--once" in args
    verbose_cli = "--verbose" in args   # same effect as VERBOSE=true in .env / env
    dry_cli = "--dry-run" in args       # force dry-run ON (safe override; can't force live)

    try:
        s = load_settings()
    except ConfigError as e:
        log.error("Startup blocked.\n%s", e)
        raise SystemExit(1)

    overrides = {}
    if verbose_cli and not s.verbose:
        overrides["verbose"] = True
    if dry_cli and not s.dry_run:
        overrides["dry_run"] = True
    if overrides:
        s = dataclasses.replace(s, **overrides)

    mode = "DRY-RUN (no real orders)" if s.dry_run else "LIVE TRADING (real money)"
    log.info("Starting copy-trader [%s] — %s | target %s | %s",
             s.bot_label, mode, s.target_wallet,
             "single cycle (--once)" if once else f"poll {s.poll_interval_sec}s")

    # --- one-shot mode (cron): one cycle, any failure -> non-zero exit for the wrapper ---
    if once:
        try:
            client = PolyClient(s)
            run_cycle(client, s)
        except Exception:  # noqa: BLE001
            log.exception("Run failed (--once) — exiting non-zero so the cron wrapper alerts.")
            raise SystemExit(1)
        log.info("Single cycle complete.")
        return

    # --- forever-loop mode (local) ---
    try:
        client = PolyClient(s)
    except AuthError as e:
        log.error("Authentication failed — see message below. This may be a hard "
                  "blocker for email/Magic accounts.\n%s", e)
        raise SystemExit(2)

    while True:
        try:
            run_cycle(client, s)
        except AuthError:
            # Order/auth failure mid-run: do not silently retry forever.
            log.exception("Auth/order failure during cycle — stopping so it isn't masked.")
            raise SystemExit(3)
        except Exception:  # noqa: BLE001 - one bad cycle shouldn't kill the loop
            log.exception("Cycle failed (transient?) — continuing to next poll.")

        time.sleep(s.poll_interval_sec)


if __name__ == "__main__":
    main()
