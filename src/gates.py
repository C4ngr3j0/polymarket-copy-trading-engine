"""
gates.py — pure decision helpers (no network, easy to unit-test).

1. is_tradeable(): the resolved-market filter. Never trade into a decided market.
2. estimate_avg_fill(): walk the order book to estimate the average fill price for a
   given USD buy, for the entry-price slippage gate.
"""
from __future__ import annotations

from dataclasses import dataclass


def is_tradeable(
    cur_price: float,
    redeemable: bool,
    end_date: str = "",
    *,
    price_high: float,
    price_low: float,
) -> bool:
    """
    Return True only if the market is live and worth trading.

    Skip (return False) if:
      - the position is redeemable (market resolved on-chain), or
      - the price is at/beyond the decided extremes (>= high or <= low).

    NOTE: `end_date` is intentionally NOT used as a tradeability signal. Polymarket's
    endDate is date-only metadata (e.g. "2026-05-31") and is typically the day the
    market resolves. Treating it as a cutoff wrongly marks a market "expired" for the
    entire trading day (game day), skipping live markets we want to copy. The
    authoritative "this market is decided" signals are `redeemable` (the on-chain
    resolution flag) and the price hitting the 2c/98c extremes. The parameter is kept
    for call-site compatibility.
    """
    if redeemable:
        return False
    if cur_price >= price_high or cur_price <= price_low:
        return False
    return True


def retained_upside(price: float, entry: float) -> float:
    """Fraction of the target's win-prize (upside-to-$1) still left at `price`.

    `retained = (1 - price) / (1 - entry)` — how much of the target's remaining upside
    you'd still keep by entering at `price` vs their entry. Higher = more left; below the
    MIN_RETAINED_UPSIDE floor = the move already happened (don't chase = RUNUP).

    Pass the price you will ACTUALLY pay (the live average fill), not the laggy Data API
    price — they diverge in fast markets and a stale price lets a run-up slip through.
    Returns 1.0 for a degenerate entry (>=1.0 or <0) so the gate never blocks on bad data.
    """
    if not (0.0 <= entry < 1.0):
        return 1.0
    return (1.0 - price) / (1.0 - entry)


@dataclass
class FillEstimate:
    avg_price: float        # average fill price over the shares actually fillable
    filled_usd: float       # USD that could be filled from the book
    filled_shares: float
    fully_filled: bool      # whether the whole requested USD could be filled


def midpoint(asks: list[tuple[float, float]],
             bids: list[tuple[float, float]]) -> float | None:
    """Live mid-market price from the order book = (best_bid + best_ask) / 2.

    This is the correct reference for the slippage gate: it comes from the SAME venue
    the order executes against (the CLOB book), unlike the Data API's position price
    which can diverge wildly (e.g. report 0.74 while the book mid is 0.625). Falls back
    to whichever side exists if the book is one-sided; returns None if the book is empty.
    """
    best_ask = min((p for p, s in asks if p > 0 and s > 0), default=None)
    best_bid = max((p for p, s in bids if p > 0 and s > 0), default=None)
    if best_ask is not None and best_bid is not None:
        return (best_ask + best_bid) / 2.0
    return best_ask if best_ask is not None else best_bid


def estimate_avg_fill(asks: list[tuple[float, float]], usd_to_spend: float) -> FillEstimate:
    """
    Walk the asks (each a (price, size) tuple) cheapest-first and estimate the average
    price to spend `usd_to_spend` USD buying shares.

    `asks` is sorted internally, so order in does not matter.
    """
    if usd_to_spend <= 0:
        return FillEstimate(0.0, 0.0, 0.0, True)

    levels = sorted((p, s) for p, s in asks if p > 0 and s > 0)
    remaining = usd_to_spend
    spent = 0.0
    shares = 0.0

    for price, size in levels:
        level_cost = price * size
        if remaining >= level_cost:
            spent += level_cost
            shares += size
            remaining -= level_cost
        else:
            take_shares = remaining / price
            spent += remaining
            shares += take_shares
            remaining = 0.0
            break

    fully_filled = remaining <= 1e-9
    avg = (spent / shares) if shares > 0 else 0.0
    return FillEstimate(
        avg_price=avg,
        filled_usd=spent,
        filled_shares=shares,
        fully_filled=fully_filled,
    )
