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
from src import strategy, gates, filters

log = get_logger()


def run_cycle(client: PolyClient, s) -> None:
    """Sync my holdings to the target(s). Dispatches to single- or multi-target planning."""
    plan = _multi_plan(client, s) if s.multi else _single_plan(client, s)
    if plan is None:
        return   # a target read failed this cycle — skip safely, retry next minute
    _execute_plan(client, s, plan)


def _single_plan(client: PolyClient, s):
    """Original single-target path: size by realized-capital / one target's equity."""
    target, t_ign = filters.partition(
        fetch_positions(s.data_api, s.target_wallet), s.ignore_rules)
    mine, m_ign = filters.partition(
        fetch_positions(s.data_api, s.funder), s.ignore_rules)
    _note_ignored("target", t_ign)
    _note_ignored("self-held", m_ign)
    cash = client.get_cash_balance()
    # Reserve cash for any OTHER bot sharing this wallet (e.g. the tweet bot): subtract it
    # before sizing so the copy bot won't spend USDC the other bot needs. Floored at 0.
    raw_capital = max(0.0, strategy.realized_capital(
        mine, cash, price_high=s.resolved_price_high, price_low=s.resolved_price_low,
    ) - s.bankroll_reserve_usd)
    my_capital = min(raw_capital, s.max_bankroll_usd)

    live_value = sum(
        p.current_value for p in target
        if gates.is_tradeable(p.cur_price, p.redeemable, p.end_date,
                              price_high=s.resolved_price_high, price_low=s.resolved_price_low)
    )
    k = my_capital / s.target_equity_usd if s.target_equity_usd > 0 else 0.0
    capped = " (CAPPED by MAX_BANKROLL_USD)" if raw_capital > s.max_bankroll_usd else ""
    log.info(
        "Cycle: target=%d positions | me=%d positions | target live $%s | "
        "cash $%.2f | my_capital $%.2f%s | equity est $%s | K %.6g",
        len(target), len(mine), f"{live_value:,.2f}",
        cash, my_capital, capped, f"{s.target_equity_usd:,.0f}", k,
    )
    return strategy.compute_plan(strategy.PlanInputs(
        target_positions=target, my_positions=mine,
        my_capital=my_capital, target_equity=s.target_equity_usd,
        min_order_usd=s.min_order_usd, max_per_trade_usd=s.max_per_trade_usd,
        price_high=s.resolved_price_high, price_low=s.resolved_price_low,
        min_retained_upside=s.min_retained_upside,
    ))


def _multi_plan(client: PolyClient, s):
    """Multi-target path: each guy sized by his own budget, summed into one combined book.

    SAFETY: if ANY target's positions fail to load, we return None to skip the whole cycle
    rather than risk treating a wallet as 'holds nothing' and dumping its mirrored positions.
    """
    target_books = []
    for tgt in s.targets:
        try:
            pos = fetch_positions(s.data_api, tgt.wallet)
        except Exception:  # noqa: BLE001
            log.warning("Target %s (..%s) read failed — skipping this cycle (no trades), "
                        "retry next minute.", tgt.label, tgt.wallet[-6:])
            return None
        pos, t_ign = filters.partition(pos, s.ignore_rules)
        _note_ignored(f"{tgt.label}", t_ign)
        target_books.append((tgt.k, tgt.label, pos))

    try:
        mine = fetch_positions(s.data_api, s.funder)
    except Exception:  # noqa: BLE001
        log.warning("My own positions read failed — skipping this cycle (no trades), "
                    "retry next minute.")
        return None
    mine, m_ign = filters.partition(mine, s.ignore_rules)
    _note_ignored("self-held", m_ign)
    book, per_target = strategy.build_combined_book(
        target_books, price_high=s.resolved_price_high, price_low=s.resolved_price_low,
    )

    total = sum(v["copying"] for v in per_target.values())
    over = "  (OVER soft cap!)" if (s.global_cap_usd > 0 and total > s.global_cap_usd) else ""
    log.info("Cycle [multi]: %d targets | me=%d positions | deploying $%.2f / cap $%s%s",
             len(s.targets), len(mine), total, f"{s.global_cap_usd:,.0f}", over)
    for tgt in s.targets:
        v = per_target.get(tgt.label, {"copying": 0.0, "book": 0.0})
        pct = (v["book"] / tgt.equity * 100.0) if tgt.equity > 0 else 0.0
        log.info("  %-20s copying $%8.2f | his live book $%s (%.0f%% of equity) | budget $%s",
                 tgt.label[:20], v["copying"], f"{v['book']:,.0f}", pct, f"{tgt.budget:,.0f}")

    # The combined book is already scaled (size = Σ K×shares), so run compute_plan at scale 1
    # (my_capital = target_equity = 1). All gates / gap / exit logic then apply unchanged.
    return strategy.compute_plan(strategy.PlanInputs(
        target_positions=book, my_positions=mine,
        my_capital=1.0, target_equity=1.0,
        min_order_usd=s.min_order_usd, max_per_trade_usd=s.max_per_trade_usd,
        price_high=s.resolved_price_high, price_low=s.resolved_price_low,
        min_retained_upside=s.min_retained_upside,
    ))


