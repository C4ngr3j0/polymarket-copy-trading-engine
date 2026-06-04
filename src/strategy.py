"""
strategy.py — the target-vs-holdings core (pure, network-free, unit-testable).

Given the target's positions, my positions, and my bankroll, produce a list of
Decisions describing what to do this cycle. run.py turns BUY/SELL decisions into
real (or dry-run) orders.
"""
from __future__ import annotations

from dataclasses import dataclass

from .data_api import Position
from . import gates


# Decision kinds
BUY = "BUY"
SELL = "SELL"
SKIP = "SKIP"             # target position skipped (resolved/decided market)
HOLD_REDEEM = "HOLD"      # my position in a resolved market — keep for redemption
NOOP = "NOOP"             # gap below minimum, nothing to do
RUNUP = "RUNUP"           # buy blocked: price ran up too far past the target's entry


@dataclass
class Decision:
    kind: str
    token_id: str
    title: str
    outcome: str
    usd: float = 0.0        # for BUY: USD to spend (also informational for SELL)
    shares: float = 0.0     # for SELL: shares to sell
    cur_price: float = 0.0  # reference market price
    reason: str = ""


@dataclass
class PlanInputs:
    target_positions: list[Position]
    my_positions: list[Position]
    my_bankroll: float
    min_order_usd: float
    max_per_trade_usd: float
    price_high: float
    price_low: float
    # Improvement #1: weights are normalized over the target's LIVE (tradeable) value
    # only — resolved/decided positions are excluded so they don't inflate the book.
    # Computed by run.py (sum of current_value over tradeable target positions) and
    # passed in so the log and the weighting use the exact same number. Option A:
    # retention-blocked positions STILL count here (you hold cash instead of chasing).
    live_value: float = 0.0
    # Improvement #2: minimum fraction of the target's remaining upside-to-$1 you must
    # still keep to open/add a position. retained = (1-cur)/(1-entry). Below this -> skip
    # as RUNUP. 0.0 disables the rule (faithful mirror).
    min_retained_upside: float = 0.0


def compute_plan(inp: PlanInputs) -> list[Decision]:
    decisions: list[Decision] = []

    my_by_asset: dict[str, Position] = {p.asset: p for p in inp.my_positions}
    target_assets: set[str] = set()

    # Denominator for weights = target's live (tradeable) value (Improvement #1).
    live_value = inp.live_value

    # --- Step 4: mirror each target position by weight -----------------------
    for tp in inp.target_positions:
        target_assets.add(tp.asset)

        if not gates.is_tradeable(
            tp.cur_price, tp.redeemable, tp.end_date,
            price_high=inp.price_high, price_low=inp.price_low,
        ):
            decisions.append(Decision(
                kind=SKIP, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                cur_price=tp.cur_price,
                reason="target market resolved/decided — never trade in",
            ))
            continue

        if live_value <= 0:
            continue

        weight = tp.current_value / live_value
        desired_value = weight * inp.my_bankroll
        mine = my_by_asset.get(tp.asset)
        current_value = mine.current_value if mine else 0.0
        gap = desired_value - current_value

        if abs(gap) < inp.min_order_usd:
            decisions.append(Decision(
                kind=NOOP, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                cur_price=tp.cur_price,
                reason=(f"gap ${gap:,.2f} < min ${inp.min_order_usd:,.2f} "
                        f"(want ${desired_value:,.2f}, have ${current_value:,.2f})"),
            ))
            continue

        if gap > 0:
            # Improvement #2 — retained-upside gate (only when opening/adding).
            # retained = (1-cur)/(1-entry) = how much of the target's win-prize is left
            # for us. Below the floor -> the move already happened, so don't chase.
            if inp.min_retained_upside > 0 and 0.0 <= tp.avg_price < 1.0:
                retained = (1.0 - tp.cur_price) / (1.0 - tp.avg_price)
                if retained < inp.min_retained_upside:
                    decisions.append(Decision(
                        kind=RUNUP, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                        cur_price=tp.cur_price,
                        reason=(f"ran up — keep only {retained:.0%} of target's upside "
                                f"(entry {tp.avg_price:.3f} -> now {tp.cur_price:.3f}; "
                                f"min {inp.min_retained_upside:.0%})"),
                    ))
                    continue

            usd = min(gap, inp.max_per_trade_usd)
            decisions.append(Decision(
                kind=BUY, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                usd=usd, cur_price=tp.cur_price,
                reason=(f"buy to close +${gap:,.2f} gap "
                        f"(weight {weight:.3%}, want ${desired_value:,.2f})"),
            ))
        else:  # gap < 0 -> trim
            # Sell the share-equivalent of the overage, capped per-trade.
            overage_usd = min(-gap, inp.max_per_trade_usd)
            price = tp.cur_price if tp.cur_price > 0 else (mine.cur_price if mine else 0.0)
            shares = (overage_usd / price) if price > 0 else 0.0
            if mine:
                shares = min(shares, mine.size)
            decisions.append(Decision(
                kind=SELL, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                usd=overage_usd, shares=shares, cur_price=tp.cur_price,
                reason=f"trim to close ${gap:,.2f} gap (weight {weight:.3%})",
            ))

    # --- Step 5: positions the target no longer holds ------------------------
    # Mirror exits ONLY in live markets. If the market resolved, hold for redemption.
    for mp in inp.my_positions:
        if mp.asset in target_assets:
            continue

        live = gates.is_tradeable(
            mp.cur_price, mp.redeemable, mp.end_date,
            price_high=inp.price_high, price_low=inp.price_low,
        )
        if not live:
            decisions.append(Decision(
                kind=HOLD_REDEEM, token_id=mp.asset, title=mp.title, outcome=mp.outcome,
                shares=mp.size, cur_price=mp.cur_price,
                reason="market resolved — holding position for redemption (no fire-sale)",
            ))
            continue

        # Target actively exited a still-live market -> mirror the full sell.
        if mp.current_value < inp.min_order_usd:
            decisions.append(Decision(
                kind=NOOP, token_id=mp.asset, title=mp.title, outcome=mp.outcome,
                cur_price=mp.cur_price,
                reason=f"exit value ${mp.current_value:,.2f} < min — leave dust",
            ))
            continue

        decisions.append(Decision(
            kind=SELL, token_id=mp.asset, title=mp.title, outcome=mp.outcome,
            usd=mp.current_value, shares=mp.size, cur_price=mp.cur_price,
            reason="target exited live market — mirror full exit",
        ))

    return decisions
