"""
strategy.py — the target-vs-holdings core (pure, network-free, unit-testable).

Given the target's positions, my positions, my_capital, and the target's estimated
equity, produce a list of Decisions for this cycle. run.py turns BUY/SELL decisions
into real (or dry-run) orders.

SIZING MODEL (share-based mirror): K = my_capital / target_equity; we hold
desired_shares = K x (his shares) of each tradeable position and close the SHARE gap.
Working in shares — not dollars — is the core fix: a position's share count only moves
when someone actually trades, so price swings alone never open a gap. That kills the
two old flaws (cap-induced price churn that trimmed winners, and the single-position
blind spot where one bet was always 100% weight regardless of size).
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
    cur_price: float = 0.0  # reference market price (Data API)
    entry_price: float = 0.0  # for BUY: the target's avg entry — run.py re-checks the
                              # don't-chase gate against the LIVE fill price using this
    reason: str = ""


@dataclass
class PlanInputs:
    target_positions: list[Position]
    my_positions: list[Position]
    # "My money" half of the scale: cash + cost-basis of my live positions + value of
    # my resolved positions (see realized_capital). Capped by MAX_BANKROLL_USD upstream.
    my_capital: float
    # YOUR estimate of the target's total net worth (cash + positions). The sizing
    # denominator: K = my_capital / target_equity. We then hold K x (his shares) of
    # each position, so we commit the same FRACTION of our money he commits of his.
    target_equity: float
    min_order_usd: float
    max_per_trade_usd: float
    price_high: float
    price_low: float
    # Improvement #2: minimum fraction of the target's remaining upside-to-$1 you must
    # still keep to open/add a position. retained = (1-cur)/(1-entry). Below this -> skip
    # as RUNUP. 0.0 disables the rule (faithful mirror).
    min_retained_upside: float = 0.0


def realized_capital(
    my_positions: list[Position], cash: float, *, price_high: float, price_low: float,
) -> float:
    """My "playing money" = cash + cost-basis of LIVE positions + value of RESOLVED ones.

    Live positions are counted at COST (size x avg_price = what I paid), NOT current
    market value, so a price wiggle on an open bet does not move my_capital -> the bot
    never trims a winner or chases a dip just because the price moved (kills the churn).

    Resolved positions are counted at current_value (their pending redemption payout),
    so when a bet WINS my_capital grows and when it LOSES it shrinks — realized P&L only.
    Net effect: "win $100 -> play with $400", but no reaction to unrealized swings.
    """
    total = cash
    for p in my_positions:
        if gates.is_tradeable(p.cur_price, p.redeemable, p.end_date,
                              price_high=price_high, price_low=price_low):
            total += p.size * p.avg_price       # live: cost basis (price-stable)
        else:
            total += p.current_value            # resolved: pending redemption value
    return total


def build_combined_book(
    target_books: list[tuple[float, str, list[Position]]],
    *, price_high: float, price_low: float,
) -> tuple[list[Position], dict[str, dict]]:
    """Sum N targets into ONE synthetic book (MULTI-target mode).

    `target_books` = list of (K, label, positions). Output:
      - a list of synthetic Positions where each token's `size` is the SUMMED desired shares
        across all targets (`Σ K_target × his_shares`) and `avg_price` is the
        contribution-weighted blended entry (used by the don't-chase gate),
      - a per-target dict {label: {"copying": $ I'd hold for this guy, "book": his live book $}}.

    Feed the book to compute_plan with scale = 1 (my_capital = target_equity = 1) — it's already
    scaled — and all the existing gates / gap logic / exit logic work unchanged. Because the
    desired is just additive, a target exiting a shared market trims you to the others' level with
    no per-target attribution state.
    """
    agg: dict[str, dict] = {}
    per_target: dict[str, dict] = {}
    for k, label, positions in target_books:
        copying = 0.0
        his_book = 0.0
        for p in positions:
            desired = k * p.size
            a = agg.get(p.asset)
            if a is None:
                a = agg[p.asset] = {
                    "desired": 0.0, "entry_num": 0.0, "entry_den": 0.0,
                    "cur_price": p.cur_price, "redeemable": p.redeemable,
                    "end_date": p.end_date, "title": p.title, "outcome": p.outcome,
                    "condition_id": p.condition_id,
                }
            a["desired"] += desired
            a["entry_num"] += p.avg_price * desired   # blended entry, weighted by contribution
            a["entry_den"] += desired
            a["cur_price"] = p.cur_price               # same token across contributors
            a["redeemable"] = p.redeemable
            a["end_date"] = p.end_date
            if gates.is_tradeable(p.cur_price, p.redeemable, p.end_date,
                                  price_high=price_high, price_low=price_low):
                copying += desired * p.cur_price
                his_book += p.current_value
        per_target[label] = {"copying": copying, "book": his_book}

    book: list[Position] = []
    for asset, a in agg.items():
        entry = a["entry_num"] / a["entry_den"] if a["entry_den"] > 0 else a["cur_price"]
        book.append(Position(
            asset=asset, condition_id=a["condition_id"], size=a["desired"], avg_price=entry,
            cur_price=a["cur_price"], current_value=a["desired"] * a["cur_price"],
            outcome=a["outcome"], title=a["title"], end_date=a["end_date"],
            redeemable=a["redeemable"], raw={},
        ))
    return book, per_target


def compute_plan(inp: PlanInputs) -> list[Decision]:
    decisions: list[Decision] = []

    my_by_asset: dict[str, Position] = {p.asset: p for p in inp.my_positions}
    target_assets: set[str] = set()

    # K = my fraction-of-capital per unit of the target's. We then mirror his SHARE
    # counts scaled by K. Working in shares (not dollars) is the whole fix: a position's
    # share count only changes when someone actually TRADES, so price moves alone never
    # open a gap -> no cap-churn, no single-position blind spot. target_equity is
    # validated > 0 in settings, so K is well-defined.
    scale = inp.my_capital / inp.target_equity if inp.target_equity > 0 else 0.0

    # --- Step 4: mirror each target position by SHARE count ------------------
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

        mine = my_by_asset.get(tp.asset)
        my_shares = mine.size if mine else 0.0
        desired_shares = scale * tp.size
        gap_shares = desired_shares - my_shares

        # Convert the share gap to USD only to apply the dollar min-order / per-trade
        # caps and to size the buy. Price is the reference price, not a trigger.
        price = tp.cur_price if tp.cur_price > 0 else (mine.cur_price if mine else 0.0)
        gap_usd = gap_shares * price

        if abs(gap_usd) < inp.min_order_usd:
            decisions.append(Decision(
                kind=NOOP, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                cur_price=tp.cur_price,
                reason=(f"gap ${gap_usd:,.2f} < min ${inp.min_order_usd:,.2f} "
                        f"(want {desired_shares:,.2f} sh, have {my_shares:,.2f} sh)"),
            ))
            continue

        if gap_shares > 0:
            # Improvement #2 — retained-upside gate (only when opening/adding). This is a
            # cheap PRE-filter on the Data API price; run.py re-checks it against the LIVE
            # average-fill price (the truth, depth-aware) so a stale price can't slip a
            # run-up through. Below the floor -> the move already happened, don't chase.
            if inp.min_retained_upside > 0:
                retained = gates.retained_upside(tp.cur_price, tp.avg_price)
                if retained < inp.min_retained_upside:
                    decisions.append(Decision(
                        kind=RUNUP, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                        cur_price=tp.cur_price,
                        reason=(f"ran up — keep only {retained:.0%} of target's upside "
                                f"(entry {tp.avg_price:.3f} -> now {tp.cur_price:.3f}; "
                                f"min {inp.min_retained_upside:.0%})"),
                    ))
                    continue

            usd = min(gap_usd, inp.max_per_trade_usd)
            decisions.append(Decision(
                kind=BUY, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                usd=usd, cur_price=tp.cur_price, entry_price=tp.avg_price,
                reason=(f"buy +{gap_shares:,.2f} sh to reach {desired_shares:,.2f} "
                        f"(have {my_shares:,.2f}; +${gap_usd:,.2f})"),
            ))
        else:  # gap_shares < 0 -> trim toward the target's (smaller) share count
            sell_shares = min(-gap_shares, my_shares)
            # Cap the trim by the per-trade USD breaker.
            if price > 0 and sell_shares * price > inp.max_per_trade_usd:
                sell_shares = inp.max_per_trade_usd / price
                sell_shares = min(sell_shares, my_shares)
            decisions.append(Decision(
                kind=SELL, token_id=tp.asset, title=tp.title, outcome=tp.outcome,
                usd=sell_shares * price, shares=sell_shares, cur_price=tp.cur_price,
                reason=(f"trim {sell_shares:,.2f} sh toward target {desired_shares:,.2f} "
                        f"(have {my_shares:,.2f})"),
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