def _execute_plan(client: PolyClient, s, plan) -> None:
    # Actions (BUY/SELL) are logged in full by their handlers. The "quiet" categories
    # (resolved-skips, below-min NOOPs, holds) are only summarised to avoid flooding logs.
    skipped = noop = held = runup = 0
    for d in plan:
        if d.kind == strategy.BUY:
            _handle_buy(client, s, d)
        elif d.kind == strategy.SELL:
            _handle_sell(client, d)
        elif s.verbose:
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


def _note_ignored(label: str, ignored) -> None:
    """Log positions the exclusion filter removed (self-trade isolation), so it's visible
    the bot is deliberately leaving them alone — never bought, sold, or counted in sizing."""
    if not ignored:
        return
    titles = ", ".join(_short(p.title, 32) for p in ignored[:3])
    more = f" (+{len(ignored) - 3} more)" if len(ignored) > 3 else ""
    log.info("Ignoring %d %s position(s) [exclusion rules]: %s%s",
             len(ignored), label, titles, more)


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
    if s.multi:
        who = "multi: " + ", ".join(f"{t.label}(${t.budget:,.0f})" for t in s.targets)
    else:
        who = f"target {s.target_wallet}"
    log.info("Starting copy-trader [%s] — %s | %s | %s",
             s.bot_label, mode, who,
             "single cycle (--once)" if once else f"poll {s.poll_interval_sec}s")

    # --- one-shot mode (cron): one cycle, any failure -> non-zero exit for the wrapper ---
    if once:
        t0 = time.perf_counter()
        try:
            client = PolyClient(s)
            run_cycle(client, s)
        except Exception:  # noqa: BLE001
            log.exception("Run failed (--once) — exiting non-zero so the cron wrapper alerts.")
            raise SystemExit(1)
        # Total wall-clock incl. auth — keep this comfortably under your cron interval, or a
        # slow run overruns the next tick (flock then skips that cycle).
        log.info("Single cycle complete in %.1f seconds.", time.perf_counter() - t0)
        return

    # --- forever-loop mode (local) ---
    try:
        client = PolyClient(s)
    except AuthError as e:
        log.error("Authentication failed — see message below. This may be a hard "
                  "blocker for email/Magic accounts.\n%s", e)
        raise SystemExit(2)

    while True:
        t0 = time.perf_counter()
        try:
            run_cycle(client, s)
        except AuthError:
            # Order/auth failure mid-run: do not silently retry forever.
            log.exception("Auth/order failure during cycle — stopping so it isn't masked.")
            raise SystemExit(3)
        except Exception:  # noqa: BLE001 - one bad cycle shouldn't kill the loop
            log.exception("Cycle failed (transient?) — continuing to next poll.")
        log.info("Cycle done in %.1f seconds.", time.perf_counter() - t0)
        time.sleep(s.poll_interval_sec)


if __name__ == "__main__":
    main()
